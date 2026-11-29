"""Test-only process isolation. Never import this module into production."""

import os
import socket
import threading
from pathlib import Path
from urllib.parse import urlsplit


def clean_environment(home: Path) -> dict[str, str]:
    # An allowlist, NOT an inherited environment with a few secrets removed.
    keep = {
        "PATH",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "SYSTEMDRIVE",
        "PROCESSOR_ARCHITECTURE",
        "NUMBER_OF_PROCESSORS",
        "LANG",
        "LC_ALL",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "PROGRAMW6432",
        "PROGRAMDATA",
        "ALLUSERSPROFILE",
        "PUBLIC",
        "USERNAME",
        "USERDOMAIN",
        "HOMEDRIVE",
        "HOMEPATH",
    }
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    env.update(
        {
            "HOME": str(home),
            "USERPROFILE": str(home),
            "APPDATA": str(home),
            "LOCALAPPDATA": str(home),
            "TMP": str(home),
            "TEMP": str(home),
            "TMPDIR": str(home),
            "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1",
            "AWS_EC2_METADATA_DISABLED": "true",
            "AWS_CONFIG_FILE": os.devnull,
            "AWS_SHARED_CREDENTIALS_FILE": os.devnull,
            "NO_PROXY": "*",
            "no_proxy": "*",
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "DO_NOT_TRACK": "1",
            "ANONYMIZED_TELEMETRY": "false",
        }
    )
    return env


def install_network_guard() -> None:
    """Python traffic only to explicitly owned ports / opted-in live endpoints.

    libpq uses native sockets: its PG* routing is separately pinned by the parent.
    This is a safety guard, not a stage/storage/HTTP implementation double.
    """
    allowed: set[tuple[str, int]] = set()
    for url in os.environ["E2E_ALLOWED_URLS"].split(";"):
        parts = urlsplit(url)
        host = parts.hostname
        assert host and parts.scheme in ("http", "https")
        port = parts.port or (443 if parts.scheme == "https" else 80)
        allowed.add((host, port))
        for result in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
            address = result[4][0]
            assert isinstance(address, str)
            allowed.add((address, port))
    connect = socket.socket.connect
    connect_ex = socket.socket.connect_ex
    socketpair = socket.socketpair
    local = threading.local()

    def permitted(address):
        return (
            not isinstance(address, tuple)
            or address[:2] in allowed
            or (getattr(local, "pair", False) and address[0] in ("127.0.0.1", "::1"))
        )

    def checked_connect(sock, address):
        if not permitted(address):
            raise OSError("E2E forbids traffic outside explicitly isolated endpoints")
        return connect(sock, address)

    def checked_connect_ex(sock, address):
        if not permitted(address):
            raise OSError("E2E forbids traffic outside explicitly isolated endpoints")
        return connect_ex(sock, address)

    def checked_pair(*args, **kwargs):
        local.pair = True
        try:
            return socketpair(*args, **kwargs)
        finally:
            local.pair = False

    socket.socket.connect = checked_connect
    socket.socket.connect_ex = checked_connect_ex
    socket.socketpair = checked_pair
