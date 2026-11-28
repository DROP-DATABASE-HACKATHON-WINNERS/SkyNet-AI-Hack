"""Private HTTP entry points for the seven-block call pipeline."""
import os

import httpx
from fastapi import FastAPI

from core.block3 import analyze
from core.block3.transport import Config, HTTPAdapters
from core.block6 import summarize
from core.block7.service import generate
from pipelines.analysis_service import emotions

summary_app = FastAPI()
feedback_app = FastAPI()
analysis_app = FastAPI()
emotion_app = FastAPI()


@summary_app.post("/summary")
def summary(dialogue: list[dict]):
    return {"summary": summarize(dialogue)}


@feedback_app.post("/feedback")
def feedback(payload: dict):
    return generate(payload)


@emotion_app.post("/emotions")
async def emotion_votes(targets: list[dict]):
    return await emotions(targets, include_evidence=True)


@analysis_app.post("/analysis")
async def run(call: dict):
    async with httpx.AsyncClient(timeout=120) as client:
        async def check_policy(payload):
            response = await client.post("http://policy:8000/policy/check", json=payload)
            response.raise_for_status()
            return response.json()

        async def check_fact(payload):
            response = await client.post("http://facts:8000/fact", json={key: payload[key] for key in (
                "claim", "quote", "spans", "conditions", "snapshot_id"
            )})
            response.raise_for_status()
            return response.json()

        policy = await client.get("http://policy:8000/policy/current")
        policy.raise_for_status()
        call.update(policy.json(), snapshot_id=os.environ["BLOCK5_SNAPSHOT_ID"])
        config = Config(os.environ["BLOCK3_GPT_URL"], os.environ["BLOCK3_GPT_MODEL"],
                        os.environ["BLOCK3_GPT_KEY"], "http://localhost", "http://localhost")
        return await analyze(call, ask=HTTPAdapters(config).ask, policy=check_policy, fact=check_fact)
