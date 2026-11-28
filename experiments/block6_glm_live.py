"""Opt-in live GLM checks of Block 6 v2 with synthetic calls and a fixture /fact."""

import argparse
import json
import os
import re
from decimal import Decimal
from pathlib import Path

import httpx

from core.block6 import summarize

BASE = "https://routerai.ru/api/v1"
MODEL = "z-ai/glm-5.3-flash"
ROUTE = "z-ai"
LIMIT = Decimal(5)
PRIOR_RESERVE = Decimal("0.05164041121668")
CAP = 512
FACT = "http://analysis:8000/fact"  # intercepted locally, never sent over the wire
TARIFF = "Северный маяк"
CODE = "NORTH-42"
CASES = {
    "match": [
        ("customer", "Интересует NORTH-42. Сколько он стоит по моему адресу?", -0.5),
        ("operator", "Стоимость пока неизвестна. Узнаю и перезвоню завтра.", 0),
    ],
    "no-match": [
        ("customer", "Интернет не работает после оплаты.", None),
        ("operator", "Зарегистрировал обращение № 204, передал его в поддержку.", 0),
        ("customer", "Связи пока нет, буду ждать.", -0.5),
    ],
    "fact-down": [
        ("customer", "Хочу узнать, подключён ли NORTH-42 в доме восемь.", None),
        ("operator", "Пока не знаем, нужно уточнить наличие покрытия.", 0.5),
        ("customer", "Тогда заявку не оформляйте.", 0),
    ],
}


def rate_bound(http, payload):
    response = http.get(f"{BASE}/models/{MODEL}/endpoints")
    response.raise_for_status()
    (route,) = [r for r in response.json()["data"]["endpoints"] if r["tag"] == ROUTE]
    rates = {k: Decimal(str(v)) for k, v in route["pricing"].items()}
    size = len(json.dumps(payload, ensure_ascii=True).encode()) + 1024
    if not (
        route["status"] == 0
        and not route.get("variable_pricings")
        and route.get("currency", "RUB") == "RUB"
        and {"prompt", "completion"}
        <= rates.keys()
        <= {"prompt", "completion", "input_cache_read"}
        and all(
            v.is_finite() and v >= 0 and route["pricing_units"][k] == "token"
            for k, v in rates.items()
        )
        and "max_tokens" in route["supported_parameters"]
        and CAP <= route["max_completion_tokens"]
        and size + CAP <= route["context_length"]
    ):
        raise RuntimeError("Route terms not bounded; no POST")
    return 2 * (
        size * max(rates["prompt"], rates.get("input_cache_read", 0))
        + CAP * rates["completion"]
    )


def run(http, headers, ledger, case):
    requests = []

    def dispatch(req):
        url = str(req.url)
        requests.append(url)
        if req.method != "POST":
            raise AssertionError("Unexpected method")
        if url == FACT:
            assert requests == [FACT] and "Authorization" not in req.headers
            assert json.loads(req.content) == {
                "snapshot_id": "42",
                "catalogue_query": {
                    "resource": "tariff_fact",
                    "filters": {"fact_key": "name"},
                    "offset": 0,
                },
            }
            return (
                httpx.Response(503)
                if case == "fact-down"
                else httpx.Response(
                    200,
                    json={
                        "snapshot_id": "42",
                        "resource": "tariff_fact",
                        "next_offset": None,
                        "rows": [
                            {
                                "snapshot_id": 42,
                                "fact_key": "name",
                                "tariff_code": CODE,
                                "region": "Тест",
                                "value": TARIFF,
                            }
                        ],
                    },
                )
            )
        assert requests == [FACT, BASE + "/chat/completions"]
        body = json.loads(req.content)
        user = json.loads(body["messages"][1]["content"])
        if case == "match":
            assert user["catalogue_context"][0]["value"] == TARIFF
        else:
            assert isinstance(user, list) and TARIFF not in str(user)
        # Only model and transport/billing options differ from the product request.
        body.update(
            model=MODEL,
            provider={"only": [ROUTE], "order": [ROUTE], "allow_fallbacks": False},
            max_tokens=CAP,
            reasoning={"effort": "none"},
        )
        bound = rate_bound(http, body)
        ledger.seek(0)
        previous = sum((Decimal(line.strip()) for line in ledger), PRIOR_RESERVE)
        if not 0 < bound <= LIMIT - previous:
            raise RuntimeError("Budget reservation rejected")
        ledger.write(str(bound) + "\n")
        ledger.flush()
        os.fsync(ledger.fileno())
        print(f"{case}: reserve={bound} RUB", flush=True)
        resp = http.post(BASE + "/chat/completions", json=body, headers=headers)
        print(f"{case}: HTTP {resp.status_code}", flush=True)
        if resp.status_code != 200:
            # No provider text, auth headers, or retry.
            raise RuntimeError("GLM HTTP failure")
        reply = resp.json()
        if (
            reply.get("model") != MODEL
            or reply["choices"][0].get("finish_reason") != "stop"
        ):
            print(f"{case}: model/finish_reason verification failed", flush=True)
            raise RuntimeError("Unexpected GLM completion")
        return httpx.Response(200, json=reply)

    dialogue = [{"speaker": s, "text": t, "emotion": e} for s, t, e in CASES[case]]
    summary = summarize(dialogue, transport=httpx.MockTransport(dispatch))
    print(f"{case}: {summary}", flush=True)
    assert requests == [FACT, BASE + "/chat/completions"]
    assert re.search("[А-Яа-я]", summary) and len(summary) <= 1200
    if case == "no-match":
        assert "204" in summary and TARIFF.casefold() not in summary.casefold()
    if case == "match":
        assert "завтра" in summary.lower() and not re.search(
            r"\d+\s*(руб|₽)", summary.lower()
        )
    if case == "fact-down":
        assert TARIFF.casefold() not in summary.casefold()
        # The customer requested no order. Nobody confirmed its actual status.
        assert not re.search(
            r"заявк[аиу]\s+не\s+(?:создавал|создан|оформлял|оформлен)",
            summary.casefold(),
        ), "Request not to create an order was turned into a confirmed outcome"


def usage(http, headers):
    response = http.get(BASE + "/key", headers=headers)
    response.raise_for_status()
    return Decimal(str(response.json()["data"]["usage"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument(
        "--ledger",
        type=Path,
        required=True,
        help="New persistent reservation file for this authorized run",
    )
    parser.add_argument(
        "--key-file", type=Path, help="Optional local RouterAI dotenv file"
    )
    args = parser.parse_args()
    if not os.getenv("ROUTERAI_API_KEY") and args.key_file:
        for line in args.key_file.read_text(encoding="utf-8-sig").splitlines():
            if line.startswith("ROUTERAI_API_KEY="):
                os.environ["ROUTERAI_API_KEY"] = (
                    line.partition("=")[2].strip().strip("\"'")
                )
    key = os.environ["ROUTERAI_API_KEY"]
    if not re.fullmatch(r"[A-Za-z0-9._-]+", key):
        raise SystemExit("Invalid key configuration")
    os.environ.update(BLOCK6_FACT_URL=FACT, BLOCK6_SNAPSHOT_ID="42")
    with (
        args.ledger.open("x+", encoding="ascii") as ledger,
        httpx.Client(timeout=60, trust_env=False) as http,
    ):
        headers = {"Authorization": "Bearer " + key}
        before = usage(http, headers)
        failures = []
        try:
            for case in CASES:
                try:
                    run(http, headers, ledger, case)
                except AssertionError:
                    failures.append(case)
                    print(f"{case}: output check failed")
        finally:
            print("Key usage delta (RUB):", usage(http, headers) - before, flush=True)
        if failures:
            raise SystemExit("Failed summary checks: " + ", ".join(failures))
