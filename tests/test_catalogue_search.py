import asyncio
import json

import pytest

from core.block3 import catalogue_search as catalogue


def test_factchecker_can_follow_equipment_code(monkeypatch):
    queries = []

    async def read(snapshot, resource, filters, offset):
        queries.append((snapshot, resource, filters))
        return {"rows": [{"equipment_code": "router"}]}

    async def complete(body):
        count = len(queries)
        if count == 2:
            message = {"content": '{"items":[]}'}
        else:
            args = [{"resource": "equipment"}, {"resource": "equipment_offer",
                    "filters": {"equipment_code": "router"}}][count]
            message = {"tool_calls": [{"id": str(count), "function": {
                "name": "read_skynet_catalogue", "arguments": json.dumps(args)}}]}
        return {"choices": [{"message": message}]}

    monkeypatch.setattr(catalogue, "read_catalogue", read)
    body = {"messages": [{"role": "system", "content": "check facts"}]}
    asyncio.run(catalogue.ask_with_catalogue(body, "7", complete))
    assert queries == [("7", "equipment", None), ("7", "equipment_offer", {"equipment_code": "router"})]


@pytest.mark.parametrize("resource, filters", [
    ("call_qa.word", {}), ("equipment", {"snapshot_id": "2"}), ("tv_package", {"call_id": "8"})])
def test_only_catalogue_filters(resource, filters):
    with pytest.raises(ValueError):
        asyncio.run(catalogue.read_catalogue("1", resource, filters))
