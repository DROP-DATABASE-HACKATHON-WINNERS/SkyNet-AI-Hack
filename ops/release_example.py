"""Private operational adapter for ONE approved recording; no work on import.

Run from SkyNet-final with data/final-server/venv/Scripts/python.exe -B.
prepare: read-only S3 fetch + SHA checks. start: internal services + API, NO jobs.
run --authorize-paid: manually enqueue/resume ONE action and check persisted GET.
retry --failed-action UUID --authorize-paid: explicitly replace a failed action
after correcting its cause, with a fresh requestId and archived failed receipt.
Any prior GLM receipt blocks retry pending separate spend review. If interrupted
after replacement admission, use run (not retry) to resume its exact new payload.
No installs, Ollama, notifications, uploads of source audio, ACL or Git changes.
"""

from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
import hashlib
import http.cookiejar
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ops import local_server as local

PRIVATE = local.RUNTIME
SCRIPT = Path(__file__).resolve()
B2 = ROOT.parent / 'SkyNet-block2'
GPU = ROOT.parent / 'SkyNet-AI-Hack'
B2_PYTHON = B2 / '.venv/Scripts/python.exe'
GPU_PYTHON = GPU / '.venv/Scripts/python.exe'
INPUT_SHA = '195f59a7f3c483066f6d370be547c044b182da2a0233547782daf0370fc8b646'
ASR_SHA = 'd7398e0b1c7882fc54ce18719b827241a72f161a387f7d179b3ff7a33674ebc2'
CACHED_ASR = ROOT / 'data/final-live' / INPUT_SHA / 'asr.json'
SOURCE = ROOT.parent / 'example/Трактовка адреса .mp3'
LEDGER = PRIVATE / 'glm-budget.sqlite3'
PORTS = {'b2': 8002, 'b4': 8004, 'b5': 8005}
READINESS_PATHS = {'b2': '/openapi.json', 'b4': '/openapi.json', 'b5': '/health'}
MODEL = 'z-ai/glm-5.3-flash'
CHAT_URL = 'https://routerai.ru/api/v1/chat/completions'
WORKSPACE = '/api/calls/' + local.EXAMPLE + '/workspace'


class ReleaseError(RuntimeError):
    """Fixed, content-free operational error code, safe to print."""


def require(condition: bool, code: str) -> None:
    if not condition:
        raise ReleaseError(code)


def private_path(relative: str) -> Path:
    """Reject junctions as well as symlinks; never repair ACLs or follow links."""
    path = PRIVATE / relative
    require(path.is_relative_to(PRIVATE), 'private_path_required')
    for part in (PRIVATE, *reversed(list(path.parents)[:len(path.relative_to(PRIVATE).parts) - 1]), path):
        if part.exists():
            stat = part.lstat()
            require(not part.is_symlink() and not getattr(stat, 'st_file_attributes', 0) & 1024,
                    'private_link_rejected')
    require(path.resolve().is_relative_to(PRIVATE.resolve()), 'private_path_required')
    return path


def json_bytes(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode('utf-8')


def verified_bytes(path: Path, digest: str, limit: int) -> bytes:
    require(path.is_file() and not path.is_symlink(), 'input_file_missing')
    with path.open('rb') as stream:
        raw = stream.read(limit + 1)
    require(0 < len(raw) <= limit and hashlib.sha256(raw).hexdigest() == digest,
            'input_sha_mismatch')
    return raw


@contextmanager
def controller_lock():
    """OS releases this lock after a crash; no stale lock-file deletion."""
    import msvcrt
    with private_path('release-controller.lock').open('a+b') as stream:
        if stream.tell() == 0:
            stream.write(b'0')
            stream.flush()
        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def runtime_env(*, worker: bool = False, authorized: bool = False) -> dict[str, str]:
    env = local.load_runtime_env(purpose='worker') if worker else local.base_env()
    # The runtime owns this exact shared ledger. Never fall back to a fresh one.
    env.update(SKYNET_GLM_LEDGER=str(LEDGER), HF_HUB_OFFLINE='1',
               TRANSFORMERS_OFFLINE='1', HF_HUB_DISABLE_TELEMETRY='1',
               PYANNOTE_METRICS_ENABLED='0', DO_NOT_TRACK='1',
               TEMP=str(private_path('tmp')), TMP=str(private_path('tmp')),
               BLOCK1_ASR_DIR=str(GPU / 'data/block1_stage2/models/asr'),
               BLOCK1_DIAR_DIR=str(GPU / 'data/block1_stage2/models/diar'),
               BLOCK5_SNAPSHOT_ID=local.SNAPSHOT,
               BLOCK3_POLICY_URL='http://127.0.0.1:8004/policy/check',
               BLOCK3_FACT_URL='http://127.0.0.1:8005/fact',
               BLOCK3_GPT_URL=CHAT_URL, BLOCK3_GPT_MODEL=MODEL,
               BLOCK2_URL='http://127.0.0.1:8002/api/block2/analyze',
               BLOCK2_SERVICE_TOKEN=internal_token(),
               BLOCK3_TIMEOUT_SECONDS='90')
    # Runtime settings cannot smuggle inherited provider credentials into start.
    env.pop('ROUTERAI_API_KEY', None)
    env.pop('BLOCK3_GPT_KEY', None)
    if authorized:
        manual_gate()
        key = router_key()
        env.update(ROUTERAI_API_KEY=key, BLOCK3_GPT_KEY=key)
    torch_lib = GPU / '.venv/Lib/site-packages/torch/lib'
    env['PATH'] = str(torch_lib) + os.pathsep + env.get('PATH', '')
    return env


def internal_token() -> str:
    # Domain-separated service token, never the browser code or admin password.
    password = local.read_json('runtime.json')['worker']['PGPASSWORD']
    return hashlib.sha256(('release-b2-service:' + password).encode()).hexdigest()


def router_key() -> str:
    """Read a DATA file in this process only; no dotenv evaluation or key logging."""
    values = []
    for line in (Path.home() / '.codex/.env.routerai').read_text(encoding='utf-8-sig').splitlines():
        key, separator, value = line.strip().partition('=')
        if separator and key.strip() == 'ROUTERAI_API_KEY':
            value = value.strip()
            if value[:1] in {'\"', "'"}:
                require(len(value) >= 2 and value[-1] == value[0], 'invalid_provider_config')
                value = value[1:-1]
            values.append(value)
    require(len(values) == 1 and 0 < len(values[0]) <= 4096
            and all(33 <= ord(c) <= 126 for c in values[0]), 'provider_config_missing')
    return values[0]


def manual_gate() -> dict:
    gate = local.read_json('release-authorization.json')
    require(gate.get('enabled') is True and gate.get('recordingId') == local.EXAMPLE
            and time.time() < gate.get('deadline', 0), 'manual_paid_authorization_required')
    return gate


def install_authorization_gate() -> None:
    """Only wrap admission to the canonical gateway; no provider/stage overrides.

    Install BEFORE importing service modules that bind complete. The peer gateway
    alone owns routing, requests, reservations, settlement, and the 20 RUB ceiling.
    """
    from core import glm_budget
    canonical_complete = glm_budget.complete
    slot = asyncio.Lock()
    async def authorized_complete(messages, *, json_mode=True, max_tokens=1800):
        async with slot:
            manual_gate()
            require(os.environ.get('SKYNET_GLM_LEDGER') == str(LEDGER), 'shared_ledger_required')
            previous = {name: os.environ.get(name) for name in ('ROUTERAI_API_KEY', 'BLOCK3_GPT_KEY')}
            key = router_key()
            os.environ.update(ROUTERAI_API_KEY=key, BLOCK3_GPT_KEY=key)
            try:
                return await canonical_complete(messages, json_mode=json_mode, max_tokens=max_tokens)
            finally:
                for name, value in previous.items():
                    if value is None:
                        os.environ.pop(name, None)
                    else:
                        os.environ[name] = value
    glm_budget.complete = authorized_complete


def ledger_status() -> dict:
    """Read canonical accounting only; never create, migrate or reset a ledger."""
    path = private_path('glm-budget.sqlite3')
    if not path.is_file():
        return {'exists': False, 'capNanorub': 20_000_000_000}
    db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=5)
    try:
        with db:
            db.execute('BEGIN')
            state = db.execute('SELECT version,cap,halted FROM glm_budget WHERE id=1').fetchone()
            rows = db.execute('SELECT reserved,charged FROM glm_spend').fetchall()
        require(state is not None and state[:2] == (1, 20_000_000_000), 'canonical_ledger_required')
        require(all(type(reserved) is int and reserved > 0 and
                    (charged is None or type(charged) is int and charged >= 0)
                    for reserved, charged in rows), 'invalid_canonical_ledger')
        charged = sum(cost for _, cost in rows if cost is not None)
        reserved = sum(reserve for reserve, cost in rows if cost is None)
        return {'exists': True, 'capNanorub': state[1], 'halted': bool(state[2]),
                'chargedNanorub': charged, 'reservedNanorub': reserved,
                'reservedTotalNanorub': sum(reserve for reserve, _ in rows),
                'heldNanorub': charged + reserved, 'receipts': len(rows),
                'pendingReceipts': sum(cost is None for _, cost in rows)}
    finally:
        db.close()


def prepare() -> dict:
    """Future explicit command, NOT executed during development."""
    for directory in ('tmp', 'block4', 'block5', 'stage-cache'):
        private_path(directory).mkdir(exist_ok=True)
    for executable in (local.PYTHON, B2_PYTHON, GPU_PYTHON):
        require(executable.is_file(), 'prepared_python_missing')
    require((B2 / 'data/block2/hubert/model.safetensors').is_file(), 'hubert_weights_missing')
    verified_bytes(SOURCE, INPUT_SHA, 30 * 1024**2)
    verified_bytes(CACHED_ASR, ASR_SHA, 16 * 1024**2)
    snapshot = private_path('block5/' + local.SNAPSHOT + '.md')
    if not snapshot.exists():
        env = local.load_runtime_env(purpose='worker')
        # Required inventory first; capture private listing, never echo names/data.
        local.run_logged([str(local.PYTHON), '-B', str(Path.home() / '.codex/s3_sync.py'),
                          'ls', 'team-datasets/skynet-ai-hack/'], 'snapshot-fetch.log', env=env)
        import boto3
        from botocore.config import Config
        client = boto3.client('s3', endpoint_url=env['S3_ENDPOINT'],
                              aws_access_key_id=env['S3_ACCESS_KEY'], aws_secret_access_key=env['S3_SECRET_KEY'],
                              config=Config(signature_version='s3v4', retries={'max_attempts': 0},
                                            proxies={}, connect_timeout=5, read_timeout=30))
        key = 'skynet-ai-hack/raw/block5/' + local.SNAPSHOT + '.md'
        def only_snapshot(params, model, **_kwargs):
            require(model.name == 'GetObject' and params.get('Bucket') == 'team-datasets'
                    and params.get('Key') == key, 'snapshot_read_only')
        client.meta.events.register('before-parameter-build.s3', only_snapshot)
        body = client.get_object(Bucket='team-datasets', Key=key)['Body']
        try:
            raw = body.read(2 * 1024**2 + 1)
        finally:
            body.close()
            client.close()
        require(len(raw) <= 2 * 1024**2 and hashlib.sha256(raw).hexdigest() == local.SNAPSHOT,
                'snapshot_sha_mismatch')
        with snapshot.open('xb') as stream:
            stream.write(raw)
    verified_bytes(snapshot, local.SNAPSHOT, 2 * 1024**2)
    from core.block5.snapshot import load_snapshot
    load_snapshot(snapshot.parent, local.SNAPSHOT, 200000)
    result = {'snapshotSha256': local.SNAPSHOT, 'inputSha256': INPUT_SHA,
              'cachedRealInferenceSha256': ASR_SHA, 'prepared': True}
    local.write_json('release-prepared.json', result)
    return result


def serve_internal(name: str) -> None:
    env = runtime_env()
    os.environ.clear()
    os.environ.update(env)
    install_authorization_gate()
    import uvicorn
    if name == 'b2':
        from fastapi import FastAPI
        from api.block2 import router
        require(Path(sys.modules['api.block2'].__file__).resolve().is_relative_to(ROOT), 'final_module_required')
        os.environ['PATH'] = str(B2 / '.venv/Lib/site-packages/torch/lib') + os.pathsep + os.environ['PATH']
        os.environ.update(BLOCK2_SERVICE_TOKEN=internal_token(), BLOCK2_DEVICE='cuda',
                          BLOCK2_MODEL_DIR=str(B2 / 'data/block2/hubert'))
        application = FastAPI(debug=False)
        application.include_router(router)
    elif name == 'b4':
        from core.block4.app import create_app
        from core.block4.model import RouterModel
        async def authorized_policy(role, payload):
            # Defer ONLY credential-bearing construction; prompts, validation and
            # the model's native core.glm_budget.complete path remain unchanged.
            manual_gate()
            return await RouterModel(router_key())(role, payload)
        application = create_app(private_path('block4'), ask=authorized_policy)  # NO editor token
    elif name == 'b5':
        from core.block5.api import create_app
        from core.block5.snapshot import load_snapshot
        # Validate the pinned local input without a provider call. B5 deliberately
        # disables OpenAPI; expose health only in this private launcher instance.
        load_snapshot(private_path('block5'), local.SNAPSHOT, 200000)
        application = create_app(snapshot_dir=private_path('block5'))
        @application.get('/health', include_in_schema=False)
        async def health():
            return {'status': 'ok'}
    else:
        raise ReleaseError('unknown_internal_service')
    async def private_app(scope, receive, send):
        if scope['type'] == 'http':
            from starlette.responses import JSONResponse
            headers = dict(scope.get('headers', []))
            expected = f'127.0.0.1:{PORTS[name]}'.encode()
            if headers.get(b'host') != expected or b'origin' in headers or b'sec-fetch-site' in headers:
                await JSONResponse({'detail': 'Private service only'}, status_code=403)(scope, receive, send)
                return
            if scope['method'] not in {'GET', 'HEAD', 'OPTIONS'}:
                try:
                    manual_gate()
                except (ReleaseError, OSError, ValueError):
                    await JSONResponse({'detail': 'Manual release authorization required'}, status_code=503)(scope, receive, send)
                    return
        await application(scope, receive, send)
    uvicorn.run(private_app, host='127.0.0.1', port=PORTS[name], workers=1,
                proxy_headers=False, access_log=False, log_level='warning')


def owned_tree(record: dict) -> list:
    import psutil
    require(local.same_process(record), 'process_identity_changed')
    process = psutil.Process(record['pid'])
    return [process, *process.children(recursive=True)]


def readiness(record: dict | None, port: int, path: str) -> dict:
    """Fresh socket ownership + GET; never return bodies or raw exception text."""
    import psutil
    result = {'port': port, 'path': path, 'processAlive': False,
              'listenerOwned': False, 'ready': False}
    try:
        result['processAlive'] = local.same_process(record)
        if not result['processAlive']:
            return result
        owners = {process.pid for process in owned_tree(record)}
        listeners = [c for c in psutil.net_connections(kind='tcp')
                     if c.status == psutil.CONN_LISTEN
                     and c.laddr.ip == '127.0.0.1' and c.laddr.port == port]
        result['listenerOwned'] = len(listeners) == 1 and listeners[0].pid in owners
        if not result['listenerOwned']:
            return result
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f'http://127.0.0.1:{port}{path}', timeout=1) as response:
            result['httpStatus'] = response.status
        # Recheck identity after the HTTP request, not just a saved matching PID.
        result['ready'] = result['httpStatus'] == 200 and local.same_process(record)
    except urllib.error.HTTPError as error:
        result['httpStatus'] = error.code
    except (OSError, urllib.error.URLError, psutil.Error) as error:
        result['errorType'] = type(error).__name__
    return result


def child_result(action: str, *, executable: Path, env: dict, log_name: str,
                 timeout: int, audio: bytes | None = None) -> bytes:
    """Own and reap the Windows venv redirector AND its children on interruption."""
    with private_path(log_name).open('ab') as log:
        process = subprocess.Popen([str(executable), '-B', str(SCRIPT), action], cwd=ROOT, env=env,
                                   stdin=subprocess.PIPE if audio is not None else subprocess.DEVNULL,
                                   stdout=subprocess.PIPE if audio is not None else log, stderr=log)
        record = local.identity(process.pid)
        try:
            output, _ = process.communicate(input=audio, timeout=timeout)
            require(process.returncode == 0, 'child_process_failed')
            return output or b''
        except BaseException:
            if local.same_process(record):
                for child in reversed(owned_tree(record)):
                    if child.is_running():
                        child.terminate()
                        child.wait(timeout=15)
            raise


def start() -> dict:
    require(local.read_json('release-prepared.json').get('prepared') is True, 'prepare_required')
    verified_bytes(private_path('block5/' + local.SNAPSHOT + '.md'), local.SNAPSHOT, 2 * 1024**2)
    # Reload the managed internal processes, not stale instances of this adapter.
    # controller_lock excludes an overlapping authorized run; PG/API stay intact.
    stop()
    records = local.read_json('release-processes.json') if private_path('release-processes.json').exists() else {}
    checks = {}
    for name, port in PORTS.items():
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', port))  # Never adopt/kill unrelated listeners.
        executable = B2_PYTHON if name == 'b2' else local.PYTHON
        with private_path(name + '.log').open('ab') as log:
            process = subprocess.Popen([str(executable), '-B', str(SCRIPT), '_serve', '--service', name],
                                       cwd=ROOT, env=runtime_env(), stdin=subprocess.DEVNULL,
                                       stdout=log, stderr=subprocess.STDOUT, close_fds=True,
                                       creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
        records[name] = local.identity(process.pid)
        local.write_json('release-processes.json', records)
        for _ in range(120):
            require(process.poll() is None, name + '_internal_service_exited')
            checks[name] = readiness(records[name], port, READINESS_PATHS[name])
            if checks[name]['ready']:
                break
            time.sleep(0.5)
        else:
            detail = checks[name].get('httpStatus', checks[name].get('errorType', 'no_owned_listener'))
            raise ReleaseError(f'{name}_internal_service_readiness_timeout:{detail}')
    # Preserve PGDATA, roles, SCRAM, credentials and the running PostgreSQL.
    # Refresh only API's code; no DB/S3 permission changes via configure_release.
    local.stop_api()
    local.write_json('release-mode.json', {'enabled': True, 'recordings': [local.EXAMPLE]})
    local.start()
    port = local.read_json('runtime.json')['api_port']
    api_check = readiness(local.read_json('processes.json').get('api'), port, '/health')
    require(api_check['ready'], 'api_release_readiness_failed')
    require(local.release_settings()['enabled'], 'api_release_mode_disabled')
    return {'started': list(PORTS), 'internalReadiness': checks, 'apiReadiness': api_check, 'apiPort': port,
            'jobsEnqueued': 0, 'modelCalls': 0, 'releaseEnabled': True}


def stop() -> dict:
    local.write_json('release-authorization.json', {'enabled': False})
    records = local.read_json('release-processes.json') if private_path('release-processes.json').exists() else {}
    for record in records.values():
        if local.same_process(record):
            for process in reversed(owned_tree(record)):
                if process.is_running():
                    process.terminate()
                    process.wait(timeout=15)
    local.write_json('release-processes.json', {})
    local.write_json('release-mode.json', {'enabled': False, 'recordings': [local.EXAMPLE]})
    return {'internalStopped': True, 'releaseEnabled': False, 'apiAndDatabasePreserved': True}


def api_client():
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(jar))
    base = f"http://127.0.0.1:{local.read_json('runtime.json')['api_port']}"
    def request(path: str, payload=None):
        body = None if payload is None else json_bytes(payload)
        req = urllib.request.Request(base + path, data=body, headers={'Content-Type': 'application/json'})
        with opener.open(req, timeout=90) as response:
            raw = response.read(16 * 1024**2 + 1)
            require(response.status == 200 and len(raw) <= 16 * 1024**2, 'api_request_failed')
            return json.loads(raw)
    code = (PRIVATE / 'access-code.txt').read_text().strip()
    require(request('/api/calls/session', {'code': code}).get('unlocked') is True, 'api_login_failed')
    return request


def cached_asr(audio: bytes) -> dict:
    require(hashlib.sha256(audio).hexdigest() == INPUT_SHA, 'cached_asr_input_sha_mismatch')
    verified_bytes(SOURCE, INPUT_SHA, 30 * 1024**2)
    value = json.loads(verified_bytes(CACHED_ASR, ASR_SHA, 16 * 1024**2))
    if not isinstance(value.get('segments'), list):
        # Both a saved stage artifact and the native block1-v1 output are
        # supported. Reuse the canonical projector, not a second word aligner.
        from core import block1, workspace_stages
        transcript = value.get('transcript', value)
        require(transcript.get('version') == 'block1-v1', 'cached_asr_schema_invalid')
        original = block1.transcribe_audio
        try:
            block1.transcribe_audio = lambda *_args, **_kwargs: transcript
            value = workspace_stages._asr({'audio': audio})
        finally:
            block1.transcribe_audio = original
    return {**value, 'provenance': {'kind': 'cached_real_inference',
                                   'inputSha256': INPUT_SHA, 'resultSha256': ASR_SHA}}


def native_asr(audio: bytes) -> dict:
    env = runtime_env()
    output = child_result('_native', executable=GPU_PYTHON, env=env, log_name='native-asr.log',
                          timeout=1700, audio=audio)
    require(len(output) <= 16 * 1024**2, 'native_asr_output_limit')
    value = json.loads(output)
    return {**value, 'provenance': {'kind': 'uncached_native_gpu',
                                   'inputSha256': hashlib.sha256(audio).hexdigest()}}


def execute(stage: str, context: dict) -> dict:
    manual_gate()
    require(context['recordingId'] == local.EXAMPLE, 'worker_recording_scope')
    # Completed stages can be resumed after a process interruption without
    # repeating model calls. Context pins the action, input and upstream outputs.
    fingerprint = {k: v for k, v in context.items() if k not in {'checkpoint', 'audio'}}
    fingerprint['launcherProfile'] = 'canonical-b2-b7-v1'
    if 'audio' in context:
        fingerprint['audioSha256'] = hashlib.sha256(context['audio']).hexdigest()
    digest = hashlib.sha256(json_bytes(fingerprint)).hexdigest()
    cache = private_path(f'stage-cache/{stage}-{digest}.json')
    if cache.exists():
        return json.loads(cache.read_bytes())
    from core.workspace_stages import execute as production_execute
    if stage == 'asr':
        state = local.read_json('release-run.json')
        audio = context['audio']
        require(hashlib.sha256(audio).hexdigest() == INPUT_SHA, 'published_audio_sha_mismatch')
        value = cached_asr(audio) if state['asrMode'] == 'cached' else native_asr(audio)
    else:
        value = production_execute(stage, context)
    from core.workspace_artifacts import validate
    value = validate(stage, value, context['outputs'])
    with cache.open('xb') as stream:
        stream.write(json_bytes(value))
        stream.flush()
        os.fsync(stream.fileno())
    return value


def claim_one(lease_seconds: int):
    """Same fencing protocol as workspace_jobs._claim, scoped to the API receipt.

    The stock worker selects globally. This one-shot launcher must NEVER claim
    another recording/action, including an old unrelated pending queue entry.
    """
    from core import workspace_jobs as jobs
    action_id = local.read_json('release-run.json')['actionId']
    with jobs.connect() as conn:
        recording = conn.execute(
            'SELECT r.* FROM final_ws.recording r WHERE r.id=%s AND NOT EXISTS '
            "(SELECT 1 FROM final_ws.action busy WHERE busy.recording_id=r.id AND busy.kind='rerun' "
            "AND busy.status='running' AND busy.lease_until>clock_timestamp()) FOR UPDATE OF r",
            (local.EXAMPLE,)).fetchone()
        if recording is None:
            return None
        action = conn.execute(
            "SELECT a.* FROM final_ws.action a WHERE a.id=%s AND a.recording_id=%s AND a.kind='rerun' "
            "AND a.stage<>'policy' AND (a.status='pending' OR (a.status='running' "
            'AND (a.lease_until IS NULL OR a.lease_until<=clock_timestamp()))) FOR UPDATE OF a',
            (action_id, local.EXAMPLE)).fetchone()
        if action is None:
            return None
        require(action['snapshot_id'] == local.SNAPSHOT, 'worker_snapshot_pin_mismatch')
        attempt = conn.execute("UPDATE final_ws.action SET status='running',attempt=attempt+1,"
                               "lease_until=clock_timestamp()+%s*interval '1 second',error=NULL "
                               'WHERE id=%s RETURNING attempt', (lease_seconds, action_id)).fetchone()['attempt']
        conn.execute('UPDATE final_ws.recording SET revision=revision+1 WHERE id=%s', (local.EXAMPLE,))
        return jobs.Claim(recording_id=local.EXAMPLE, action_id=action_id, stage=action['stage'],
                          snapshot_id=action['snapshot_id'], attempt=attempt, revision=recording['revision'] + 1,
                          version=recording['result_version'], result_key=recording['result_key'],
                          clarification=recording['clarification'], decisions=jobs._decisions(conn, local.EXAMPLE))


def worker() -> None:
    manual_gate()
    env = runtime_env(worker=True, authorized=True)
    os.environ.clear()
    os.environ.update(env)
    install_authorization_gate()
    from api.recordings import storage
    from core import workspace_jobs
    local.install_storage_guard(storage(), purpose='worker')
    workspace_jobs._claim = claim_one
    deadline = time.monotonic() + 7200
    while True:
        manual_gate()
        if workspace_jobs.run_once(execute, lease_seconds=1800, attempt_seconds=7200):
            break
        # An interrupted prior process may still have an unexpired lease. Wait,
        # never reset it, enqueue a replacement, or falsely report success.
        with workspace_jobs.connect() as conn:
            row = conn.execute('SELECT status FROM final_ws.action WHERE id=%s AND recording_id=%s',
                               (local.read_json('release-run.json')['actionId'], local.EXAMPLE)).fetchone()
        require(row is not None, 'action_missing')
        if row['status'] in {'succeeded', 'failed'}:
            break
        require(time.monotonic() < deadline, 'resume_lease_wait_timeout')
        time.sleep(2)
    # The parent checks action status AND a separate persisted-result GET.


def check_result(request, state: dict) -> dict:
    envelope = request(WORKSPACE)  # Read again; never trust POST or worker exit 0.
    action = next((item for item in envelope['actions'] if item['id'] == state['actionId']), None)
    require(action is not None and action['status'] == 'succeeded', 'action_not_succeeded')
    result = envelope.get('result')
    require(isinstance(result, dict) and result.get('version') == state['priorVersion'] + 1
            and result.get('segments') and isinstance(result.get('summary'), str)
            and result['summary'].strip(), 'persisted_result_missing')
    statuses = result.get('stageStatus', {})
    require(all(statuses.get(stage) in {'ready', 'partial'} for stage in
                ('asr', 'emotions', 'analysis', 'summary', 'feedback')), 'persisted_stage_failed_or_missing')
    report = {'recordingId': local.EXAMPLE, 'actionId': state['actionId'],
              'resultVersion': result['version'], 'status': result.get('status'),
              'stageStatus': statuses, 'feedbackReadiness': result.get('feedbackReadiness'),
              'glmBudget': ledger_status(),
              'asr': 'cached_real_inference' if state['asrMode'] == 'cached' else 'uncached_native_gpu',
              'inputSha256': INPUT_SHA, 'cachedResultSha256': ASR_SHA if state['asrMode'] == 'cached' else None,
              'persistedGet': True, 'checkedAt': time.time()}
    local.write_json('release-result.json', report)
    return report


def retry_state(request, state: dict, *, failed_action: str, asr_mode: str,
                budget: dict) -> dict:
    """Explicit replacement admission only; never reset a failed row or budget.

    Any prior spend requires separate reconciliation, not a blind fresh run.
    Persist the old controller receipt before replacing its active pointer.
    A lost POST response is still resumed with the NEW exact payload by run.
    """
    require(str(UUID(failed_action)) == failed_action, 'invalid_failed_action_id')
    require(state.get('actionId') == failed_action, 'failed_action_receipt_mismatch')
    require(not budget.get('halted') and not budget.get('pendingReceipts', 0)
            and not budget.get('receipts', 0), 'retry_requires_spend_review')
    envelope = request(WORKSPACE)
    old = next((a for a in envelope['actions'] if a['id'] == failed_action), None)
    require(old is not None and old['status'] == 'failed', 'retry_requires_failed_action')
    require(not any(a['status'] in {'pending', 'running'} for a in envelope['actions']),
            'existing_action_needs_review')
    archive_name = 'release-failed-' + failed_action + '.json'
    archive = private_path(archive_name)
    if archive.exists():
        require(local.read_json(archive_name) == state, 'failed_audit_conflict')
    else:
        local.write_json(archive_name, state, new=True)
    replacement = {
        'asrMode': asr_mode,
        'priorVersion': (envelope.get('result') or {}).get('version', 0),
        'previousActions': [a['id'] for a in envelope['actions']],
        'retryOf': failed_action,
        'payload': {'requestId': 'release-retry-' + uuid4().hex,
                    'expectedRevision': envelope['revision'], 'stage': 'asr',
                    'text': 'Запусти распознавание этой записи.'},
    }
    local.write_json('release-run.json', replacement)
    return replacement


def run(*, authorized: bool, asr_mode: str, failed_action: str | None = None) -> dict:
    require(authorized, 'pass_authorize_paid_manually')
    require(local.release_settings()['enabled'], 'start_required')
    budget = ledger_status()  # Never create/reset accounting on admission.
    require(not budget.get('halted') and not budget.get('pendingReceipts', 0),
            'unsettled_budget_requires_review')
    verified_bytes(SOURCE, INPUT_SHA, 30 * 1024**2)
    if asr_mode == 'cached':
        verified_bytes(CACHED_ASR, ASR_SHA, 16 * 1024**2)
    records = local.read_json('release-processes.json')
    require(all(local.same_process(records.get(name)) for name in PORTS), 'internal_services_not_running')
    request = api_client()
    if private_path('release-run.json').exists():
        state = local.read_json('release-run.json')
        if failed_action is not None:
            state = retry_state(request, state, failed_action=failed_action,
                                asr_mode=asr_mode, budget=budget)
        else:
            require(state['asrMode'] == asr_mode, 'resume_mode_mismatch')
    else:
        require(failed_action is None, 'failed_action_receipt_missing')
        envelope = request(WORKSPACE)
        require(not any(action['status'] in {'pending', 'running'} for action in envelope['actions']),
                'existing_action_needs_review')
        state = {'asrMode': asr_mode, 'priorVersion': (envelope.get('result') or {}).get('version', 0),
                 'previousActions': [action['id'] for action in envelope['actions']],
                 'payload': {'requestId': 'release-example-' + INPUT_SHA[:24],
                             'expectedRevision': envelope['revision'], 'stage': 'asr',
                             'text': 'Запусти распознавание этой записи.'}}
        # Persist EXACT payload before sending: a lost response is safe to replay
        # even after the server committed and incremented its revision.
        local.write_json('release-run.json', state, new=True)
    if 'actionId' not in state:
        envelope = request(WORKSPACE + '/chat', state['payload'])
        created = [item for item in envelope['actions'] if item['id'] not in state['previousActions']]
        require(len(created) == 1 and created[0]['kind'] == 'rerun' and created[0]['stage'] == 'asr',
                'api_enqueue_receipt_missing')
        state['actionId'] = created[0]['id']
        local.write_json('release-run.json', state)
    envelope = request(WORKSPACE)
    action = next((item for item in envelope['actions'] if item['id'] == state['actionId']), None)
    require(action is not None, 'action_missing')
    if action['status'] == 'succeeded':
        return check_result(request, state)
    require(action['status'] in {'pending', 'running'}, 'action_failed_no_automatic_retry')
    # All services consult this private expiring gate before EACH paid request.
    local.write_json('release-authorization.json', {'enabled': True, 'recordingId': local.EXAMPLE,
                                                  'actionId': state['actionId'], 'deadline': time.time() + 7250})
    try:
        child_result('_worker', executable=local.PYTHON, env=runtime_env(worker=True),
                     log_name='release-worker.log', timeout=7220)
        return check_result(request, state)
    finally:
        local.write_json('release-authorization.json', {'enabled': False})


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['prepare', 'start', 'stop', 'status', 'result', 'run', 'retry',
                                           '_serve', '_worker', '_native'])
    parser.add_argument('--authorize-paid', action='store_true', help='Manual orchestrator authorization; shared canonical 20 RUB ledger')
    parser.add_argument('--asr', choices=['cached', 'native'], default='cached')
    parser.add_argument('--service', choices=list(PORTS))
    parser.add_argument('--failed-action', help='Exact failed action UUID; retry only, never reset/reuse it')
    args = parser.parse_args()
    if (args.action == 'retry') != (args.failed_action is not None):
        parser.error('--failed-action is required for retry and forbidden otherwise')
    local.require_private()
    if args.action == '_serve':
        serve_internal(args.service)
        return
    if args.action == '_worker':
        worker()
        return
    if args.action == '_native':
        manual_gate()
        from core.workspace_stages import _asr
        audio = sys.stdin.buffer.read(30 * 1024**2 + 1)
        require(0 < len(audio) <= 30 * 1024**2, 'native_audio_limit')
        print(json.dumps(_asr({'audio': audio}), ensure_ascii=True, allow_nan=False))
        return
    with controller_lock():
        if args.action == 'prepare':
            result = prepare()
        elif args.action == 'start':
            result = start()
        elif args.action == 'stop':
            result = stop()
        elif args.action in {'run', 'retry'}:
            result = run(authorized=args.authorize_paid, asr_mode=args.asr,
                         failed_action=args.failed_action)
        elif args.action == 'result':
            result = check_result(api_client(), local.read_json('release-run.json'))
        else:
            records = local.read_json('release-processes.json') if private_path('release-processes.json').exists() else {}
            result = {'internalAlive': {name: local.same_process(records.get(name)) for name in PORTS},
                      'internalReadiness': {name: readiness(records.get(name), port, READINESS_PATHS[name])
                                            for name, port in PORTS.items()},
                      'releaseEnabled': local.release_settings()['enabled'],
                      'prepared': private_path('release-prepared.json').exists(),
                      'glmBudget': ledger_status()}
    print(json.dumps(result, ensure_ascii=True, indent=2))


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        # No raw exceptions, provider replies, dialogue, SQL or credentials.
        code = str(error) if isinstance(error, ReleaseError) else type(error).__name__
        print('Release launcher failed: ' + code, file=sys.stderr)
        sys.exit(1)
