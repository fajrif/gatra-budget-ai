"""What a tool is, and how one call of it is run.

A tool is a Pydantic input model (its JSON schema is what the model sees), an async handler
and a short label for the chip in the chat. Handlers return plain JSON data: totals are
computed here in Python, so the model never has to add numbers up itself.
"""

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal, cast

from anthropic.types.beta import BetaToolParam, BetaToolResultBlockParam, BetaToolUseBlock
from pydantic import BaseModel, ValidationError

from app.clients.backend import BackendClient, BackendError
from app.core.security import CurrentUser

ToolStatus = Literal["done", "error", "forbidden"]


@dataclass(frozen=True)
class ToolContext:
    """What a handler may use: the backend, called with the user's own token."""

    backend: BackendClient
    user: CurrentUser


@dataclass(frozen=True)
class Tool[In: BaseModel]:
    name: str
    description: str
    input_model: type[In]
    handler: Callable[[ToolContext, In], Awaitable[dict[str, Any]]]
    label: str  # shown to the user while the tool runs, e.g. "Data proyek"

    def param(self) -> BetaToolParam:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": cast(Any, self.input_model.model_json_schema()),
            # The input streams as it is written and the API does not check it: run_tool does.
            "eager_input_streaming": True,
        }


async def run_tool(
    tool: Tool[Any] | None, ctx: ToolContext, call: BetaToolUseBlock
) -> tuple[BetaToolResultBlockParam, ToolStatus]:
    """Answer one tool call. A failure becomes an is_error result: the model reads it and can
    try again or explain, and the turn goes on."""
    if tool is None:
        return _error(call.id, f"Tool {call.name} tidak ada"), "error"
    try:
        args = tool.input_model.model_validate(call.input)
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        return _error(call.id, f"Input tidak valid: {problems}"), "error"
    try:
        result = await tool.handler(ctx, args)
    except BackendError as exc:
        status: ToolStatus = "forbidden" if exc.status_code == 403 else "error"
        return _error(call.id, f"Backend menolak ({exc.status_code}): {exc.message}"), status
    content = json.dumps(result, ensure_ascii=False)
    return {"type": "tool_result", "tool_use_id": call.id, "content": content}, "done"


def _error(tool_use_id: str, message: str) -> BetaToolResultBlockParam:
    return {"type": "tool_result", "tool_use_id": tool_use_id, "content": message, "is_error": True}
