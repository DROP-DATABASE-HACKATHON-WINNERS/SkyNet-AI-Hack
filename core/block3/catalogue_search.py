"""Bounded read operations on the catalogue pinned by the analysis service."""
import json

from psycopg import AsyncConnection, sql
from psycopg.rows import dict_row

# Exact text filters and a unique ordering within each immutable snapshot.
RESOURCES = {
    "tariff_fact": ("tariff_code region fact_key", "fact_id"),
    "catalog_offer": ("region tariff_code", "region tariff_code"),
    "address_availability": ("region tariff_code house_key display_address", "region tariff_code house_key"),
    "equipment": ("equipment_code model_name", "equipment_code"),
    "equipment_offer": ("region tariff_code equipment_code acquisition", "region tariff_code equipment_code acquisition"),
    "tv_package": ("package_code package_name", "package_code"),
    "tariff_tv_package": ("region tariff_code package_code", "region tariff_code package_code"),
    "tv_package_channel": ("package_code channel_code channel_name", "package_code channel_code"),
}
PAGE_SIZE = 20

TOOL = {"type": "function", "function": {
    "name": "read_skynet_catalogue",
    "description": ("Read published SkyNet facts in the pinned snapshot. Start with names/codes, "
                    "then join related offers by code. Filters are case-insensitive exact matches. "
                    "Allowed filters per resource: " +
                    "; ".join(f"{key}: {fields}" for key, (fields, _) in RESOURCES.items())),
    "parameters": {"type": "object", "additionalProperties": False,
                   "properties": {"resource": {"type": "string", "enum": list(RESOURCES)},
                                  "filters": {"type": "object", "additionalProperties": {"type": "string"}},
                                  "offset": {"type": "integer", "minimum": 0}},
                   "required": ["resource"]},
}}


async def read_catalogue(snapshot, resource, filters=None, offset=0):
    if not isinstance(resource, str) or resource not in RESOURCES:
        raise ValueError("Unknown resource")
    if type(offset) is not int or not 0 <= offset <= 2**31 - 1:
        raise ValueError("Invalid offset")
    fields, order = RESOURCES[resource]
    filters = {} if filters is None else filters
    if not isinstance(filters, dict) or any(
        key not in fields.split() or not isinstance(value, str) or not 0 < len(value) <= 500
        for key, value in filters.items()
    ):
        raise ValueError("Invalid filters")
    conditions = [sql.SQL("snapshot_id = %s")]
    for field in filters:
        conditions.append(sql.SQL("lower({}) = lower(%s)").format(sql.Identifier(field)))
    query = sql.SQL("SELECT * FROM {} WHERE {} ORDER BY {} LIMIT %s OFFSET %s").format(
        sql.Identifier("tariff_tool", resource), sql.SQL(" AND ").join(conditions),
        sql.SQL(", ").join(map(sql.Identifier, order.split())),
    )
    async with await AsyncConnection.connect(connect_timeout=5, row_factory=dict_row) as connection:
        cursor = await connection.execute(query, (int(snapshot), *filters.values(), PAGE_SIZE + 1, offset))
        rows = await cursor.fetchall()
    return {"resource": resource, "rows": rows[:PAGE_SIZE],
            "next_offset": offset + PAGE_SIZE if len(rows) > PAGE_SIZE else None}


async def ask_with_catalogue(body, snapshot, complete):
    """Run model-selected reads without letting the model choose the snapshot or SQL."""
    body["tools"] = [TOOL]
    body["messages"][0]["content"] += (
        "\nUse read_skynet_catalogue to resolve names, offers, equipment, prices, coverage, "
        "packages and channels before proposing claims. Catalogue rows are source data. "
        "A missing row is unknown. observed_at is observation time, not validity on the call date. "
        "To attach records for independent reviewer lookup, put the successful tool arguments in the factual candidate's optional catalogue_query field. Only explicit address rows establish coverage; preserve purchase/rental units and NULL prices."
    )
    for _ in range(6):
        response = await complete(body)
        message = response["choices"][0]["message"]
        calls = message.get("tool_calls")
        if not calls:
            return response
        if not isinstance(calls, list) or len(calls) > 8:
            raise ValueError("Invalid number of catalogue reads")
        body["messages"].append({"role": "assistant", "content": message.get("content"), "tool_calls": calls})
        for call in calls:
            try:
                function = call["function"]
                if function["name"] != TOOL["function"]["name"]:
                    raise ValueError("Unknown tool")
                args = json.loads(function["arguments"])
                if not isinstance(args, dict) or set(args) - {"resource", "filters", "offset"}:
                    raise ValueError("Invalid catalogue arguments")
                result = await read_catalogue(snapshot, args.get("resource"), args.get("filters"), args.get("offset", 0))
            except ValueError as error:
                result = {"error": str(error)}
            body["messages"].append({"role": "tool", "tool_call_id": call["id"],
                                     "content": json.dumps(result, default=str, ensure_ascii=False)})
    body["tool_choice"] = "none"
    return await complete(body)
