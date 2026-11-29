r"""Persistent local upload supervisor. Importing this module performs no work.

From SkyNet-final (PowerShell), AFTER explicit release preparation/activation:
  & .\data\final-server\venv\Scripts\python.exe -B .\ops\upload_worker.py foreground
Local launcher start/restart starts the same supervisor automatically when release
is enabled. Foreground must not overlap an already running supervisor. Ctrl+C or
`local_server.py worker-stop` stops it and its owned attempt tree, not API/PG.
`local_server.py status` reports exact process identities and the last safe state.
`local_server.py restart-api` preserves worker, PostgreSQL and their leases.

An interrupted claimed action is held for review, NEVER blindly retried. Failed
actions stay failed; only a new explicit user action can request new work. The
EXAMPLE recording remains exclusively with release_example run/retry.
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import hashlib
import inspect
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ops import local_server as local
from ops import release_example as release

SCRIPT = Path(__file__).resolve()
STATE = 'upload-worker.json'
STOP = 'upload-worker.stop.json'
POLL_SECONDS = 3
BUSY = 75


def status() -> dict:
    state = local.read_json(STATE) if (local.RUNTIME / STATE).exists() else {}
    return {**state, 'alive': local.same_process(state.get('supervisor')),
            'attemptAlive': local.same_process(state.get('attempt')),
            'monetaryEnforcement': False, 'cap': None}


def stop_requested() -> bool:
    return (local.RUNTIME / STOP).exists() or not local.release_settings()['enabled']


def terminate_owned(record: dict | None) -> None:
    import psutil
    if not local.same_process(record):
        return
    # Identity, not PID alone, is the authority. Children are snapshotted while
    # their known parent is still alive; no unrelated listeners are adopted.
    try:
        processes = release.owned_tree(record)
    except psutil.NoSuchProcess:
        return
    identities = []
    for process in processes:
        try:
            identities.append((process, local.identity(process.pid)))
        except psutil.NoSuchProcess:
            continue
    for process, saved in reversed(identities):
        try:
            if local.same_process(saved):
                process.terminate()
                process.wait(timeout=15)
        except psutil.NoSuchProcess:
            continue


def stop_background() -> None:
    if not (local.RUNTIME / STATE).exists():
        return
    state = status()
    local.write_json(STOP, {'requestedAt': time.time()})
    # Cooperative shutdown lets the supervisor reap the native inference tree.
    for _ in range(100):
        if not local.same_process(state.get('supervisor')):
            break
        time.sleep(0.1)
    terminate_owned(state.get('supervisor'))
    # A supervisor crash must not leave its independently recorded attempt alive.
    current = status()
    terminate_owned(current.get('attempt'))
    terminate_owned(state.get('attempt'))


def start_background() -> None:
    if not local.release_settings()['enabled'] or status()['alive']:
        return
    release.private_path(STOP).unlink(missing_ok=True)
    with release.private_path('upload-supervisor.log').open('ab') as log:
        process = subprocess.Popen(
            [str(local.PYTHON), '-B', str(SCRIPT), 'foreground'], cwd=ROOT,
            env=local.base_env(), stdin=subprocess.DEVNULL, stdout=log,
            stderr=subprocess.STDOUT, close_fds=True,
            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
        )
    launcher = local.identity(process.pid)
    for _ in range(100):
        state = status()
        if state['alive']:
            # Windows venv redirector: accept only this launcher's descendant.
            owners = {p.pid for p in release.owned_tree(launcher)} if local.same_process(launcher) else set()
            release.require(state['supervisor']['pid'] in owners, 'unexpected_upload_supervisor')
            return
        release.require(process.poll() is None, 'upload_supervisor_exited')
        time.sleep(0.1)
    terminate_owned(launcher)
    raise release.ReleaseError('upload_supervisor_start_timeout')


def eligible_ids() -> list[str]:
    """Local receipts only. Never scan the shared S3 journal to discover work."""
    result = []
    for path in local.RUNTIME.glob('upload-*.json'):
        digest = path.stem.removeprefix('upload-')
        if not local.local_upload_digest(digest):
            continue
        receipt = local.read_json(path.name)
        recording_id = receipt['recording_id']
        if receipt.get('auto_process') is True and recording_id != local.EXAMPLE:
            result.append(recording_id)
    return result


def candidate(ids: list[str]) -> str | None:
    if not ids:
        return None
    from core import workspace_jobs as jobs
    with jobs.connect() as conn:
        # Restrict SQL itself to receipt IDs; no global queue peek/claim loop.
        # An interrupted/expired running action holds ONLY its own recording for
        # review. It cannot starve another call or be silently spent again.
        conn.execute("SET LOCAL statement_timeout = '5s'")
        row = conn.execute(
            "SELECT a.recording_id FROM final_ws.action a "
            "WHERE a.recording_id=ANY(%s) AND a.kind='rerun' AND a.stage<>'policy' "
            "AND a.status='pending' AND a.attempt=0 AND a.snapshot_id=%s "
            "AND NOT EXISTS (SELECT 1 FROM final_ws.action busy "
            "WHERE busy.recording_id=a.recording_id AND busy.kind='rerun' AND busy.status='running') "
            "ORDER BY a.created_at,a.id LIMIT 1", (ids, local.SNAPSHOT),
        ).fetchone()
    return row['recording_id'] if row else None


def retry_ready(recording_id: str) -> bool:
    # A lost enqueue response must be resolved with the exact saved payload
    # before claiming, so the retry's cache-source attribution cannot be lost.
    path = release.private_path('upload-retry.json')
    state = local.read_json(path.name) if path.exists() else {}
    return state.get('recordingId') != recording_id or 'actionId' in state


def attempt(recording_id: str) -> int:
    from core import workspace_jobs as jobs
    release.require({'recording_id', 'on_claim'} <= inspect.signature(jobs.run_once).parameters.keys(),
                    'targeted_claim_interface_required')
    # This same lock protects the manual EXAMPLE controller. Hold it in the
    # actual attempt, not its supervisor, so a supervisor crash cannot free it.
    locks = ExitStack()
    try:
        locks.enter_context(release.controller_lock())
        # Manual worker also owns this second lock itself. Its controller may
        # crash without freeing the actual worker's spending/GPU admission slot.
        locks.enter_context(release.controller_lock('release-attempt.lock'))
    except OSError:
        locks.close()
        return BUSY
    try:
        if stop_requested() or not retry_ready(recording_id):
            return 0
        receipt = local.upload_receipt(recording_id)
        env = release.runtime_env(worker=True)
        os.environ.clear()
        os.environ.update(env)
        release.install_authorization_gate()
        from api.recordings import storage
        backend = storage()
        local.install_storage_guard(backend, purpose='worker', recording_id=recording_id,
                                    authorize=release.manual_gate)
        def on_claim(claim):
            release.require(not stop_requested() and retry_ready(recording_id), 'upload_admission_disabled')
            details = backend.client.head_object(Bucket=backend.bucket, Key=receipt['key'])
            release.require(details.get('ContentLength') == receipt['size']
                            and details.get('Metadata', {}).get('auto-process') == '1',
                            'confirmed_upload_metadata_required')
            release.authorize_claim(claim, recording_id=recording_id)
        # PG claim/renew/publication/failure fencing remain entirely canonical.
        # No global _claim monkeypatch, status reset, heartbeat or enqueue here.
        jobs.run_once(release.execute, recording_id=recording_id, on_claim=on_claim,
                      lease_seconds=1800, attempt_seconds=7200)
        return 0
    finally:
        try:
            release.revoke_claim()
        finally:
            locks.close()


def foreground() -> None:
    with release.controller_lock('upload-supervisor.lock'):
        release.require(local.release_settings()['enabled'], 'release_mode_disabled')
        # Poll with the worker's local PG role, never inherited PG*/provider env.
        env = local.load_runtime_env(purpose='worker', include_s3=False)
        os.environ.clear()
        os.environ.update(env)
        release.private_path(STOP).unlink(missing_ok=True)
        state = {'supervisor': local.identity(os.getpid()), 'attempt': None,
                 'state': 'starting', 'updatedAt': time.time()}
        local.write_json(STATE, state)
        child = None
        ids, refreshed, failures = [], 0.0, 0
        try:
            while not stop_requested():
                try:
                    if time.monotonic() - refreshed >= 15:
                        ids, refreshed = eligible_ids(), time.monotonic()
                    records = local.read_json('release-processes.json') if release.private_path('release-processes.json').exists() else {}
                    services_alive = all(local.same_process(records.get(name)) for name in release.PORTS)
                    if not services_alive:
                        state['state'] = 'waiting_services'
                    else:
                        recording_id = candidate(ids)
                        state['state'] = 'idle'
                        if recording_id and not retry_ready(recording_id):
                            state['state'] = 'awaiting_retry_receipt'
                        if recording_id and retry_ready(recording_id):
                            with release.private_path('upload-attempt.log').open('ab') as log:
                                child = subprocess.Popen(
                                    [str(local.PYTHON), '-B', str(SCRIPT), '_attempt', '--recording-id', recording_id],
                                    cwd=ROOT, env=local.base_env(), stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=subprocess.STDOUT, close_fds=True)
                            state.update(attempt=local.identity(child.pid), state='processing',
                                         recordingHash=hashlib.sha256(recording_id.encode()).hexdigest(),
                                         updatedAt=time.time())
                            local.write_json(STATE, state)
                            deadline = time.monotonic() + 7220
                            while child.poll() is None and not stop_requested() and time.monotonic() < deadline:
                                time.sleep(0.5)
                            if child.poll() is None:
                                terminate_owned(state['attempt'])
                                child.wait(timeout=15)
                            state.update(attempt=None, lastExit=child.returncode, state='idle')
                            child = None
                    failures = 0
                    delay = POLL_SECONDS
                except Exception as error:
                    if child is not None:
                        # Never abandon a possibly running child and launch a
                        # second one after an infrastructure/identity error.
                        raise
                    # Only transient infrastructure polling is retried. A claimed
                    # action is running/failed, hence ineligible on the next pass.
                    failures += 1
                    state.update(state='poll_error', errorType=type(error).__name__)
                    delay = min(30, POLL_SECONDS * 2 ** min(failures, 3))
                state['updatedAt'] = time.time()
                local.write_json(STATE, state)
                for _ in range(int(delay * 2)):
                    if stop_requested():
                        break
                    time.sleep(0.5)
        finally:
            terminate_owned(state.get('attempt'))
            if child is not None:
                child.wait(timeout=15)
            state.update(attempt=None, state='stopped', updatedAt=time.time())
            local.write_json(STATE, state)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['foreground', 'status', 'stop', 'retry-last', '_attempt'])
    parser.add_argument('--recording-id')
    parser.add_argument('--authorize-paid', action='store_true')
    args = parser.parse_args()
    if args.authorize_paid and args.action != 'retry-last':
        parser.error('--authorize-paid is only valid for retry-last')
    if (args.action == '_attempt') != (args.recording_id is not None):
        parser.error('--recording-id is required for _attempt and forbidden otherwise')
    local.require_private()
    if args.action == 'retry-last':
        import json
        with release.controller_lock():
            print(json.dumps(release.retry_last_upload(authorized=args.authorize_paid), indent=2))
    elif args.action == 'foreground':
        foreground()
    elif args.action == '_attempt':
        release.require(isinstance(args.recording_id, str)
                        and bool(local.RECORDING_ID.fullmatch(args.recording_id))
                        and args.recording_id != local.EXAMPLE, 'upload_recording_required')
        sys.exit(attempt(args.recording_id))
    elif args.action == 'stop':
        stop_background()
    else:
        import json
        print(json.dumps(status(), indent=2))


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception as error:
        code = str(error) if isinstance(error, release.ReleaseError) else type(error).__name__
        print('Upload worker failed: ' + code, file=sys.stderr)
        sys.exit(1)
