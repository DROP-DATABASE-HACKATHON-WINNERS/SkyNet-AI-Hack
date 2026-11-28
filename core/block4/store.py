"""Private single-file snapshots: immutable history plus an atomic current pointer.

Every read reloads the committed snapshot under a process-wide directory lock.
There is deliberately no per-app cache that could survive a failed publication
or cause two app instances in one process to overwrite each other's changes.
"""

import hashlib
import hmac
import json
import os
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from .validation import InvalidData, json_object, normalize, rule_text, token

_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


class StorageFailure(Exception):
    """Storage cannot be read or committed safely."""


class MissingVersion(Exception):
    """The requested historical policy does not exist."""


class PinMismatch(Exception):
    """The caller's two version fields or prompt do not agree."""


class StaleVersion(Exception):
    """Another publication has superseded the editor's base."""


@dataclass(frozen=True)
class Policy:
    version: str
    rules: tuple[tuple[str, str], ...]

    @property
    def prompt(self) -> str:
        return "\n".join(f"{identifier}: {text}" for identifier, text in self.rules)

    def wire(self) -> dict[str, str]:
        return {"policy_version": self.version, "policy_prompt": self.prompt}

    def rule_list(self) -> list[dict[str, str]]:
        return [{"id": identifier, "text": text} for identifier, text in self.rules]


def _canonical(value: dict[str, Any]) -> bytes:
    return json.dumps(
        value, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode("ascii")


def _checksum(value: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _rules(value: Any) -> tuple[tuple[str, str], ...]:
    if not isinstance(value, list) or not value:
        raise InvalidData("Invalid policy")
    result: list[tuple[str, str]] = []
    ids: set[str] = set()
    for rule in value:
        if not isinstance(rule, dict) or set(rule) != {"id", "text"}:
            raise InvalidData("Invalid policy")
        identifier, text = rule["id"], rule["text"]
        if (
            not token(identifier)
            or identifier in ids
            or not rule_text(text)
            or text != text.strip()
        ):
            raise InvalidData("Invalid policy")
        ids.add(identifier)
        result.append((identifier, text))
    return tuple(result)


class PolicyStore:
    def __init__(self, directory: Path) -> None:
        try:
            self.directory = directory.resolve()
            key = os.path.normcase(str(self.directory))
            with _LOCKS_GUARD:
                self._lock = _LOCKS.setdefault(key, threading.RLock())
            self.path = self.directory / "policy.json"
            with self._lock:
                self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
                if self.path.exists() or self.path.is_symlink():
                    self._read()
                else:
                    # An unexplained old/temp file is not a fresh empty store.
                    if any(self.directory.iterdir()):
                        raise StorageFailure("Policy storage unavailable")
                    seed_path = Path(__file__).with_name("seed.txt")
                    seed: list[dict[str, str]] = []
                    for line in seed_path.read_text(encoding="utf-8").splitlines():
                        identifier, separator, text = line.partition(": ")
                        if not separator:
                            raise InvalidData("Invalid seed")
                        seed.append({"id": identifier, "text": text})
                    rules = _rules(seed)
                    version = self._new_version({})
                    policy = Policy(version, rules)
                    self._write(
                        {
                            "schema": 1,
                            "current": version,
                            "versions": {version: policy.rule_list()},
                        }
                    )
        except Exception:
            raise StorageFailure("Policy storage unavailable") from None

    @staticmethod
    def _new_version(versions: dict[str, Any]) -> str:
        version = "v_" + uuid4().hex
        while version in versions:
            version = "v_" + uuid4().hex
        return version

    def _read(self) -> dict[str, Any]:
        try:
            if self.path.is_symlink() or not self.path.is_file():
                raise InvalidData("Invalid snapshot")
            envelope = json_object(self.path.read_bytes())
            if set(envelope) != {"schema", "current", "versions", "checksum"}:
                raise InvalidData("Invalid snapshot")
            checksum = envelope.pop("checksum")
            if (
                not isinstance(checksum, str)
                or len(checksum) != 64
                or not all(char in "0123456789abcdef" for char in checksum)
                or not hmac.compare_digest(checksum, _checksum(envelope))
                or type(envelope["schema"]) is not int
                or envelope["schema"] != 1
                or not token(envelope["current"])
            ):
                raise InvalidData("Invalid snapshot")
            versions = envelope["versions"]
            if (
                not isinstance(versions, dict)
                or not versions
                or envelope["current"] not in versions
            ):
                raise InvalidData("Invalid snapshot")
            for version, rules in versions.items():
                if not token(version):
                    raise InvalidData("Invalid snapshot")
                _rules(rules)
            return envelope
        except Exception:
            raise StorageFailure("Policy storage unavailable") from None

    def _write(self, snapshot: dict[str, Any]) -> None:
        temporary: Path | None = None
        descriptor: int | None = None
        try:
            envelope = {**snapshot, "checksum": _checksum(snapshot)}
            data = _canonical(envelope)
            descriptor, name = tempfile.mkstemp(
                prefix=".policy-", suffix=".tmp", dir=self.directory
            )
            temporary = Path(name)
            stream = os.fdopen(descriptor, "wb")
            descriptor = None  # The stream now owns and closes the descriptor.
            with stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            # The sole commit point. Resolve os.replace here for failure injection.
            # Nothing that can report a failed publication runs after this point.
            os.replace(temporary, self.path)
            temporary = None
        except Exception:
            raise StorageFailure("Policy storage unavailable") from None
        finally:
            if descriptor is not None:
                try:
                    os.close(descriptor)
                except OSError:
                    pass
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    # A leftover is never treated as a committed version.
                    pass

    @staticmethod
    def _policy(snapshot: dict[str, Any], version: str) -> Policy:
        versions = snapshot["versions"]
        if version not in versions:
            raise MissingVersion("Policy version unavailable")
        return Policy(version, _rules(versions[version]))

    def current(self) -> Policy:
        with self._lock:
            snapshot = self._read()
            return self._policy(snapshot, snapshot["current"])

    def pinned(
        self, version: str, call_version: str, prompt: str, *, editing: bool
    ) -> Policy:
        with self._lock:
            snapshot = self._read()
            if version != call_version:
                raise PinMismatch("Policy pin mismatch")
            policy = self._policy(snapshot, version)
            if prompt != policy.prompt:
                raise PinMismatch("Policy pin mismatch")
            if editing and snapshot["current"] != version:
                raise StaleVersion("Policy base is stale")
            return policy

    def publish(
        self, base: str, op: str, target: str | None, text: str
    ) -> tuple[bool, Policy]:
        with self._lock:
            snapshot = self._read()
            if snapshot["current"] != base:
                raise StaleVersion("Policy base is stale")
            policy = self._policy(snapshot, base)
            # Compare even for no_change: a stale writer must not claim success.
            if op == "no_change" or any(
                normalize(existing) == normalize(text) for _, existing in policy.rules
            ):
                return False, policy
            rules = list(policy.rules)
            if op == "refine":
                rules = [
                    (identifier, text if identifier == target else old)
                    for identifier, old in rules
                ]
            elif op == "add":
                # Never reuse a historical identity, even if formats later change.
                used_ids = {
                    rule["id"]
                    for historical in snapshot["versions"].values()
                    for rule in historical
                }
                identifier = "RULE_" + uuid4().hex
                while identifier in used_ids:
                    identifier = "RULE_" + uuid4().hex
                rules.append((identifier, text))
            else:
                raise InvalidData("Invalid editor operation")
            version = self._new_version(snapshot["versions"])
            updated = Policy(version, tuple(rules))
            snapshot["versions"][version] = updated.rule_list()
            snapshot["current"] = version
            self._write(snapshot)
            return True, updated
