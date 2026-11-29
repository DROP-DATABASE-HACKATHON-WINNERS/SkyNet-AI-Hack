"""Internal HTTP boundary for the team's emotion and conversation models."""
import json
import os

import httpx
from fastapi import FastAPI, HTTPException
from core.block3 import analyze
from core.block3.catalogue_lookup import fact
from core.block3.catalogue_search import ask_with_catalogue
from core.block3.transport import Config, HTTPAdapters
from experiments.block2.text import PROMPT, validate_batch
from experiments.block2.core import text_vote

app = FastAPI()


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/analysis")
async def analyse(call: dict):
    config = dict(os.environ)
    if not config.get("BLOCK3_POLICY_URL"):
        config["BLOCK3_POLICY_URL"] = "http://127.0.0.1:8000/policy"
    adapters = HTTPAdapters(Config.from_env(config), catalogue=ask_with_catalogue)

    return await analyze(call, ask=adapters.ask, policy=adapters.policy, fact=adapters.fact)


@app.post("/policy")
async def policy_lookup(payload: dict):
    return {"verdict": "insufficient", "policy_version": payload["policy_version"],
            "reason": "Внешний справочник регламентов не настроен."}


@app.post("/fact")
async def fact_lookup(payload: dict):
    try:
        return await fact(payload)
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(422, "Invalid fact lookup") from exc


@app.post("/emotions")
async def emotions(targets: list[dict]):
    return await score_emotions(targets, url=os.environ["EMOTION_TEXT_URL"],
                                key=os.environ["EMOTION_TEXT_KEY"], model=os.environ["EMOTION_TEXT_MODEL"])


async def score_emotions(targets: list[dict], *, url: str, key: str, model: str):
    results = {}
    async with httpx.AsyncClient(timeout=60, trust_env=False) as client:
        for start in range(0, len(targets), 12):
            batch = targets[start:start + 12]
            response = await client.post(url, headers={"Authorization": "Bearer " + key},
                json={"model": model, "temperature": 0,
                      "messages": [{"role": "system", "content": PROMPT},
                                   {"role": "user", "content": json.dumps(batch, ensure_ascii=False)}]})
            response.raise_for_status()
            rows = validate_batch(batch, json.loads(response.json()["choices"][0]["message"]["content"]))
            for item in batch:
                ident = item["id"]
                results[ident] = text_vote(ident, item["text"], rows[ident])
    return results
