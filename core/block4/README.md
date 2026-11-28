# Block 4: standalone policy service

This is an internal service, not mounted in the public application. Use Python
3.11 and the existing FastAPI, httpx and uvicorn dependencies. From the repository
root, set `BLOCK4_POLICY_DIR` to a dedicated private directory and optionally set
`BLOCK4_EDITOR_TOKEN` and `ROUTERAI_API_KEY` through your private environment.
Do not put keys, recordings or caller payloads in repository files.

```sh
python -m uvicorn core.block4:app_from_env --factory --host 127.0.0.1 --port 8004 --workers 1
```

The default store is `data/block4`. New directories are created with mode 0700
where supported; files use private temporary-file permissions. On Windows,
provision an owner-only inherited ACL on the directory. Existing directories
must already be private. Run only one process per directory on a trusted local
filesystem. Separate apps inside that process share the same directory lock.
This is not a cross-process/distributed lock or a power-loss storage protocol.

## API and Block 3 pinning

`GET http://127.0.0.1:8004/policy/current` requires no authentication and returns
`policy_version` and the complete `policy_prompt`. Every rule is one `ID: text`
line. All 20 initial rules are bundled in `seed.txt`; no PDF, external files or
network access are required to initialize or read a policy. Existing stores are
never reseeded or migrated to the new seed implicitly.

Configure Block 3's checker URL as
`http://127.0.0.1:8004/policy/check`. Capture both current fields when making a
call snapshot; retain them in `call`, together with `snapshot_id`, `conditions`
and the complete ordered `words`. The outer `policy_version` must match the
call's version, and its prompt must exactly match that stored historical version.
Send the entire call, including continuation and metadata, not just selected words:

```json
{
  "call": {
    "words": [
      {"id": 0, "text": "Здравствуйте", "speaker": "operator", "start_ms": 0, "end_ms": 500}
    ],
    "policy_version": "<captured version>",
    "policy_prompt": "<exact captured complete prompt>",
    "snapshot_id": "snapshot-1",
    "conditions": {}
  },
  "spans": [[0, 0]],
  "question": "Оператор поприветствовал клиента?",
  "policy_version": "<same captured version>"
}
```

The check response contains only `verdict`, `reason`, `rule`, `policy_version`.
`rule` is a published rule ID; it can be null for `insufficient`. A provider
failure is an HTTP error, never an `insufficient` assessment. Checks use the
historical policy even after a newer version is published, and do not write.

`POST /policy/feedback` requires `Authorization: Bearer <editor token>`. Send
`call` as above, `policy_version`, `finding` and `comment` (nonblank strings),
without `question` or `spans`. Only the current version is editable. Example
feedback fields are `"finding": "Не уточнён удобный способ связи"` and
`"comment": "Если клиент просит перезвонить, уточнять удобный способ связи"`.
The editor is called once and valid edits publish immediately, with no second
approval. The response is `changed`, `policy_version`, `policy_prompt`.
Normalized duplicates, including refinements duplicating another rule, do not
publish a version. Refinements preserve identity; additions receive a fresh ID.

HTTP distinctions: malformed input 422; missing historical version 404; crossed
pins, prompt mismatch or stale edit 409; absent/invalid bearer 401; unconfigured
editing/model or unavailable/corrupt storage 503; invalid/failed upstream 502.
Missing model credentials do not prevent retrieval. Errors never echo input,
paths, keys or upstream responses. Loopback/trusted-network isolation is required:
policy reads and checks have no authentication; bearer protects editing only.
Do not expose this service on the public network without a separate gateway.

## Persistence and provider

`policy.json` contains a schema-validated, SHA-256-checksummed snapshot with all
immutable historical versions and the current version. Publishing flushes and
fsyncs a private temporary file in the same directory, then calls `os.replace`
as the single commit point. Failed replacement leaves the old snapshot intact;
all reads reload committed disk state. Publication compares the base again under
the shared lock, so concurrent same-base editors cannot overwrite a winner.
Corruption fails closed, including at startup; do not delete a corrupt snapshot
to trigger automatic reseeding. Restore a known-good backup instead. The checksum
detects accidental damage, not hostile modifications by a directory owner.

Only rule IDs/texts and version/checksum/schema metadata are persisted, never
calls, comments, credentials or raw model output. Whether a proposed rule is
sufficiently general and private still depends on model quality: there is no PII
detector and no guarantee of semantic correctness.

`RouterModel(key, transport=...)` supports an offline `httpx.MockTransport`.
Production transport sends exactly two messages to the fixed RouterAI HTTPS
endpoint using GLM 5.3 Flash, only darkbloom with no fallbacks, low reasoning,
4096 maximum tokens and JSON-object output. It has finite timeouts and no
redirects/retries or environment proxies. The exact Editor B and Checker C
instructions are in `model.py`; the complete pinned policy is supplied as data
in both role contexts. Truncated, non-JSON and non-stop completions fail closed.
