"""Disposable PG16 + moto HTTP + production ASGI/worker process management."""

import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from typing import LiteralString, cast
from uuid import uuid4

from tests.e2e import diagnostics
from tests.e2e.isolation import clean_environment
from tests.e2e.processes import Child

ROOT = Path(__file__).resolve().parents[2]
RAW_PREFIX = "skynet-ai-hack/raw/recordings/"
BUCKET = "team-datasets"  # Only on our newly started loopback moto, never real S3.


class Blocked(RuntimeError):
    """A required tool/authorized live prerequisite is unavailable; not a pass."""


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def evidence(name):
    print(json.dumps({"verified": name}, ensure_ascii=False), flush=True)


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@diagnostics.traced(action="subprocess", expected_role="none")
def command(argv, *, env, cwd, timeout=45, label="command"):
    child = Child(argv, env=env, cwd=cwd)
    try:
        result = child.process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        raise AssertionError(f"{label}: subprocess timeout") from None
    finally:
        child.stop()
    require(result == 0, f"{label}: subprocess exit {result}")


class Runtime:
    def __init__(self, temp: Path, args, live_env):
        self.temp, self.args = temp, args
        self.stack = ExitStack()
        self.pg_port, self.s3_port, self.app_port = port(), port(), port()
        self.base = f"http://127.0.0.1:{self.app_port}"
        self.s3_url = f"http://127.0.0.1:{self.s3_port}"
        self.code = "synthetic-e2e-" + uuid4().hex
        self.env = clean_environment(temp)
        self.browser_env = clean_environment(temp)
        # Windows Chromium's PathService rejects a fabricated USERPROFILE.
        # Retain that OS directory locator ONLY in the browser environment;
        # Playwright still creates a new temporary --user-data-dir. No service,
        # provider, access-code or storage settings enter the browser process.
        if os.name == "nt" and os.environ.get("USERPROFILE"):
            self.browser_env["USERPROFILE"] = os.environ["USERPROFILE"]
        self.env.update(
            {
                "PYTHONPATH": str(ROOT),
                "APP_ENV": "test",
                "PGHOST": "127.0.0.1",
                "PGHOSTADDR": "127.0.0.1",
                "PGPORT": str(self.pg_port),
                "PGUSER": "e2e",
                "PGDATABASE": "e2e_" + uuid4().hex,
                "PGPASSWORD": "",
                "PGPASSFILE": os.devnull,
                "PGSERVICEFILE": os.devnull,
                "PGSSLMODE": "disable",
                "PGGSSENCMODE": "disable",
                "PGCONNECT_TIMEOUT": "5",
                "PGOPTIONS": "",
                "S3_ENDPOINT": self.s3_url,
                "S3_BUCKET": BUCKET,
                "S3_ACCESS_KEY": "synthetic-e2e-only",
                "S3_SECRET_KEY": uuid4().hex,
                "AWS_ACCESS_KEY_ID": "synthetic-e2e-only",
                "AWS_SECRET_ACCESS_KEY": uuid4().hex,
                "AWS_DEFAULT_REGION": "us-east-1",
                "RECORDINGS_ACCESS_TOKEN": self.code,
                "TELEGRAM_BOT_TOKEN": "",
                "NOTIFY_API_KEY": "",
                "S3_ARTIFACT_KEY": "",
            }
        )
        if args.mode == "offline":
            self.env["BLOCK5_SNAPSHOT_ID"] = "offline-synthetic-pinned-snapshot"
        else:
            self.env.update(live_env)
        urls = [self.base, self.s3_url]
        if args.mode == "live":
            urls += [
                live_env[name]
                for name in (
                    args.provider_url_env,
                    args.block4_url_env,
                    args.block5_url_env,
                )
            ]
        self.env["E2E_ALLOWED_URLS"] = ";".join(urls)
        self.server = None

    def __enter__(self):
        # All Python clients (including boto's credential chain and Playwright's
        # driver) see only this allowlisted process-local environment.
        os.environ.clear()
        os.environ.update(self.env)
        try:
            self.start_pg()
            self.start_s3()
            self.make_audio()
            self.start_server()
            return self
        except BaseException:
            self.stack.close()
            raise

    def __exit__(self, *_):
        self.stack.close()

    def spawn(self, argv, *, env=None):
        child = Child(argv, env=self.env if env is None else env, cwd=self.temp)
        self.stack.callback(child.stop)
        return child

    def wait_http(self, url, child, *, timeout=30):
        import httpx

        deadline = time.monotonic() + timeout
        with httpx.Client(trust_env=False, timeout=1) as client:
            while time.monotonic() < deadline:
                require(
                    child.process.poll() is None, "HTTP service exited before readiness"
                )
                try:
                    if client.get(url).status_code == 200:
                        self.owned_listener(child, urlsplit_port(url))
                        return
                except httpx.HTTPError:
                    pass
                time.sleep(0.1)
        raise AssertionError(
            "Private HTTP service readiness timeout (no logs disclosed)"
        )

    @staticmethod
    def owned_listener(child, listen_port):
        import psutil

        parent = psutil.Process(child.process.pid)
        # On Windows a venv python.exe launcher owns a real interpreter child.
        listeners = [
            connection
            for process in [parent, *parent.children(recursive=True)]
            for connection in process.net_connections(kind="tcp")
        ]
        require(
            any(
                c.status == psutil.CONN_LISTEN
                and c.laddr.ip == "127.0.0.1"
                and c.laddr.port == listen_port
                for c in listeners
            ),
            "Required loopback listener is not owned by this run's child process",
        )

    @diagnostics.traced(
        phase="postgres", step="start-and-migrate", action="start", expected_role="none"
    )
    def start_pg(self):
        import pgserver
        import psycopg
        from psycopg import sql

        binaries = Path(pgserver.__file__).parent / "pginstall" / "bin"
        suffix = ".exe" if os.name == "nt" else ""
        self.pg_ctl = binaries / f"pg_ctl{suffix}"
        initdb = binaries / f"initdb{suffix}"
        postgres = binaries / f"postgres{suffix}"
        if not all(p.is_file() for p in (initdb, postgres, self.pg_ctl)):
            raise Blocked("pgserver must supply installed PG16 binaries")
        self.pgdata = self.temp / "pgdata"
        command(
            [
                initdb,
                "-D",
                self.pgdata,
                "-U",
                "e2e",
                "-A",
                "trust",
                "--encoding=UTF8",
                "--no-locale",
            ],
            env=self.env,
            cwd=self.temp,
            label="private initdb",
        )
        # Register shutdown before readiness/migrations, including partial failures.
        pg = self.spawn(
            [
                postgres,
                "-D",
                self.pgdata,
                "-h",
                "127.0.0.1",
                "-p",
                self.pg_port,
                "-c",
                "max_connections=20",
                "-c",
                "shared_buffers=32MB",
            ]
        )
        self.stack.callback(self.stop_pg)
        params = {
            "host": "127.0.0.1",
            "hostaddr": "127.0.0.1",
            "port": self.pg_port,
            "user": "e2e",
            "password": "",
            "passfile": os.devnull,
            "sslmode": "disable",
            "gssencmode": "disable",
            "connect_timeout": 1,
        }
        deadline = time.monotonic() + 30
        while True:
            require(pg.process.poll() is None, "Private postgres exited during startup")
            try:
                with psycopg.connect(
                    **params, dbname="postgres", autocommit=True
                ) as conn:
                    require(
                        160000 <= conn.info.server_version < 170000,
                        "D13 requires PostgreSQL 16",
                    )
                    row = conn.execute("SHOW data_directory").fetchone()
                    require(
                        row is not None
                        and Path(row[0]).resolve() == self.pgdata.resolve(),
                        "Refusing a PostgreSQL cluster not created by this run",
                    )
                    conn.execute(
                        sql.SQL("CREATE DATABASE {}").format(
                            sql.Identifier(self.env["PGDATABASE"])
                        )
                    )
                break
            except psycopg.OperationalError:
                require(time.monotonic() < deadline, "Private PG readiness timeout")
                time.sleep(0.1)
        with psycopg.connect(**params, dbname=self.env["PGDATABASE"]) as conn:
            conn.execute("CREATE SCHEMA call_qa")
            conn.commit()
            migrations = sorted((ROOT / "api/db/migrations").glob("V*.sql"))
            require(bool(migrations), "Actual V*.sql migrations are required")
            for migration in migrations:
                # Exact source SQL, no regex edits or pre-existing/shared roles.
                conn.execute(
                    cast(LiteralString, migration.read_text(encoding="utf-8")),
                    prepare=False,
                )
                conn.commit()
        evidence(f"private PG16, actual SQL migrations applied: {len(migrations)}")

    def stop_pg(self):
        # This data directory was created by this run. No shared cluster commands.
        command(
            [
                self.pg_ctl,
                "stop",
                "-D",
                self.pgdata,
                "-m",
                "immediate",
                "-w",
                "-t",
                "10",
            ],
            env=self.env,
            cwd=self.temp,
            timeout=15,
            label="private PG cleanup",
        )

    @diagnostics.traced(
        phase="storage", step="start-private-s3", action="start", expected_role="none"
    )
    def start_s3(self):
        import boto3
        from botocore.config import Config

        child = self.spawn(
            [
                sys.executable,
                "-B",
                "-m",
                "moto.server",
                "-H",
                "127.0.0.1",
                "-p",
                self.s3_port,
            ]
        )
        self.wait_http(self.s3_url, child)
        self.s3 = boto3.client(
            "s3",
            endpoint_url=self.s3_url,
            region_name="us-east-1",
            aws_access_key_id=self.env["S3_ACCESS_KEY"],
            aws_secret_access_key=self.env["S3_SECRET_KEY"],
            config=Config(
                connect_timeout=3,
                read_timeout=5,
                retries={"max_attempts": 0},
                s3={"addressing_style": "path"},
            ),
        )
        self.stack.callback(self.s3.close)
        self.s3.create_bucket(Bucket=BUCKET)
        evidence("separate loopback moto S3 HTTP server and empty private bucket")

    @diagnostics.traced(
        phase="media",
        step="prepare-synthetic-mp3",
        action="generate",
        expected_role="none",
    )
    def make_audio(self):
        self.audio_path = self.temp / "Синтетический звонок D13.mp3"
        if self.args.mode == "offline":
            ffmpeg = shutil.which("ffmpeg")
            if not ffmpeg:
                raise Blocked(
                    "Install ffmpeg locally to generate the offline synthetic MP3"
                )
            command(
                [
                    ffmpeg,
                    "-nostdin",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=440:duration=12",
                    "-ac",
                    "1",
                    "-ar",
                    "44100",
                    "-codec:a",
                    "libmp3lame",
                    "-b:a",
                    "64k",
                    self.audio_path,
                ],
                env=self.env,
                cwd=self.temp,
                label="synthetic tone MP3",
            )
        else:
            shutil.copyfile(self.args.spoken_mp3, self.audio_path)
        self.audio = self.audio_path.read_bytes()
        require(
            len(self.audio) > 1000,
            "Synthetic playable MP3 must not be an ID3-only fake",
        )

    @diagnostics.traced(
        phase="server", step="start-serving", action="start", expected_role="none"
    )
    def start_server(self):
        self.manifest = self.temp / "public-ids.json"
        self.server = self.spawn(
            [
                sys.executable,
                "-B",
                "-m",
                "tests.e2e.server",
                "--port",
                self.app_port,
                "--dist",
                ROOT / "frontend/dist",
                "--public-manifest",
                self.manifest,
            ],
            # Opt in only this loopback API child, not workers or the browser.
            env={
                **self.env,
                "APP_ENV": "development",
                "SKYNET_LOCAL_BROWSER_SESSION": "1",
            },
        )
        self.wait_http(self.base + "/health", self.server)
        evidence("separate production FastAPI process ready")

    @diagnostics.traced(
        phase="server", step="restart", action="restart", expected_role="none"
    )
    def restart(self):
        if self.server is None:
            raise AssertionError("Cannot restart an unstarted server")
        self.server.stop()
        self.start_server()

    def start_worker(self, *, fail_stage=None):
        if self.args.mode == "live":
            require(
                fail_stage is None, "No stage doubles/failures allowed in live mode"
            )
            # Run the actual documented production CLI, not this test's callback.
            # runpy preserves its normal __main__ handling after the safety guard.
            code = (
                "from tests.e2e.isolation import install_network_guard; "
                "install_network_guard(); import runpy; "
                "runpy.run_module('pipelines.workspace_worker', run_name='__main__')"
            )
            return self.spawn([sys.executable, "-B", "-c", code, "--once"])
        self.audit = self.temp / f"worker-{uuid4().hex}.jsonl"
        argv = [
            sys.executable,
            "-B",
            "-m",
            "tests.e2e.offline_worker",
            "--audit",
            self.audit,
        ]
        if fail_stage:
            argv += ["--fail-stage", fail_stage]
        return self.spawn(argv)


def urlsplit_port(url):
    from urllib.parse import urlsplit

    parsed = urlsplit(url)
    return parsed.port or (443 if parsed.scheme == "https" else 80)


def prerequisites():
    missing = []
    for name in (
        "psycopg",
        "pgserver",
        "moto.server",
        "playwright.sync_api",
        "boto3",
        "httpx",
        "uvicorn",
        "psutil",
    ):
        try:
            exists = importlib.util.find_spec(name) is not None
        except ModuleNotFoundError:
            exists = False
        if not exists:
            missing.append(name)
    if missing:
        raise Blocked("Missing E2E dependencies: " + ", ".join(missing))
    if not (ROOT / "frontend/dist/index.html").is_file():
        raise Blocked(
            "Build the actual frontend first: npm ci; npm run build (frontend/)"
        )
    if (ROOT / ".env").exists():
        raise Blocked(
            "Use an isolated checkout without .env; this runner never reads it"
        )
