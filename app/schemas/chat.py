import uuid
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints


class ChatRequest(BaseModel):
    message: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20_000)
    ]
    file_ids: list[uuid.UUID] = Field(default_factory=list)  # attachments: a later segment
