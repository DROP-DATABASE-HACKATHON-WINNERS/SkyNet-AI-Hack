"""Subprocess probe: no test state/module globals can preserve clarification."""

import json
import os
import sys

import pytest
from fastapi.testclient import TestClient

from tests.pg_safety import protect_postgres
from tests.support import (
    ACCESS_CODE,
    MemoryS3,
    assert_status,
    chat,
    no_network,
    workspace,
)


def main():
    data = json.load(sys.stdin)
    with pytest.MonkeyPatch.context() as patch:
        protect_postgres(patch, os.environ["PGDATABASE"])
        no_network(patch)
        from api import recordings

        s3 = MemoryS3()
        for recording_id in data["ids"]:
            s3.seed(recording_id)
        patch.setattr(recordings, "storage", lambda: s3)
        from api.main import create_app

        with TestClient(create_app(), raise_server_exceptions=False) as client:
            assert_status(
                client.post("/api/calls/session", json={"code": ACCESS_CODE}), 200
            )
            if data.get("mode") == "folders":
                # Fresh process: no parent app globals or preceding journal read.
                folders = assert_status(
                    client.get("/api/calls/workspace/folders"), 200
                )["folders"]
                assert {
                    f["operatorId"]: (f["operatorName"], f["count"]) for f in folders
                } == {
                    operator_id: (item["name"], len(item["records"]))
                    for operator_id, item in data["folders"].items()
                }
                for operator_id, expected in data["folders"].items():
                    records = assert_status(
                        client.get(f"/api/calls/workspace/folders/{operator_id}"), 200
                    )["records"]
                    assert {r["id"] for r in records} == set(expected["records"])
                    assert len(records) == len(expected["records"])
                return
            assert workspace(client, data["recordingId"]) == data["expected"]
            state = assert_status(
                chat(
                    client, data["recordingId"], data["expected"]["revision"], "Эмоции"
                ),
                200,
            )
            assert state["actions"][-1]["stage"] == "emotions"


if __name__ == "__main__":
    main()
