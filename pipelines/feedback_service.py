import hmac
import os
import re
import smtplib
import ssl
from email.message import EmailMessage

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

app = FastAPI(title="SkyNet Feedback", docs_url=None, redoc_url=None, openapi_url=None)


class Delivery(BaseModel):
    recipient: str = Field(min_length=3, max_length=254, pattern=r"^[^\s@,;<>]+@[^\s@,;<>]+$")
    subject: str = Field(min_length=1, max_length=180, pattern=r"^[^\r\n]+$")
    body: str = Field(min_length=1, max_length=16_000)
    message_id: str = Field(pattern=r"^[0-9a-f]{64}$")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/send")
def send(delivery: Delivery, authorization: str = Header(default="")):
    token = os.getenv("FEEDBACK_SERVICE_TOKEN", "").strip()
    if not token or not hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        raise HTTPException(401, "Unauthorized")
    hostname, sender = os.getenv("SMTP_HOST", "").strip(), os.getenv("SMTP_FROM", "").strip()
    tls = os.getenv("SMTP_TLS", "starttls")
    if not hostname or not re.fullmatch(r"[^\s@,;<>]+@[^\s@,;<>]+", sender) or tls not in {"starttls", "ssl"}:
        raise HTTPException(503, "Mail transport not configured")
    port = int(os.getenv("SMTP_PORT", "465" if tls == "ssl" else "587"))
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = sender, delivery.recipient, delivery.subject
    message["Message-ID"] = f"<{delivery.message_id}@{sender.rsplit('@', 1)[1]}>"
    message.set_content(delivery.body)
    context = ssl.create_default_context()
    try:
        if tls == "ssl":
            smtp = smtplib.SMTP_SSL(hostname, port, timeout=12, context=context)
        else:
            smtp = smtplib.SMTP(hostname, port, timeout=12)
        with smtp:
            if tls == "starttls":
                smtp.starttls(context=context)
            if username := os.getenv("SMTP_USER"):
                smtp.login(username, os.getenv("SMTP_PASSWORD", ""))
            smtp.send_message(message)
    except smtplib.SMTPRecipientsRefused as error:
        raise HTTPException(422, "Recipient rejected") from error
    except (OSError, smtplib.SMTPException) as error:
        raise HTTPException(502, "Mail transport failed") from error
    return {"status": "sent"}
