"""Run with python -m pipelines.workspace_worker [--once]."""

import argparse
import sys
import time
from typing import Any

from core.workspace_jobs import WorkspaceError, run_once


def _execute(stage: str, context: dict[str, Any]) -> dict[str, Any]:
    # No model imports on an empty queue (including --once).
    from core.workspace_stages import execute

    return execute(stage, context)


def main() -> int:
    parser = argparse.ArgumentParser(description="Process final_ws rerun actions")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--poll-seconds", type=float, default=2.0)
    parser.add_argument(
        "--lease-seconds",
        type=int,
        default=1800,
        help="Maximum time without progress; allow long ASR (default: 1800 seconds)",
    )
    parser.add_argument(
        "--attempt-seconds",
        type=int,
        default=7200,
        help="Absolute attempt deadline, even with checkpoints (default: 7200 seconds)",
    )
    args = parser.parse_args()
    if (
        not 0 < args.poll_seconds <= 3600
        or args.lease_seconds <= 0
        or args.attempt_seconds <= 0
    ):
        parser.error(
            "poll interval must be in (0, 3600]; lease/deadline must be positive"
        )
    try:
        while True:
            try:
                claimed = run_once(
                    _execute,
                    lease_seconds=args.lease_seconds,
                    attempt_seconds=args.attempt_seconds,
                )
            except WorkspaceError:
                print("Workspace queue unavailable.", file=sys.stderr)
                if args.once:
                    return 1
                time.sleep(args.poll_seconds)
                continue
            if args.once:
                return 0
            if not claimed:
                time.sleep(args.poll_seconds)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
