"""Fail-closed libpq isolation shared by session setup and fresh-process probes."""

import os
import re

import psycopg
from psycopg.conninfo import conninfo_to_dict

PRIVATE_PG = {
    "host": "127.0.0.1",
    "hostaddr": "127.0.0.1",  # libpq otherwise lets PGHOSTADDR override host routing.
    "port": 55437,
    "user": "finalqa",
    "password": "",
    "passfile": os.devnull,
    "sslmode": "disable",
    "gssencmode": "disable",
    "options": "",
    "connect_timeout": 5,
}
ENV_PARAMETERS = {
    "PGHOST": "host",
    "PGHOSTADDR": "hostaddr",
    "PGPORT": "port",
    "PGUSER": "user",
    "PGDATABASE": "dbname",
    "PGPASSWORD": "password",
    "PGPASSFILE": "passfile",
    "PGSSLMODE": "sslmode",
    "PGGSSENCMODE": "gssencmode",
    "PGOPTIONS": "options",
    "PGCONNECT_TIMEOUT": "connect_timeout",
}


def connection_parameters(dbname):
    assert dbname == "postgres" or re.fullmatch(r"final_tests_[0-9a-f]{32}", dbname), (
        "Only the disposable admin/session database is allowed"
    )
    return {**PRIVATE_PG, "dbname": dbname}


def pinned_environment(dbname):
    params = connection_parameters(dbname)
    return {env: str(params[key]) for env, key in ENV_PARAMETERS.items()}


def probe_environment(dbname, source=None):
    assert dbname != "postgres", "Probes may only use the private session database"
    source = os.environ if source is None else source
    # Remove ALL PG* settings, not a fixed list of currently known routing aliases.
    clean = {
        key: value for key, value in source.items() if not key.upper().startswith("PG")
    }
    return {**clean, **pinned_environment(dbname)}


def protect_postgres(patch, dbname, *, allow_admin=False):
    """Scrub before any connection and guard native libpq, including child probes."""
    assert dbname != "postgres"
    expected_env = pinned_environment(dbname)
    for key in list(os.environ):
        if key.upper().startswith("PG"):
            patch.delenv(key, raising=False)
    for key, value in expected_env.items():
        patch.setenv(key, value)
    allowed_databases = {dbname, "postgres"} if allow_admin else {dbname}
    real_connect = psycopg.connect
    real_class_connect = psycopg.Connection.connect
    real_async_connect = psycopg.AsyncConnection.connect

    def checked_parameters(conninfo, kwargs):
        inherited = {
            key.upper(): value
            for key, value in os.environ.items()
            if key.upper().startswith("PG")
        }
        assert inherited == expected_env, "Unexpected libpq environment before connect"
        settings = conninfo_to_dict(conninfo)
        assert not ({"service", "servicefile"} & (settings.keys() | kwargs.keys())), (
            "Service-based libpq routing is forbidden"
        )
        actual_db = kwargs.get("dbname", settings.get("dbname", dbname))
        assert actual_db in allowed_databases, "libpq database outside this session"
        pinned = connection_parameters(actual_db)
        for key, expected in pinned.items():
            if key == "connect_timeout":
                # A harness time bound, not a routing restriction: normalize below.
                continue
            actual = kwargs.get(key, settings.get(key, expected))
            assert str(actual) == str(expected), "libpq settings outside private PG"
        # Equality is checked BEFORE entering native libpq, including both routing fields.
        assert pinned["host"] == pinned["hostaddr"] == "127.0.0.1"
        assert pinned["port"] == 55437 and pinned["user"] == "finalqa"
        return {**kwargs, **pinned}

    def guarded_connect(conninfo="", **kwargs):
        return real_connect(conninfo, **checked_parameters(conninfo, kwargs))

    def guarded_class_connect(cls, conninfo="", **kwargs):
        return real_class_connect(conninfo, **checked_parameters(conninfo, kwargs))

    async def guarded_async_connect(cls, conninfo="", **kwargs):
        return await real_async_connect(
            conninfo, **checked_parameters(conninfo, kwargs)
        )

    patch.setattr(psycopg, "connect", guarded_connect)
    patch.setattr(psycopg.Connection, "connect", classmethod(guarded_class_connect))
    patch.setattr(
        psycopg.AsyncConnection, "connect", classmethod(guarded_async_connect)
    )
