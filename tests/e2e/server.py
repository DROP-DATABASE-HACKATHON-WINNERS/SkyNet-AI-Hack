"""Separate real ASGI process serving the actual production build."""

import argparse
import json
from pathlib import Path

from tests.e2e.isolation import install_network_guard


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--dist", type=Path, required=True)
    parser.add_argument("--public-manifest", type=Path, required=True)
    args = parser.parse_args()
    install_network_guard()
    import uvicorn

    from api.local_session import create_router as local_session_router
    from api.main import create_app
    from api.recordings import PUBLIC_RECORDING_IDS

    # Documented public allowlist constant, not a replacement of any route/storage.
    args.public_manifest.write_text(
        json.dumps(list(PUBLIC_RECORDING_IDS)), encoding="utf-8"
    )
    application = create_app(static_dir=args.dist)
    application.include_router(local_session_router(args.port))
    uvicorn.run(
        application,
        host="127.0.0.1",
        port=args.port,
        access_log=False,
        log_level="critical",
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
