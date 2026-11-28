"""Translate the manager's selected action into a block service request."""
import httpx
from fastapi import HTTPException


def invoke(service, route, payload):
    try:
        response = httpx.post(f"http://{service}:8000/{route}", json=payload, timeout=180)
        response.raise_for_status()
        return response.json()
    except httpx.HTTPError:
        raise HTTPException(502, f"Сервис {service} не завершил обработку.") from None


def review_action(action, transcript, review, issues):
    roles = {"Оператор": "operator", "Клиент": "customer"}
    segments = [dict(id=str(i), speaker=roles.get(turn.speaker, "unknown"), startMs=round(turn.at*1000),
                     text=turn.text) for i, turn in enumerate(transcript)]
    if action == "summary":
        summary = invoke("summary", "summary", segments)["summary"]
        return {"answer": summary, "summary": summary}
    if action == "review":
        lines = [review.summary, *(f"{row['title']} — {row['detail']}" for row in review.findings)]
        return {"answer": "\n\n".join(filter(None, lines)), "review": review}
    findings = []
    evidence = {row["id"]: row.get("segments", [row["phrase"]]) for row in review.findings}
    for issue in issues:
        correction = review.corrections.get(issue.id)
        cited = evidence.get(issue.id, sorted({index for index, _, _ in issue.ranges}))
        if not any(segments[index]["speaker"] == "operator" for index in cited):
            raise HTTPException(422, "Для обратной связи выделите реплику оператора.")
        findings.append(dict(id=issue.id, text=issue.title, decision="edit" if correction else "accept",
                             segmentIds=[str(index) for index in cited], recommendation=correction))
    report = invoke("feedback", "feedback", {"segments": segments, "findings": findings})
    corrections = {fid: row["text"] for row in report["dialogue"] for fid in row["ids"]}
    return {"answer": report["feedback"], "body": "Во вложении разбор звонка.", "subject": "Разбор звонка",
            "corrections": corrections, "report": report}
