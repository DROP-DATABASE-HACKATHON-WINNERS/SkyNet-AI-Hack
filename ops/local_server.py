"""Private Windows loopback deployment. Never prints credentials.

Use the runtime Python with this file: bootstrap, start, stop, restart, status,
verify. bootstrap additionally needs --package-source (an installed site-packages
snapshot). load_runtime_env(purpose='worker') returns a NEW child environment;
it does not mutate os.environ and does not start a worker. No provider keys are
inherited. Run commands from this checkout, not another worktree.
"""

from __future__ import annotations

import argparse
import hashlib
import http.cookiejar
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
RUNTIME = ROOT / 'data' / 'final-server'
PYTHON = RUNTIME / 'venv' / 'Scripts' / 'python.exe'
PGDATA = RUNTIME / 'pgdata'
PGBIN = RUNTIME / 'venv' / 'Lib' / 'site-packages' / 'pgserver' / 'pginstall' / 'bin'
SCRIPT = Path(__file__).resolve()
SNAPSHOT = '089998ab249c3224b89fde8301469db9031fa445731974a3a0df2305bd4daeb9'
EXAMPLE = '8204127682709-195f59a7f3c483066f6d370be547c044'
RECORDING_ID = re.compile(r'[0-9]{13}-[0-9a-f]{32}')
RAW_PREFIX = 'skynet-ai-hack/raw/recordings/'
MAX_UPLOAD_BYTES = 30 * 1024**2
BASE_PYTHON = Path.home() / 'AppData/Local/Programs/Python/Python311/python.exe'


def require_private() -> None:
    """Fail closed before reading/generating secrets; never changes an ACL."""
    if os.name != 'nt' or Path.cwd().resolve() != ROOT:
        raise RuntimeError('Windows and exact checkout working directory required')
    if not RUNTIME.is_dir() or RUNTIME.is_symlink():
        raise RuntimeError('Create a private, non-link runtime directory first')
    command = (
        "$ErrorActionPreference='Stop'; $p=$env:SKYNET_PRIVATE_ROOT; "
        "$a=Get-Acl -LiteralPath $p; "
        "$me=[System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value; "
        "if(-not $a.AreAccessRulesProtected){exit 2}; "
        "$owner=$a.GetOwner([System.Security.Principal.SecurityIdentifier]).Value; "
        "if($owner -ne $me){exit 3}; $seen=@(); "
        "foreach($r in $a.Access){ "
        "$s=$r.IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value; "
        "if($s -notin @($me,'S-1-5-18') -or $r.AccessControlType -ne 'Allow'){exit 4}; "
        "if(($r.FileSystemRights -band 2032127) -ne 2032127){exit 5}; $seen += $s }; "
        "if($me -notin $seen -or 'S-1-5-18' -notin $seen){exit 6}"
    )
    env = base_env()
    env['SKYNET_PRIVATE_ROOT'] = str(RUNTIME)
    subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', command],
                   env=env, check=True, capture_output=True)


def base_env() -> dict[str, str]:
    allowed = {
        'SYSTEMROOT', 'WINDIR', 'SYSTEMDRIVE', 'COMSPEC', 'PATH', 'PATHEXT',
        'TEMP', 'TMP', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'HOMEDRIVE',
        'HOMEPATH', 'COMPUTERNAME', 'USERNAME', 'NUMBER_OF_PROCESSORS',
        'PROCESSOR_ARCHITECTURE', 'PROGRAMFILES', 'PROGRAMFILES(X86)', 'PROGRAMDATA',
    }
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    env.update(PYTHONDONTWRITEBYTECODE='1', PYTHONNOUSERSITE='1',
               AWS_EC2_METADATA_DISABLED='true', PYTHONUTF8='1',
               NO_PROXY='127.0.0.1,localhost,::1,100.92.171.94')
    return env


def read_json(name: str) -> dict:
    return json.loads((RUNTIME / name).read_text(encoding='utf-8'))


def write_json(name: str, value: dict, *, new: bool = False) -> None:
    path = RUNTIME / name
    if new:
        with path.open('x', encoding='utf-8') as stream:
            json.dump(value, stream, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
    else:
        # A crash must not leave a fixed .new pathname blocking every resume.
        # Replace only the named private state; never remove someone else's temp.
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=RUNTIME,
                                             prefix='.' + path.name + '-', suffix='.tmp', delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(value, stream, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def load_runtime_env(*, purpose: str = 'worker', include_s3: bool = True) -> dict[str, str]:
    """Process-safe loader: private PG env + on-demand S3 DATA, no inherited keys.

    purpose='api' also reads access-code.txt; worker never receives that code or
    admin credentials. The returned mapping is for subprocess.Popen(env=...).
    No os.environ mutations, shell evaluation, interpolation, model calls or jobs.
    """
    require_private()
    if purpose not in {'api', 'worker'}:
        raise ValueError('Unsupported environment purpose')
    settings = read_json('runtime.json')
    env = base_env()
    env.update(settings['common'])
    env.update(settings[purpose])
    if purpose == 'api':
        env['RECORDINGS_ACCESS_TOKEN'] = (RUNTIME / 'access-code.txt').read_text().strip()
    if include_s3:
        allowed = {'S3_ENDPOINT', 'S3_ACCESS_KEY', 'S3_SECRET_KEY'}
        values = {}
        source = Path.home() / '.codex' / '.env.s3'
        for line in source.read_text(encoding='utf-8-sig').splitlines():
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, value = line.split('=', 1)
            key, value = key.strip(), value.strip()
            if key not in allowed:
                continue
            if key in values:
                raise RuntimeError('Duplicate S3 configuration key')
            if value[:1] in {'"', "'"}:
                if len(value) < 2 or value[-1] != value[0]:
                    raise RuntimeError('Invalid quoted S3 configuration')
                value = value[1:-1]
            if not value:
                raise RuntimeError('Empty S3 configuration')
            values[key] = value
        if values.keys() != allowed:
            raise RuntimeError('Missing S3 configuration')
        from urllib.parse import urlsplit
        endpoint = urlsplit(values['S3_ENDPOINT'])
        if (endpoint.scheme != 'http' or endpoint.hostname != '100.92.171.94'
                or endpoint.port != 9000 or endpoint.username or endpoint.password
                or endpoint.query or endpoint.fragment or endpoint.path not in {'', '/'}):
            raise RuntimeError('Unexpected team storage endpoint')
        env.update(values)
        # Bypass proxies only for the validated private RustFS host, never '*'.
        for variable in ('NO_PROXY', 'no_proxy'):
            hosts = [item for item in env.get(variable, '').split(',') if item]
            if endpoint.hostname not in hosts:
                hosts.append(endpoint.hostname)
            env[variable] = ','.join(hosts)
        # The shared file uses S3_DEFAULT_BUCKET; application uses S3_BUCKET.
        env['S3_BUCKET'] = 'team-datasets'
    return env


def release_settings() -> dict:
    path = RUNTIME / 'release-mode.json'
    settings = read_json('release-mode.json') if path.exists() else {'enabled': False, 'recordings': [EXAMPLE]}
    if (type(settings.get('enabled')) is not bool
            or settings.get('recordings') != [EXAMPLE]):
        raise RuntimeError('Invalid release scope')
    return settings


def record_local_upload(recording_id: str, key: str, size: int, sha256: str) -> None:
    """Private receipt, invoked only after a successful create-only raw PUT.

    RUNTIME's owner-only ACL is checked before serving. No client metadata,
    operator assignment or preexisting SQL/S3 object can create this authority.
    A crash/receipt failure fails closed; it never authorizes an unconfirmed PUT.
    """
    if (not RECORDING_ID.fullmatch(recording_id) or key != RAW_PREFIX + recording_id + '.mp3'
            or type(size) is not int or not 4 <= size <= MAX_UPLOAD_BYTES
            or not re.fullmatch(r'[0-9a-f]{64}', sha256)):
        raise RuntimeError('Invalid local upload receipt')
    digest = hashlib.sha256(recording_id.encode()).hexdigest()
    write_json('upload-' + digest + '.json',
               {'recording_id': recording_id, 'key': key, 'size': size, 'sha256': sha256,
                'auto_process': True, 'created_at': time.time()}, new=True)


def local_upload_digest(digest: str) -> bool:
    """Read durable attribution after restart, without listing or trusting S3."""
    if not re.fullmatch(r'[0-9a-f]{64}', digest):
        return False
    path = RUNTIME / ('upload-' + digest + '.json')
    try:
        if path.is_symlink() or path.stat().st_size > 1024:
            return False
        receipt = read_json(path.name)
        recording_id = receipt['recording_id']
        return (isinstance(recording_id, str) and bool(RECORDING_ID.fullmatch(recording_id))
                and hashlib.sha256(recording_id.encode()).hexdigest() == digest
                and receipt['key'] == RAW_PREFIX + recording_id + '.mp3'
                and type(receipt['size']) is int and 4 <= receipt['size'] <= MAX_UPLOAD_BYTES
                and isinstance(receipt['sha256'], str)
                and bool(re.fullmatch(r'[0-9a-f]{64}', receipt['sha256'])))
    except (OSError, ValueError, KeyError, TypeError):
        return False


def eligible_recording(recording_id: str) -> bool:
    return recording_id == EXAMPLE or local_upload_digest(hashlib.sha256(recording_id.encode()).hexdigest())


def upload_receipt(recording_id: str) -> dict:
    """Automatic processing requires the NEW receipt format, not old attribution."""
    digest = hashlib.sha256(recording_id.encode()).hexdigest()
    if not local_upload_digest(digest):
        raise RuntimeError('Confirmed local upload required')
    receipt = read_json('upload-' + digest + '.json')
    if receipt.get('auto_process') is not True:
        raise RuntimeError('Upload was not admitted for automatic processing')
    return receipt


def install_storage_guard(backend, *, purpose: str, recording_id: str = EXAMPLE,
                          authorize=None) -> None:
    """SDK boundary: create-only uploads; artifact writes fenced to ONE claim."""
    if (purpose not in {'api', 'worker'} or not RECORDING_ID.fullmatch(recording_id)
            or (purpose == 'api' and recording_id != EXAMPLE)):
        raise RuntimeError('Unexpected storage scope')
    if purpose == 'worker' and recording_id != EXAMPLE:
        upload_receipt(recording_id)
        if authorize is None:
            raise RuntimeError('Active upload claim required')
    digest = hashlib.sha256(recording_id.encode()).hexdigest()
    raw_prefix = RAW_PREFIX
    raw_upload = re.compile(re.escape(raw_prefix) + RECORDING_ID.pattern + r'\.mp3')
    manifest = re.compile(r'skynet-ai-hack/features/workspace/([0-9a-f]{64})/[0-9a-f]{32}/manifest\.json')
    artifact = re.compile(r'skynet-ai-hack/features/workspace/' + digest
                          + r'/[0-9a-f]{32}/(?:asr|emotions|analysis|summary|feedback|manifest)\.json')
    def guarded(params, model, **_kwargs):
        operation = model.name
        if params.get('Bucket') != 'team-datasets':
            raise RuntimeError('Unexpected bucket')
        if operation == 'PutObject':
            if purpose == 'api':
                if (not release_settings()['enabled'] or params.get('IfNoneMatch') != '*'
                        or set(params) - {'Bucket', 'Key', 'Body', 'ContentType', 'ContentLength', 'Metadata', 'IfNoneMatch'}
                        or params.get('ContentType') != 'audio/mpeg'
                        or not raw_upload.fullmatch(params.get('Key', ''))
                        or type(params.get('ContentLength')) is not int
                        or not 4 <= params['ContentLength'] <= MAX_UPLOAD_BYTES
                        or not isinstance(params.get('Metadata', {}), dict)
                        or set(params.get('Metadata', {})) - {'name', 'duration', 'converted', 'operator-id', 'operator-name', 'block5-snapshot-id', 'auto-process'}):
                    raise RuntimeError('Only bounded create-only raw MP3 uploads are allowed')
                # Server-side admission, never a browser-controlled authorization.
                params.setdefault('Metadata', {})['auto-process'] = '1'
                body = params.get('Body')
                if isinstance(body, bytes):
                    size = len(body)
                else:
                    try:
                        if body.tell() != 0:
                            raise RuntimeError('Upload body must start at zero')
                        size = body.seek(0, 2)
                        body.seek(0)
                    except (AttributeError, OSError, ValueError) as error:
                        raise RuntimeError('Upload body must be bounded and seekable') from error
                if size != params['ContentLength']:
                    raise RuntimeError('Upload body length mismatch')
                return
            if (purpose != 'worker' or not release_settings()['enabled']
                    or params.get('IfNoneMatch') != '*'
                    or set(params) - {'Bucket', 'Key', 'Body', 'ContentType', 'IfNoneMatch'}
                    or params.get('ContentType') != 'application/json'
                    or not artifact.fullmatch(params.get('Key', ''))):
                raise RuntimeError('Only immutable run-scoped workspace writes are allowed')
            if authorize is not None:
                authorize()
            return
        if operation not in {'ListObjectsV2', 'HeadObject', 'GetObject', 'HeadBucket'}:
            raise RuntimeError('Storage operation disabled')
        if operation == 'ListObjectsV2' and (purpose == 'worker' or params.get('Prefix') != raw_prefix):
            raise RuntimeError('Unexpected listing prefix')
        key = params.get('Key')
        published = manifest.fullmatch(key) if isinstance(key, str) else None
        eligible_manifest = (purpose == 'api' and published
                             and (published[1] == digest or local_upload_digest(published[1])))
        raw_allowed = (isinstance(key, str) and (key.startswith(raw_prefix) if purpose == 'api'
                                               else key == raw_prefix + recording_id + '.mp3'))
        if key is not None and not (raw_allowed or artifact.fullmatch(key) or eligible_manifest):
            raise RuntimeError('Unexpected object key')
    backend.client.meta.events.register('before-parameter-build.s3', guarded)


def configure_release(enabled: bool) -> None:
    """Explicit mode/privilege change only: never enqueue, run a worker or call a model."""
    require_private()
    if enabled:
        import psycopg
        from psycopg import sql
        settings = read_json('runtime.json')
        with psycopg.connect(**pg_args(admin=True)) as conn:
            worker = sql.Identifier(settings['worker']['PGUSER'])
            api = sql.Identifier(settings['api']['PGUSER'])
            conn.execute(sql.SQL('REVOKE ALL ON ALL TABLES IN SCHEMA final_ws FROM {}').format(worker))
            conn.execute(sql.SQL('REVOKE ALL ON ALL SEQUENCES IN SCHEMA final_ws FROM {}').format(worker))
            conn.execute(sql.SQL('GRANT SELECT ON final_ws.recording, final_ws.action, final_ws.decision TO {}').format(worker))
            conn.execute(sql.SQL('GRANT UPDATE (revision,result_key,result_version) ON final_ws.recording TO {}').format(worker))
            conn.execute(sql.SQL('GRANT UPDATE (status,attempt,lease_until,error) ON final_ws.action TO {}').format(worker))
            conn.execute(sql.SQL('GRANT INSERT ON final_ws.decision TO {}').format(worker))
            conn.execute(sql.SQL('REVOKE UPDATE ON final_ws.recording,final_ws.decision FROM {}').format(api))
            conn.execute(sql.SQL('GRANT UPDATE (operator_id,operator_name,initial_asr_queued,clarification,revision) ON final_ws.recording TO {}').format(api))
            conn.execute(sql.SQL('GRANT UPDATE (decision,body) ON final_ws.decision TO {}').format(api))
    write_json('release-mode.json', {'enabled': enabled, 'recordings': [EXAMPLE]})
    if enabled:
        start_upload_worker()
    else:
        stop_upload_worker()


def free_port(preferred: int) -> int:
    for port in range(preferred, preferred + 32):
        with socket.socket() as sock:
            try:
                sock.bind(('127.0.0.1', port))
            except OSError:
                continue
            return port
    raise RuntimeError('No adjacent loopback port available')


def run_logged(args: list[str], log: str, *, env: dict | None = None) -> None:
    with (RUNTIME / log).open('ab') as stream:
        subprocess.run(args, cwd=ROOT, env=env or base_env(), stdin=subprocess.DEVNULL,
                       stdout=stream, stderr=subprocess.STDOUT, check=True, timeout=120)


def pg_args(*, admin: bool = False, purpose: str = 'api') -> dict:
    settings = read_json('runtime.json')
    common = settings['common']
    if purpose not in {'api', 'worker'}:
        raise ValueError('Unsupported PG purpose')
    account = read_json('admin.json') if admin else settings[purpose]
    return dict(host='127.0.0.1', hostaddr='127.0.0.1', port=int(common['PGPORT']),
                dbname=common['PGDATABASE'], user=account['PGUSER'],
                password=account.get('PGPASSWORD') or (RUNTIME / 'admin-password.txt').read_text().strip(),
                passfile=os.devnull, sslmode='disable', gssencmode='disable',
                options='', connect_timeout=5)


def identity(pid: int) -> dict:
    import psutil
    process = psutil.Process(pid)
    return dict(pid=pid, created=process.create_time(), exe=str(Path(process.exe()).resolve()))


def same_process(record: dict | None) -> bool:
    if not record:
        return False
    try:
        import psutil
    except ModuleNotFoundError as error:
        if error.name != 'psutil':
            raise
        # The native GPU venv need not carry the supervisor's psutil package.
        # Keep the exact PID/creation-time/executable fence, without installs or
        # treating an unavailable process check as authorization.
        return _windows_process_matches(record)
    try:
        current = identity(record['pid'])
        return current == record and psutil.Process(record['pid']).is_running()
    except psutil.NoSuchProcess:
        return False


def _windows_process_matches(record: dict) -> bool:
    """Read-only, handle-pinned identity check for a psutil-free native child."""
    if os.name != 'nt':
        return False
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4)]
    kernel.GetProcessTimes.restype = wintypes.BOOL
    kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    if type(record.get('pid')) is not int or not 0 < record['pid'] < 2**32:
        return False
    # PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE; never request write rights.
    handle = kernel.OpenProcess(0x1000 | 0x100000, False, record['pid'])
    if not handle:
        return False
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        size = wintypes.DWORD(32768)
        executable = ctypes.create_unicode_buffer(size.value)
        if (not kernel.GetProcessTimes(handle, *(ctypes.byref(value) for value in times))
                or not kernel.QueryFullProcessImageNameW(handle, 0, executable, ctypes.byref(size))):
            return False
        ticks = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        current = {'pid': record['pid'], 'created': (ticks - 116444736000000000) / 10000000,
                   'exe': str(Path(executable.value).resolve())}
        # WAIT_TIMEOUT means still alive. A dead process or API error fails closed.
        return current == record and kernel.WaitForSingleObject(handle, 0) == 258
    finally:
        kernel.CloseHandle(handle)


def start_db() -> dict:
    records = read_json('processes.json') if (RUNTIME / 'processes.json').exists() else {}
    if same_process(records.get('db')):
        return records['db']
    # pg_ctl refuses a live postmaster; never stop/adopt an unrelated process.
    run_logged([str(PGBIN / 'pg_ctl.exe'), '-D', str(PGDATA), '-l', str(RUNTIME / 'postgres.log'),
                '-w', 'start'], 'pg-control.log')
    pid = int((PGDATA / 'postmaster.pid').read_text().splitlines()[0])
    record = identity(pid)
    if Path(record['exe']) != (PGBIN / 'postgres.exe').resolve():
        raise RuntimeError('Unexpected PostgreSQL executable')
    records['db'] = record
    write_json('processes.json', records)
    return record


def initialize() -> None:
    import psycopg
    from psycopg import sql
    settings = read_json('runtime.json')
    admin = pg_args(admin=True)
    admin['dbname'] = 'postgres'
    with psycopg.connect(**admin, autocommit=True) as conn:
        for purpose in ('api', 'worker'):
            account = settings[purpose]
            conn.execute(sql.SQL('CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
                                 'NOINHERIT NOREPLICATION NOBYPASSRLS PASSWORD {}').format(
                                     sql.Identifier(account['PGUSER']), sql.Literal(account['PGPASSWORD'])))
        conn.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(settings['common']['PGDATABASE'])))
    with psycopg.connect(**pg_args(admin=True)) as conn:
        conn.execute('CREATE SCHEMA call_qa')
        conn.execute('CREATE SCHEMA local_deployment')
        conn.execute('REVOKE ALL ON SCHEMA local_deployment FROM PUBLIC')
        conn.execute('CREATE TABLE local_deployment.migration (name text PRIMARY KEY, sha256 text NOT NULL)')
        conn.commit()
        migrations = sorted((ROOT / 'api/db/migrations').glob('V*.sql'))
        if [int(p.name.split('__')[0][1:]) for p in migrations] != [1, 2, 3, 4, 5, 6, 7, 11]:
            raise RuntimeError('Migration set changed; review before deploying')
        for migration in migrations:
            raw = migration.read_bytes()
            conn.execute(raw.decode('utf-8'), prepare=False)
            conn.execute('INSERT INTO local_deployment.migration VALUES (%s,%s)',
                         (migration.name, hashlib.sha256(raw).hexdigest()))
            conn.commit()
        conn.execute('ALTER ROLE skynet_tariff_reader NOLOGIN')
        conn.execute('REVOKE ALL ON SCHEMA public FROM PUBLIC')
        conn.execute('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA call_qa, tariff_tool FROM PUBLIC')
        conn.execute(sql.SQL('REVOKE ALL ON DATABASE {} FROM PUBLIC').format(
            sql.Identifier(settings['common']['PGDATABASE'])))
        for purpose in ('api', 'worker'):
            role = sql.Identifier(settings[purpose]['PGUSER'])
            conn.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(
                sql.Identifier(settings['common']['PGDATABASE']), role))
            conn.execute(sql.SQL('GRANT USAGE ON SCHEMA final_ws TO {}').format(role))
            conn.execute(sql.SQL('GRANT SELECT ON ALL TABLES IN SCHEMA final_ws TO {}').format(role))
            conn.execute(sql.SQL('ALTER ROLE {} SET search_path TO pg_catalog, final_ws').format(role))
        api_role = sql.Identifier(settings['api']['PGUSER'])
        worker_role = sql.Identifier(settings['worker']['PGUSER'])
        conn.execute(sql.SQL('GRANT INSERT ON ALL TABLES IN SCHEMA final_ws TO {}').format(api_role))
        conn.execute(sql.SQL('GRANT UPDATE ON final_ws.recording, final_ws.decision TO {}').format(api_role))
        conn.execute(sql.SQL('GRANT USAGE ON ALL SEQUENCES IN SCHEMA final_ws TO {}').format(api_role))
        conn.execute(sql.SQL('GRANT UPDATE ON final_ws.recording, final_ws.action TO {}').format(worker_role))
        conn.execute(sql.SQL('GRANT INSERT ON final_ws.decision TO {}').format(worker_role))
    write_json('initialized.json', {'migration_count': len(migrations), 'completed': time.time()}, new=True)


def bootstrap(source: Path) -> None:
    require_private()
    if any(RUNTIME.iterdir()):
        raise RuntimeError('Refusing to overwrite a nonempty runtime')
    if not source.is_dir() or not BASE_PYTHON.is_file():
        raise RuntimeError('Missing installed package snapshot or base Python')
    # A NEW venv, not a relocated venv. Materialize installed libraries locally;
    # no package download/install, executable .pth hooks, symlinks or Temp dependency.
    run_logged([str(BASE_PYTHON), '-B', '-m', 'venv', '--without-pip', str(RUNTIME / 'venv')], 'bootstrap.log')
    target = RUNTIME / 'venv/Lib/site-packages'
    def ignore(_directory: str, names: list[str]) -> set[str]:
        return {n for n in names if n == '__pycache__' or n.endswith(('.pyc', '.pth', '.egg-link'))}
    shutil.copytree(source, target, dirs_exist_ok=True, ignore=ignore)
    ports = {'api': free_port(8000), 'pg': free_port(55438)}
    common = dict(PGHOST='127.0.0.1', PGHOSTADDR='127.0.0.1', PGPORT=str(ports['pg']),
                  PGDATABASE='skynet_final', PGPASSFILE=os.devnull, PGSSLMODE='disable',
                  PGGSSENCMODE='disable', PGOPTIONS='', PGCONNECT_TIMEOUT='5',
                  APP_ENV='development', BLOCK5_SNAPSHOT_ID=SNAPSHOT,
                  TELEGRAM_BOT_TOKEN='', NOTIFY_API_KEY='', S3_ARTIFACT_KEY='')
    settings = {'common': common, 'api_port': ports['api']}
    for purpose in ('api', 'worker'):
        settings[purpose] = dict(PGUSER=f'local_{purpose}_{secrets.token_hex(8)}',
                                 PGPASSWORD=secrets.token_urlsafe(48))
    write_json('runtime.json', settings, new=True)
    write_json('admin.json', {'PGUSER': 'local_owner_' + secrets.token_hex(8)}, new=True)
    for name in ('access-code.txt', 'admin-password.txt'):
        with (RUNTIME / name).open('x', encoding='utf-8') as stream:
            stream.write(secrets.token_urlsafe(48) + '\n')
    run_logged([str(PGBIN / 'initdb.exe'), '-D', str(PGDATA), '--encoding=UTF8', '--locale=C',
                '-A', 'scram-sha-256', '-U', read_json('admin.json')['PGUSER'],
                '--pwfile', str(RUNTIME / 'admin-password.txt')], 'initdb.log')
    (PGDATA / 'pg_hba.conf').write_text(
        'host all all 127.0.0.1/32 scram-sha-256\n', encoding='ascii')
    with (PGDATA / 'postgresql.conf').open('a', encoding='ascii') as stream:
        stream.write(f"\nlisten_addresses = '127.0.0.1'\nport = {ports['pg']}\n"
                     "password_encryption = 'scram-sha-256'\nlog_statement = 'none'\n"
                     "log_min_error_statement = 'panic'\n")
    # Continue in the stable interpreter; the parent has no third-party imports.
    run_logged([str(PYTHON), '-B', str(SCRIPT), '_initialize'], 'bootstrap.log')


def start() -> None:
    require_private()
    if not (RUNTIME / 'initialized.json').is_file():
        raise RuntimeError('Runtime initialization incomplete')
    start_db()
    records = read_json('processes.json')
    if same_process(records.get('api')):
        start_upload_worker()
        return
    # Validate DATA loader before detaching; never put secrets on command line.
    load_runtime_env(purpose='api')
    port = read_json('runtime.json')['api_port']
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', port))  # Fail rather than stealing a busy port.
    with (RUNTIME / 'api.log').open('ab') as log:
        process = subprocess.Popen([str(PYTHON), '-B', str(SCRIPT), '_serve'], cwd=ROOT,
                                   env=base_env(), stdin=subprocess.DEVNULL, stdout=log,
                                   stderr=subprocess.STDOUT, close_fds=True,
                                   creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
    records['api'] = identity(process.pid)
    write_json('processes.json', records)
    for _ in range(60):
        if process.poll() is not None:
            raise RuntimeError('API exited; inspect private api.log')
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=1) as response:
                if response.status == 200:
                    # Windows venv python.exe is a redirector. Record the actual
                    # socket owner, not merely the waiting launcher PID.
                    import psutil
                    descendants = {process.pid} | {
                        child.pid for child in psutil.Process(process.pid).children(recursive=True)
                    }
                    listeners = [c for c in psutil.net_connections(kind='tcp')
                                 if c.status == psutil.CONN_LISTEN
                                 and c.laddr.ip == '127.0.0.1' and c.laddr.port == port]
                    if len(listeners) != 1 or listeners[0].pid not in descendants:
                        raise RuntimeError('Unexpected API listener identity')
                    records['api_launcher'] = records['api']
                    records['api'] = identity(listeners[0].pid)
                    write_json('processes.json', records)
                    start_upload_worker()
                    return
        except (OSError, urllib.error.URLError):
            time.sleep(0.5)
    raise RuntimeError('API readiness timeout')


def serve() -> None:
    env = load_runtime_env(purpose='api')
    env['SKYNET_LOCAL_BROWSER_SESSION'] = '1'
    os.environ.clear()
    os.environ.update(env)
    sys.path.insert(0, str(ROOT))
    import uvicorn
    from api.main import create_app
    from api.local_session import create_router as local_session_router
    from api.recordings import storage
    backend = storage()
    install_storage_guard(backend, purpose='api')
    application = create_app(static_dir=(ROOT / 'frontend/dist').resolve())
    application.state.recording_upload_created = record_local_upload
    application.include_router(local_session_router(read_json('runtime.json')['api_port']))
    async def safe_app(scope, receive, send):
        release = release_settings()
        mutation = re.fullmatch(r'/api/calls/([0-9]{13}-[0-9a-f]{32})/workspace/(chat|decision)', scope.get('path', ''))
        upload = scope.get('path') == '/api/calls'
        allowed_release = (scope['type'] == 'http' and release['enabled'] and scope.get('method') == 'POST'
                           and (upload or (mutation and eligible_recording(mutation[1]))))
        if allowed_release:
            # API's WorkspaceRoute authenticates before validation. Additionally
            # reject cross-origin requests and DNS-rebinding Host headers here.
            from starlette.requests import Request
            request = Request(scope)
            headers = request.headers
            port = read_json('runtime.json')['api_port']
            expected_host = f'127.0.0.1:{port}'
            if (request.client is None or request.client.host != '127.0.0.1'
                    or scope.get('scheme') != 'http'
                    or headers.getlist('host') != [expected_host]
                    or headers.getlist('origin') not in ([], ['http://' + expected_host])
                    or headers.getlist('sec-fetch-site') not in ([], ['same-origin'])
                    or any(k in {'forwarded', 'x-real-ip'} or k.startswith('x-forwarded-') for k in headers)):
                from starlette.responses import JSONResponse
                await JSONResponse({'detail': 'Untrusted local origin'}, status_code=403,
                                   headers={'Cache-Control': 'private, no-store'})(scope, receive, send)
                return
            # Defence in depth at the launcher boundary, before body parsing.
            from api.recordings import require_access
            from fastapi import HTTPException
            try:
                require_access(request)
            except HTTPException as error:
                from starlette.responses import JSONResponse
                await JSONResponse({'detail': error.detail}, status_code=error.status_code,
                                   headers={'Cache-Control': 'private, no-store'})(scope, receive, send)
                return
        if (scope['type'] == 'http' and scope['method'] not in {'GET', 'HEAD', 'OPTIONS'}
                and not (scope['method'] == 'POST' and scope['path'] in {'/api/calls/session', '/api/calls/workspace'})
                and not allowed_release):
            from starlette.responses import JSONResponse
            await JSONResponse({'detail': 'Local read-only run: uploads and jobs are disabled.'},
                               status_code=403, headers={'Cache-Control': 'private, no-store'})(scope, receive, send)
            return
        await application(scope, receive, send)
    uvicorn.run(safe_app, host='127.0.0.1', port=read_json('runtime.json')['api_port'],
                 workers=1, access_log=False, log_level='warning', proxy_headers=False)


def stop_api() -> None:
    """Refresh the API without stopping PostgreSQL or changing any permissions."""
    require_private()
    import psutil
    records = read_json('processes.json')
    api = records.get('api')
    if same_process(api):
        # Identity matching prevents PID reuse mistakes. Call only while the
        # operator has stopped HTTP mutations (before the manual release run).
        process = psutil.Process(api['pid'])
        # Also handles an interrupted older start which recorded the redirector.
        for child in process.children(recursive=True):
            command = child.cmdline()
            if str(SCRIPT) in command and '_serve' in command:
                child.terminate()
                child.wait(timeout=15)
        if process.is_running():
            process.terminate()
            process.wait(timeout=15)
    launcher = records.get('api_launcher')
    if same_process(launcher):
        process = psutil.Process(launcher['pid'])
        process.terminate()
        process.wait(timeout=15)
    records.pop('api', None)
    records.pop('api_launcher', None)
    write_json('processes.json', records)


def start_upload_worker() -> None:
    """Start the persistent supervisor only in explicitly enabled release mode."""
    if not release_settings()['enabled']:
        return
    from ops import upload_worker
    upload_worker.start_background()


def stop_upload_worker() -> None:
    from ops import upload_worker
    upload_worker.stop_background()


def stop() -> None:
    require_private()
    stop_upload_worker()
    stop_api()
    records = read_json('processes.json')
    if same_process(records.get('db')):
        run_logged([str(PGBIN / 'pg_ctl.exe'), '-D', str(PGDATA), '-w', '-m', 'fast', 'stop'],
                   'pg-control.log')
    write_json('processes.json', {})


def verify() -> dict:
    require_private()
    import psycopg
    settings = read_json('runtime.json')
    records = read_json('processes.json')
    assert same_process(records.get('api')) and same_process(records.get('db'))
    base = f"http://127.0.0.1:{settings['api_port']}"
    # Explicitly disable inherited proxy configuration even for loopback.
    jar = http.cookiejar.CookieJar()
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(jar))
    checks = {}
    def request(path, *, data=None, headers=None, expected=200):
        try:
            response = client.open(urllib.request.Request(base + path, data=data, headers=headers or {}), timeout=30)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            body = response.read(2 * 1024 * 1024)
            assert response.status == expected, f'Unexpected HTTP status for {path}'
            return response.headers, body
    _, body = request('/health')
    assert json.loads(body) == {'status': 'ok', 'bot_enabled': False}
    checks['health'] = 200
    _, body = request('/calls')
    assert b'<div id="root"></div>' in body
    checks['calls_spa'] = 200
    _, body = request('/api/calls/' + EXAMPLE)
    assert json.loads(body)['id'] == EXAMPLE
    checks['public_descriptor'] = 200
    headers, body = request('/api/calls/' + EXAMPLE + '/audio', headers={'Range': 'bytes=0-63'}, expected=206)
    assert len(body) == 64 and headers['Content-Range'] == 'bytes 0-63/275904'
    checks['s3_audio_range'] = 206
    request('/api/calls/' + EXAMPLE + '/workspace', expected=401)
    checks['workspace_without_code'] = 401
    code = (RUNTIME / 'access-code.txt').read_text().strip()
    headers, body = request('/api/calls/session', data=json.dumps({'code': code}).encode(),
                            headers={'Content-Type': 'application/json'})
    assert json.loads(body)['unlocked'] is True
    assert 'HttpOnly' in headers['Set-Cookie'] and 'SameSite=strict' in headers['Set-Cookie']
    checks['private_login'] = 200
    _, body = request('/api/calls/' + EXAMPLE + '/workspace')
    envelope = json.loads(body)
    assert isinstance(envelope['actions'], list)
    checks['private_workspace'] = 200
    release_enabled = release_settings()['enabled']
    # Valid transport headers, deliberately invalid audio: exercise validation
    # without creating an object, recording, receipt or assignment job.
    upload_headers = {'Content-Type': 'audio/mpeg', 'X-Recording-Name': 'verify.mp3',
                      'X-Recording-Duration': '1', 'Origin': base}
    upload_status = 422 if release_enabled else 403
    request('/api/calls', data=b'not-mp3', headers=upload_headers, expected=upload_status)
    checks['invalid_upload'] = upload_status
    if not release_enabled:
        request('/api/calls/' + EXAMPLE + '/workspace/chat', data=b'{}', expected=403)
        checks['jobs_blocked'] = 403
    else:
        anonymous = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            anonymous.open(urllib.request.Request(base + '/api/calls/' + EXAMPLE + '/workspace/chat',
                                                 data=b'{}', headers={'Content-Type': 'application/json'}), timeout=10)
        except urllib.error.HTTPError as error:
            assert error.code == 401
        else:
            raise RuntimeError('Release mutation lacks authentication')
        checks['anonymous_release_chat'] = 401
        try:
            anonymous.open(urllib.request.Request(base + '/api/calls', data=b'not-mp3',
                                                 headers=upload_headers), timeout=10)
        except urllib.error.HTTPError as error:
            assert error.code == 401
        else:
            raise RuntimeError('Release upload lacks authentication')
        checks['anonymous_release_upload'] = 401
    with psycopg.connect(**pg_args(admin=True)) as conn:
        existing_actions = conn.execute('SELECT count(*) FROM final_ws.action').fetchone()[0]
        queued_jobs = conn.execute("SELECT count(*) FROM final_ws.action WHERE status IN ('pending','running')").fetchone()[0]
        assert conn.execute('SELECT count(*) FROM final_ws.recording WHERE id=%s', (EXAMPLE,)).fetchone()[0] == 1
        migrations = conn.execute('SELECT name, sha256 FROM local_deployment.migration ORDER BY name').fetchall()
        assert len(migrations) == 8
        for name, digest in migrations:
            assert hashlib.sha256((ROOT / 'api/db/migrations' / name).read_bytes()).hexdigest() == digest
        methods = conn.execute('SELECT auth_method FROM pg_hba_file_rules').fetchall()
        assert methods == [('scram-sha-256',)]
        assert conn.execute("SHOW listen_addresses").fetchone()[0] == '127.0.0.1'
        for account in (settings['api'], settings['worker']):
            flags = conn.execute('SELECT rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls FROM pg_roles WHERE rolname=%s',
                                 (account['PGUSER'],)).fetchone()
            assert flags == (False, False, False, False, False)
    with psycopg.connect(**pg_args()) as conn:
        allowed = conn.execute("SELECT has_schema_privilege(current_user,'call_qa','USAGE'), has_schema_privilege(current_user,'final_ws','CREATE'), has_database_privilege(current_user,current_database(),'CREATE')").fetchone()
        assert allowed == (False, False, False)
    for password in ('', 'deliberately-invalid-local-check'):
        args = pg_args()
        args['password'] = password
        try:
            connection = psycopg.connect(**args)
        except psycopg.OperationalError:
            pass
        else:
            connection.close()
            raise RuntimeError('Password authentication bypass')
    checks.update(migrations=8, existing_actions=existing_actions, queued_jobs=queued_jobs, workspace_pg_persisted=True,
                  scram_only=True, no_password_rejected=True, wrong_password_rejected=True,
                  app_and_worker_non_admin=True)
    result = {'url': base + '/calls', 'code_file': str(RUNTIME / 'access-code.txt'),
              'processes': records, 'checks': checks, 'verified_at': time.time()}
    write_json('verification.json', result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['bootstrap', 'start', 'stop', 'restart', 'status',
                                           'restart-api', 'worker-stop', 'verify', 'release-enable',
                                           'release-disable', '_initialize', '_serve'])
    parser.add_argument('--package-source', type=Path)
    args = parser.parse_args()
    require_private()
    if args.action == 'bootstrap':
        if args.package_source is None:
            parser.error('--package-source is required')
        bootstrap(args.package_source)
    elif args.action == '_initialize':
        start_db()
        initialize()
    elif args.action == '_serve':
        serve()
    elif args.action == 'start':
        start()
    elif args.action == 'stop':
        stop()
    elif args.action == 'restart':
        stop()
        start()
    elif args.action == 'restart-api':
        stop_api()
        start()
    elif args.action == 'worker-stop':
        stop_upload_worker()
    elif args.action == 'verify':
        print(json.dumps(verify(), indent=2))
    elif args.action in {'release-enable', 'release-disable'}:
        configure_release(args.action == 'release-enable')
        print(json.dumps({'release_enabled': release_settings()['enabled']}))
    elif args.action == 'status':
        from ops import upload_worker
        records = read_json('processes.json')
        print(json.dumps({'api_alive': same_process(records.get('api')),
                          'upload_worker': upload_worker.status(),
                          'db_alive': same_process(records.get('db')),
                          'processes': records, 'url': f"http://127.0.0.1:{read_json('runtime.json')['api_port']}/calls",
                          'code_file': str(RUNTIME / 'access-code.txt'),
                          'release_enabled': release_settings()['enabled']}, indent=2))


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        # Do not print exceptions/tracebacks which might contain SQL passwords,
        # response cookies or storage credentials. Private logs stay under ACL.
        print('Local deployment failed: ' + type(error).__name__, file=sys.stderr)
        sys.exit(1)
