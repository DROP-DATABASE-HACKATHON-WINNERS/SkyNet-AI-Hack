from typing import Annotated

from pydantic import BaseModel, StringConstraints


class TaskInput(BaseModel):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


class TaskOutput(BaseModel):
    result: str
