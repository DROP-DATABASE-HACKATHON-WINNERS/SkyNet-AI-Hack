from typing import Annotated, Literal

from pydantic import BaseModel, Field, SecretStr

MailAddress = Annotated[str, Field(min_length=3, max_length=254, pattern=r"^[^\s@,;<>]+@[^\s@,;<>]+\.[^\s@,;<>]+$")]


class MailConnection(BaseModel):
    provider: Literal["yandex", "mailru"]
    sender: MailAddress
    name: str = Field(default="", max_length=120, pattern=r"^[^\r\n]*$")
    replyTo: MailAddress | None = None
    password: SecretStr = Field(min_length=1, max_length=512)


class MailProfile(MailConnection):
    signature: str = Field(default="", max_length=1500)
