import uuid
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints

from app.core.config import Effort


class ChatRequest(BaseModel):
    message: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20_000)
    ]
    file_ids: list[uuid.UUID] = Field(default_factory=list, max_length=5)  # from POST /files
    # Template mappings the user named with @"name" in the message.
    mapping_ids: list[uuid.UUID] = Field(default_factory=list, max_length=5)
    effort: Effort | None = None  # None: settings.llm_effort
