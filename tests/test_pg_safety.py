"""Regression checks for native libpq routing, before any real client connection."""

import asyncio
import copy
import os
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest

from tests.pg_safety import (
    connection_parameters,
    pinned_environment,
    probe_environment,
    protect_postgres,
)

HOSTILE = {
    "PGHOST": "forbidden.invalid",
    "PGHOSTADDR": "203.0.113.19",
    "PGPORT": "5432",
    "PGUSER": "wrong-user",
    "PGDATABASE": "wrong-database",
    "PGSERVICE": "must-not-read-service",
    "PGSERVICEFILE": "must-not-read-service-file",
    "PGPASSFILE": "must-not-read-password-file",
    "PGOPTIONS": "-c search_path=must_not_use",
    "PGLOADBALANCEHOSTS": "random",
    "PG_FUTURE_ROUTING_ALIAS": "must-also-be-removed",
}


def test_probe_environment_scrubs_every_pg_prefix_without_mutating_source(private_pg):
    source = {"KEEP_SYNTHETIC": "yes", **HOSTILE}
    original = copy.deepcopy(source)
    clean = probe_environment(private_pg["dbname"], source)
    assert source == original
    assert {k: v for k, v in clean.items() if k.startswith("PG")} == pinned_environment(
        private_pg["dbname"]
    )
    assert clean["KEEP_SYNTHETIC"] == "yes"
    assert "PGSERVICE" not in clean and "PGSERVICEFILE" not in clean


def test_scrub_and_explicit_route_pinning_precede_native_connect(
    monkeypatch, private_pg
):
    for key, value in HOSTILE.items():
        monkeypatch.setenv(key, value)
    calls = []
    sentinel = object()

    def native(conninfo="", **kwargs):
        calls.append((conninfo, kwargs))
        return sentinel

    monkeypatch.setattr(psycopg, "connect", native)
    protect_postgres(monkeypatch, private_pg["dbname"])
    assert psycopg.connect() is sentinel
    assert calls == [("", connection_parameters(private_pg["dbname"]))]
    assert {
        k: v for k, v in os.environ.items() if k.startswith("PG")
    } == pinned_environment(private_pg["dbname"])


def test_positive_application_timeout_is_normalized_without_changing_destination(
    private_pg,
):
    with psycopg.connect(connect_timeout=10) as conn:
        row = conn.execute(
            "SELECT host(inet_server_addr()), inet_server_port(), current_user, current_database()"
        ).fetchone()
        assert row == ("127.0.0.1", 55437, "finalqa", private_pg["dbname"])
        assert conn.info.get_parameters()["connect_timeout"] == "5"


@pytest.mark.parametrize(
    ("entry", "conninfo", "kwargs"),
    [
        ("module", "", {"hostaddr": "203.0.113.19"}),
        ("class", "hostaddr=203.0.113.19", {}),
        ("async", "", {"hostaddr": "203.0.113.19"}),
        ("module", "", {"hostaddr": "127.0.0.1,203.0.113.19"}),
        ("class", "", {"host": "forbidden.invalid"}),
        ("module", "", {"port": 5432}),
        ("module", "service=must-not-resolve", {}),
        ("class", "", {"service": "must-not-resolve"}),
        ("module", "", {"dbname": "outside-this-session"}),
    ],
)
def test_bad_routing_is_rejected_before_native_connect(
    monkeypatch, private_pg, entry, conninfo, kwargs
):
    calls = []

    def native(*args, **params):
        calls.append((args, params))
        raise AssertionError("Native connect must never be reached")

    async def native_async(*args, **params):
        return native(*args, **params)

    monkeypatch.setattr(psycopg, "connect", native)
    monkeypatch.setattr(psycopg.Connection, "connect", native)
    monkeypatch.setattr(psycopg.AsyncConnection, "connect", native_async)
    protect_postgres(monkeypatch, private_pg["dbname"])
    with pytest.raises(AssertionError):
        if entry == "async":
            asyncio.run(psycopg.AsyncConnection.connect(conninfo, **kwargs))
        elif entry == "class":
            psycopg.Connection.connect(conninfo, **kwargs)
        else:
            psycopg.connect(conninfo, **kwargs)
    assert calls == []


@pytest.mark.parametrize(
    "key", ["PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE", "PG_FUTURE_ROUTING_ALIAS"]
)
def test_post_guard_env_injection_is_rejected_before_connect(
    monkeypatch, private_pg, key
):
    calls = []

    def native(*args, **kwargs):
        calls.append((args, kwargs))

    monkeypatch.setattr(psycopg, "connect", native)
    protect_postgres(monkeypatch, private_pg["dbname"])
    monkeypatch.setenv(key, HOSTILE[key])
    with pytest.raises(AssertionError):
        psycopg.connect()
    assert calls == []


def test_fresh_child_scrubs_poisoned_pg_routing_and_connects_only_private_pg(
    private_pg,
):
    code = """
import sys
import psycopg
import pytest
from tests.pg_safety import protect_postgres
from tests.support import no_network

dbname = sys.stdin.read().strip()
with pytest.MonkeyPatch.context() as patch:
    protect_postgres(patch, dbname)
    no_network(patch)
    with psycopg.connect() as conn:
        row = conn.execute(
            'SELECT host(inet_server_addr()), inet_server_port(), current_user, current_database()'
        ).fetchone()
        assert row == ('127.0.0.1', 55437, 'finalqa', dbname), repr(row)
print('private-pg-ok')
"""
    env = {**probe_environment(private_pg["dbname"]), **HOSTILE}
    result = subprocess.run(
        [sys.executable, "-B", "-c", code],
        input=private_pg["dbname"],
        env=env,
        text=True,
        capture_output=True,
        cwd=Path(__file__).resolve().parents[1],
        timeout=20,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "private-pg-ok"
