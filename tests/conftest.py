"""Real private PG16, production routes and in-memory S3; no live model services."""

import os
import re
import sys
from pathlib import Path
from typing import LiteralString, cast
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tests.pg_safety import PRIVATE_PG, protect_postgres  # noqa: E402
from tests.support import ACCESS_CODE, MemoryS3, assert_status, no_network  # noqa: E402

PG = PRIVATE_PG
pytest_plugins = ("tests.worker_support",)


@pytest.fixture(scope="session")
def private_pg(request):
    """Never use an inherited database URL, drop/alter a shared role or shared schema."""
    name = "final_tests_" + uuid4().hex
    session_patch = pytest.MonkeyPatch()
    request.addfinalizer(session_patch.undo)
    # This must precede the FIRST admin connection, not just per-test setup.
    protect_postgres(session_patch, name, allow_admin=True)
    no_network(session_patch)
    with psycopg.connect(**PG, dbname="postgres", autocommit=True) as admin:
        assert 160000 <= admin.info.server_version < 170000, (
            "QA requires disposable PG16"
        )
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        with psycopg.connect(**PG, dbname=name) as conn:
            # Compose's FLYWAY_DEFAULT_SCHEMA creates this before V001.
            conn.execute("CREATE SCHEMA call_qa")
            conn.commit()
            # V006 creates a cluster-global role. Reuse an existing role unchanged.
            # Only the known CREATE/ALTER ROLE statements are omitted, no SQL errors hidden.
            role_row = conn.execute(
                "SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='skynet_tariff_reader')"
            ).fetchone()
            assert role_row is not None
            role_exists = role_row[0]
            migrations = sorted((ROOT / "api/db/migrations").glob("V*.sql"))
            assert migrations, "No production V*.sql migrations found"
            for migration in migrations:
                text = migration.read_text(encoding="utf-8")
                if migration.name == "V006__tariff_tool_readonly.sql" and role_exists:
                    text, count = re.subn(
                        r"CREATE ROLE skynet_tariff_reader\b[^;]*;|"
                        r"ALTER ROLE skynet_tariff_reader\b[^;]*;",
                        "",
                        text,
                    )
                    assert count == 3, (
                        "V006 role preamble changed; review fixture explicitly"
                    )
                # Trusted local migration source, never a browser/chat SQL value.
                conn.execute(cast(LiteralString, text), prepare=False)
                conn.commit()  # SET LOCAL in each migration has its intended transaction.
        yield {**PG, "dbname": name}
    finally:
        with psycopg.connect(**PG, dbname="postgres", autocommit=True) as admin:
            # Only this fixture's random private database is ever removed.
            admin.execute(
                sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name))
            )


@pytest.fixture
def connect(private_pg):
    return lambda: psycopg.connect(**private_pg)


@pytest.fixture(autouse=True)
def isolated_runtime(monkeypatch, private_pg):
    for key in list(os.environ):
        if key.startswith(("PG", "AWS_")) or any(
            marker in key
            for marker in ("API_KEY", "DATABASE_URL", "DSN", "BLOCK4", "BLOCK5")
        ):
            monkeypatch.delenv(key, raising=False)
    for key, value in {
        "PGHOST": "127.0.0.1",
        "PGHOSTADDR": "127.0.0.1",
        "PGPORT": "55437",
        "PGUSER": "finalqa",
        "PGDATABASE": private_pg["dbname"],
        "PGSSLMODE": "disable",
        "S3_ENDPOINT": "http://forbidden.invalid",
        "S3_ACCESS_KEY": "synthetic-only",
        "S3_SECRET_KEY": "synthetic-only",
        "S3_BUCKET": "team-datasets",
        "RECORDINGS_ACCESS_TOKEN": ACCESS_CODE,
        "TELEGRAM_BOT_TOKEN": "",
        "S3_ARTIFACT_KEY": "",
        "APP_ENV": "test",
        "AWS_EC2_METADATA_DISABLED": "true",
        "BLOCK5_SNAPSHOT_ID": "qa-snapshot-pinned-v1",
    }.items():
        monkeypatch.setenv(key, value)
    no_network(monkeypatch)
    protect_postgres(monkeypatch, private_pg["dbname"])
    # The normalized domain remains untouched. Reset only additive workspace tables
    # inside our database, so an earlier test's queued job cannot be claimed next.
    with psycopg.connect(**private_pg) as conn:
        tables = conn.execute(
            "SELECT schemaname, tablename FROM pg_tables "
            "WHERE schemaname NOT IN ('pg_catalog','information_schema','call_qa','tariff_tool') "
            "AND schemaname NOT LIKE 'pg_toast%'"
        ).fetchall()
        if tables:
            identifiers = sql.SQL(", ").join(
                sql.SQL("{}.{}").format(sql.Identifier(s), sql.Identifier(t))
                for s, t in tables
            )
            # No CASCADE: an unexpected cross-schema dependency must fail visibly.
            conn.execute(sql.SQL("TRUNCATE {} RESTART IDENTITY").format(identifiers))


@pytest.fixture
def s3(monkeypatch):
    from api import recordings

    backend = MemoryS3()
    monkeypatch.setattr(recordings, "storage", lambda: backend)
    return backend


@pytest.fixture
def app(s3):
    from api.main import create_app

    return create_app()


@pytest.fixture
def anonymous(app):
    from fastapi.testclient import TestClient

    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


@pytest.fixture
def client(app):
    from fastapi.testclient import TestClient

    with TestClient(app, raise_server_exceptions=False) as client:
        assert_status(
            client.post("/api/calls/session", json={"code": ACCESS_CODE}), 200
        )
        yield client


@pytest.fixture
def recording(client):
    from tests.support import upload

    return assert_status(upload(client), 201)["id"]
