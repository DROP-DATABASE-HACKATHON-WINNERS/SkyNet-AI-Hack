"""UTF-8 file/stdout entry point: python -m core.block3 CALL.json."""

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from .transport import Config, HTTPAdapters, decode_object


async def _run(call: dict[str, Any], config: Config) -> dict[str, Any]:
    from . import analyze

    adapters = HTTPAdapters(config)
    return await analyze(
        call, ask=adapters.ask, policy=adapters.policy, fact=adapters.fact
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Block 3: analyze a UTF-8 JSON call; emit one UTF-8 JSON report.",
        epilog=(
            "Config: BLOCK3_GPT_URL (full chat/completions URL), BLOCK3_GPT_MODEL "
            "(gpt-...), BLOCK3_GPT_KEY, BLOCK3_POLICY_URL, BLOCK3_FACT_URL. "
            "Optional BLOCK3_TIMEOUT_SECONDS: positive finite seconds (default 30). "
            "HTTPS or strict loopback HTTP only; no redirects. See BLOCK3_RUN.md."
        ),
    )
    parser.add_argument("call_file", metavar="CALL.json", type=Path)
    args = parser.parse_args(argv)
    try:
        # utf-8-sig also accepts the BOM produced by Windows PowerShell 5.1.
        call = decode_object(args.call_file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, UnicodeError):
        print("Block 3: invalid or unreadable UTF-8 JSON input", file=sys.stderr)
        return 2
    try:
        config = Config.from_env()
    except ValueError as exc:
        # Config messages contain only fixed setting names, never values.
        print(f"Block 3: {exc}", file=sys.stderr)
        return 2
    try:
        report = asyncio.run(_run(call, config))
        output = json.dumps(report, ensure_ascii=False, allow_nan=False) + "\n"
        # Do not use stdin or the console's locale-dependent output encoding.
        sys.stdout.buffer.write(output.encode("utf-8"))
        sys.stdout.buffer.flush()
    except KeyboardInterrupt:
        print("Block 3: interrupted", file=sys.stderr)
        return 130
    except Exception as exc:
        # Neither provider bodies, transcript text, paths, URLs nor tracebacks
        # belong on stderr. Model/input validation is a failure, never a clean run.
        raise SystemExit("Block 3: analysis failed; no success report") from exc
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
