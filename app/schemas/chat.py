from typing import Any, Literal

from pydantic import BaseModel, Field


class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str


class ChatRequest(BaseModel):
    session_id: str | None = None
    message: str = Field(min_length=1)
    history: list[ChatMessage] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class Citation(BaseModel):  # placeholder Day 3
    source: str
    snippet: str | None = None


class Action(BaseModel):  # placeholder Day 3
    type: str
    reason: str | None = None


class LLMChatOutput(BaseModel):  # WAJIB dipatuhi model
    answer: str
    citations: list[Citation] = Field(default_factory=list)
    actions: list[Action] = Field(default_factory=list)


class ChatResponse(BaseModel):  # envelope final (server-side)
    request_id: str
    model: str
    prompt_version: str
    data: LLMChatOutput


class ErrorResponse(BaseModel):
    request_id: str
    error: str
    detail: str | None = None
