"""What a tool is, and how one call of it is run.

A tool is a Pydantic input model (its JSON schema is what the model sees), an async handler
and a short label for the chip in the chat. Handlers return plain JSON data: totals are
computed here in Python, so the model never has to add numbers up itself.
"""

import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal, cast

from anthropic.types.beta import BetaToolParam, BetaToolResultBlockParam, BetaToolUseBlock
from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.backend import BackendClient, BackendError
from app.core.security import CurrentUser
from app.db.readonly import ReadOnlyDB
from app.excel.templates import ImportKind
from app.files.attached import AttachedFiles

logger = logging.getLogger(__name__)

MAX_LOGGED_REASON = 200

ToolStatus = Literal["done", "error", "forbidden"]


class ToolError(Exception):
    """A tool cannot do what was asked; the message tells the model why. log: what the log says
    instead, when the message may quote the query."""

    def __init__(self, message: str, log: str | None = None) -> None:
        super().__init__(message)
        self.log = log or message


@dataclass
class ToolContext:
    """What a handler may use during one turn: the backend (called with the user's own
    token), the read-only database (admin SQL tool), the conversation's files, the AI database
    and the conversation (import jobs), the datasets fetched so far, and the parts it adds to
    the answer. sample_kind: mapping a sample file of the master page's Upload Template, in no
    conversation (app/agent/sample.py); apply_mapping then maps only to that template."""

    backend: BackendClient
    user: CurrentUser
    readonly: ReadOnlyDB | None = None
    files: AttachedFiles | None = None
    session: AsyncSession | None = None
    conversation_id: uuid.UUID | None = None
    sample_kind: ImportKind | None = None
    call_id: str = ""  # the tool call being run (set by run_tool)
    datasets: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    parts: list[dict[str, Any]] = field(default_factory=list)

    def save_dataset(self, rows: list[dict[str, Any]]) -> str:
        """Keep every row for show_table. Its id is the id of the tool call that fetched it:
        the API never repeats those, so an id from an earlier turn never names new data."""
        self.datasets[self.call_id] = rows
        return self.call_id

    def take_parts(self) -> list[dict[str, Any]]:
        """The parts a tool added (e.g. a table), to send and store; the list is emptied."""
        parts = self.parts.copy()
        self.parts.clear()
        return parts


@dataclass(frozen=True)
class Tool[In: BaseModel]:
    name: str
    description: str
    input_model: type[In]
    handler: Callable[[ToolContext, In], Awaitable[dict[str, Any]]]
    label: str | None  # shown to the user while the tool runs, e.g. "Data proyek";  None: no chip.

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
        _log_failure(ctx, call.name, "error", "tool tidak ada")
        return _error(call.id, f"Tool {call.name} tidak ada"), "error"
    ctx.call_id = call.id
    try:
        args = tool.input_model.model_validate(call.input)
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        _log_failure(ctx, call.name, "error", f"Input tidak valid: {problems}")
        return _error(call.id, f"Input tidak valid: {problems}"), "error"
    try:
        result = await tool.handler(ctx, args)
    except ToolError as exc:
        _log_failure(ctx, call.name, "error", exc.log)
        return _error(call.id, str(exc)), "error"
    except BackendError as exc:
        status: ToolStatus = "forbidden" if exc.status_code == 403 else "error"
        reason = f"Backend menolak ({exc.status_code}): {exc.message}"
        _log_failure(ctx, call.name, status, reason)
        return _error(call.id, reason), status
    content = json.dumps(result, ensure_ascii=False)
    return {"type": "tool_result", "tool_use_id": call.id, "content": content}, "done"


def _log_failure(ctx: ToolContext, tool: str, status: ToolStatus, reason: str) -> None:
    """One JSON line per failed call: which tool and why. Never its input."""
    logger.warning(
        "tool failed",
        extra={
            "tool": tool,
            "status": status,
            "reason": reason[:MAX_LOGGED_REASON],
            "conversation_id": str(ctx.conversation_id) if ctx.conversation_id else None,
        },
    )


def _error(tool_use_id: str, message: str) -> BetaToolResultBlockParam:
    return {"type": "tool_result", "tool_use_id": tool_use_id, "content": message, "is_error": True}
