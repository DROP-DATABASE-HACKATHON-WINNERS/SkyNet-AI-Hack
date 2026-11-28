"""Backward-compatible probe CLI and module alias; implementation lives in core.

Alias the module itself so monkeypatching the historical public inference hooks
continues to affect main(), rather than copying functions with different globals.
"""

from __future__ import annotations

import sys
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import block1_runtime as _runtime

if __name__ == "__main__":
    raise SystemExit(_runtime.main(sys.argv[1:]))

sys.modules[__name__] = _runtime
