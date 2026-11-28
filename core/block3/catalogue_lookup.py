"""Return catalogue evidence and verify supported dated price claims."""
import json
from core.block3.catalogue_search import read_catalogue
import re
from datetime import date
from decimal import Decimal

import psycopg


async def fact(payload):
    snapshot = payload["snapshot_id"]
    if "catalogue_query" in payload:
        query = payload["catalogue_query"]
        if not isinstance(query, dict) or set(query) - {"resource", "filters", "offset"}:
            raise ValueError("Invalid catalogue query")
        evidence = await read_catalogue(snapshot, query.get("resource"), query.get("filters"), query.get("offset", 0))
        if "claim" not in payload:
            return {"snapshot_id": snapshot, **evidence}
        # Keep published observations available to the reviewer even when the
        # claim cannot be verified for the date and conditions of the call.
    else:
        evidence = None
    unknown = {"verdict": "unknown", "snapshot_id": snapshot,
               "reason": "Недостаточно данных для однозначной проверки цены."}
    if evidence is not None:
        unknown["reason"] = ("Сведения закреплённого снимка; применимость к утверждению на дату звонка "
                             "не установлена. " + json.dumps(evidence, ensure_ascii=False, default=str))
    conditions = {key: entry["value"] for key, entry in payload["conditions"].items()}
    if not all(isinstance(conditions.get(k), str) for k in ("tariff", "region", "date")):
        return unknown
    # No interpretation of discounts, subscriptions, negations or composite claims.
    pattern = (r'Тариф\s+[«"]?' + re.escape(conditions["tariff"])
               + r'[»"]?\s+стоит\s+(\d+(?:[.,]\d+)?)\s*(?:рублей|рубля|рубль|₽)\s+в месяц\.?')
    price = re.fullmatch(pattern, payload["claim"].strip(), re.I)
    if not price:
        return unknown
    async with await psycopg.AsyncConnection.connect(connect_timeout=5) as conn:
        cursor = await conn.execute("""
            SELECT t.value, t.source_url FROM tariff_tool.lookup(%s,%s,%s,'monthly_price',%s) l
            JOIN tariff_tool.tariff_fact t USING (fact_id)
            WHERE l.status='matched' AND t.unit='RUB/month'
              AND NOT EXISTS (SELECT FROM tariff_tool.tariff_fact c WHERE c.snapshot_id=t.snapshot_id
                  AND c.region=t.region AND c.tariff_code=t.tariff_code
                  AND c.fact_key IN ('address_check_required','new_subscribers_only','connection_deadline'))
        """, (int(snapshot), conditions["tariff"], conditions["region"], date.fromisoformat(conditions["date"])))
        row = await cursor.fetchone()
    if not row:
        return unknown
    return {"verdict": "yes" if Decimal(str(row[0])) == Decimal(price[1].replace(",", ".")) else "no",
            "source": row[1], "snapshot_id": snapshot}
