"""Bounded code-only diagnostics. Never format an exception, locator or payload."""

import json
import re
from contextlib import contextmanager
from functools import wraps

_current = {
    "phase": "preflight",
    "step": "start",
    "action": "validate",
    "expectedRole": "none",
}
_failed = None
_last = None
_events = 0
MAX_EVENTS = 256


def reset():
    global _current, _failed, _last, _events
    _current = {
        "phase": "preflight",
        "step": "start",
        "action": "validate",
        "expectedRole": "none",
    }
    _failed, _last, _events = None, None, 0


def mark(*, phase=None, step=None, action=None, expected_role=None):
    global _last, _events
    values = {
        "phase": phase,
        "step": step,
        "action": action,
        "expectedRole": expected_role,
    }
    for key, value in values.items():
        if value is not None:
            if not re.fullmatch(r"[a-z][a-z0-9.-]{0,63}", value):
                raise ValueError("Diagnostic identifiers must be static bounded codes")
            _current[key] = value
    if _current != _last and _events < MAX_EVENTS:
        print(json.dumps({"status": "STEP", **_current}), flush=True)
        _last, _events = dict(_current), _events + 1


@contextmanager
def operation(**codes):
    global _failed
    previous = dict(_current)
    mark(**codes)
    try:
        yield
    except BaseException:
        if _failed is None:
            _failed = dict(_current)
        raise
    finally:
        _current.update(previous)


def traced(**codes):
    def decorate(function):
        @wraps(function)
        def wrapper(*args, **kwargs):
            with operation(**codes):
                return function(*args, **kwargs)

        return wrapper

    return decorate


def report(status, error):
    # Only a fixed category, never error text / repr / traceback or class name.
    failure = (
        "timeout"
        if type(error).__name__ in ("TimeoutError", "TimeoutExpired")
        else "assertion"
        if isinstance(error, AssertionError)
        else "blocked"
        if status == "BLOCKED"
        else "unexpected"
    )
    result = {"status": status, **(_failed or _current), "failure": failure}
    print(json.dumps(result), flush=True)
    return result
