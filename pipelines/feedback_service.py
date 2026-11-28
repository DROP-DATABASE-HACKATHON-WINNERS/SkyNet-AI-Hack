import hmac
import os
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.headerregistry import Address
from typing import Literal

from fastapi import FastAPI, Header, HTTPException
from pydantic import Base64Bytes, BaseModel, Field

from core.mail_settings import MailConnection

app = FastAPI(title="SkyNet Feedback", docs_url=None, redoc_url=None, openapi_url=None)
SMTP_PROVIDERS = {"yandex": "smtp.yandex.ru", "mailru": "smtp.mail.ru"}
MAX_AUDIO_ATTACHMENT = 18 * 1024 * 1024


class Attachment(BaseModel):
    media_type: Literal["application/pdf", "audio/mpeg"]
    data: Base64Bytes = Field(max_length=MAX_AUDIO_ATTACHMENT)


class Delivery(BaseModel):
    recipient: str = Field(min_length=3, max_length=254, pattern=r"^[^\s@,;<>]+@[^\s@,;<>]+$")
    subject: str = Field(min_length=1, max_length=180, pattern=r"^[^\r\n]+$")
    body: str = Field(min_length=1, max_length=18_000)
    message_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    connection: MailConnection | None = None
    attachments: list[Attachment] = Field(default_factory=list, max_length=2)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/send")
@app.post("/send-with-attachments")
def send(delivery: Delivery, authorization: str = Header(default="")):
    token = os.getenv("FEEDBACK_SERVICE_TOKEN", "").strip()
    if not token or not hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        raise HTTPException(401, "Unauthorized")
    return deliver_message(delivery)


def deliver_message(delivery: Delivery):
    connection = delivery.connection
    sender_name = ""
    if connection:
        hostname, sender = SMTP_PROVIDERS[connection.provider], connection.sender
        tls, port = "ssl", 465
        username, password = sender, connection.password.get_secret_value()
        sender_name = connection.name
    else:
        hostname, sender = os.getenv("SMTP_HOST", "").strip(), os.getenv("SMTP_FROM", "").strip()
        tls = os.getenv("SMTP_TLS", "starttls")
        port = int(os.getenv("SMTP_PORT", "465" if tls == "ssl" else "587"))
        username, password = os.getenv("SMTP_USER"), os.getenv("SMTP_PASSWORD", "")
    if not hostname or not re.fullmatch(r"[^\s@,;<>]+@[^\s@,;<>]+", sender) or tls not in {"starttls", "ssl"}:
        raise HTTPException(503, "Mail transport not configured")
    message = EmailMessage()
    try:
        message["From"] = Address(display_name=sender_name, addr_spec=sender)
        message["To"] = Address(addr_spec=delivery.recipient)
        if connection and connection.replyTo:
            message["Reply-To"] = Address(addr_spec=connection.replyTo)
    except ValueError as error:
        raise HTTPException(422, "Invalid mail address") from error
    message["Subject"] = delivery.subject
    message["Message-ID"] = f"<{delivery.message_id}@{sender.rsplit('@', 1)[1]}>"
    message.set_content(delivery.body)
    for attachment in delivery.attachments:
        maintype, subtype = attachment.media_type.split("/")
        filename = "skynet-feedback.pdf" if subtype == "pdf" else "skynet-recording.mp3"
        message.add_attachment(attachment.data, maintype=maintype, subtype=subtype, filename=filename)
    context = ssl.create_default_context()
    try:
        if tls == "ssl":
            smtp = smtplib.SMTP_SSL(hostname, port, timeout=12, context=context)
        else:
            smtp = smtplib.SMTP(hostname, port, timeout=12)
        with smtp:
            if tls == "starttls":
                smtp.starttls(context=context)
            if username:
                smtp.login(username, password)
            smtp.send_message(message)
    except smtplib.SMTPRecipientsRefused as error:
        raise HTTPException(422, "Recipient rejected") from error
    except smtplib.SMTPAuthenticationError as error:
        raise HTTPException(422, "SMTP authentication rejected") from error
    except (smtplib.SMTPDataError, smtplib.SMTPSenderRefused) as error:
        if error.smtp_code == 552:
            raise HTTPException(413, "Mail size rejected") from error
        raise HTTPException(422, "Mail content rejected") from error
    except (OSError, smtplib.SMTPException) as error:
        raise HTTPException(502, "Mail transport failed") from error
    return {"status": "sent"}
