"""Semantic persistence assertions independent of artifact object packing."""

import json


def _contains(value, fragment):
    if isinstance(fragment, dict) and isinstance(value, dict):
        if all(key in value and value[key] == item for key, item in fragment.items()):
            return True
    elif value == fragment:
        return True
    children = (
        value.values()
        if isinstance(value, dict)
        else value
        if isinstance(value, list)
        else ()
    )
    return any(_contains(child, fragment) for child in children)


def persisted(objects, result):
    if not objects:
        raise AssertionError("Production must persist real JSON artifacts in S3")
    payloads = [json.loads(body) for body in objects.values()]
    # No assumptions about keys, number of objects, stage envelopes or bundling.
    for items, fields in (
        (result["segments"], ("id", "speaker", "text", "startMs")),
        (result["findings"], ("id", "text", "recommendation", "segmentIds")),
    ):
        for item in items:
            fragment = {key: item[key] for key in fields}
            if not any(_contains(payload, fragment) for payload in payloads):
                raise AssertionError(
                    "Published evidence is not persisted in S3 artifacts"
                )


def immutable(before, after):
    if not before or not all(after.get(key) == value for key, value in before.items()):
        raise AssertionError("Prior immutable S3 artifacts changed or disappeared")
