"""One chat turn: the tool loop. Stream Claude's answer as SSE events, run the tools it
calls, send their results back, until it answers without a tool call. Then store it all.

The history sent to Claude only grows (append-only): every message goes back exactly as it was
sent or received, thinking blocks included. Claude Haiku 5.5 ties each thinking block to the
conversation before it, so editing an earlier message would invalidate the blocks after it.
"""

import logging
import time
import uuid
from collections.abc import AsyncGenerator, Sequence
from dataclasses import dataclass, field
from typing import Any, cast

import anthropic
import anyio
from anthropic import omit
from anthropic.types.beta import (
    BetaMessage,
    BetaMessageParam,
    BetaThinkingConfigParam,
    BetaToolResultBlockParam,
)
from fastapi.sse import ServerSentEvent
from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.prompts import SYSTEM_PROMPT
from app.agent.tools import toolset_for
from app.agent.tools.registry import ToolContext, run_tool
from app.clients.backend import BackendClient
from app.core.config import Effort
from app.core.security import CurrentUser
from app.db.readonly import ReadOnlyDB
from app.files.attached import AttachedFiles
from app.files.storage import FileStore
from app.llm.usage import Usage
from app.models import Conversation, Message
from app.repositories import conversations, files, messages, token_usage

logger = logging.getLogger(__name__)

MAX_TOKENS = 16_000  # the hidden thinking counts toward it too
MAX_ROUNDS = 15  # model requests per user message
THINKING_BETA = "thinking-binding-controls-2026-08-01"  # thinking.block_binding
FALLBACK_BETA = "server-side-fallback-2026-07-01"  # fallbacks="default"
# Models that accept server-side fallback (docs: Server-side fallback, Availability).
# Haiku 5.5 is not one of them: a refusal there ends the turn with REFUSED.
FALLBACK_MODELS = {"claude-opus-5-6", "claude-opus-5-5", "claude-sonnet-5-6", "claude-sonnet-5-5"}
# Prefix-bound thinking blocks that no longer match (e.g. after SYSTEM_PROMPT changed) are
# dropped instead of failing the request. Thinking itself is always on for Haiku 5.5.
THINKING: BetaThinkingConfigParam = {
    "type": "adaptive",
    "block_binding": {"prefix_mismatch_behavior": "drop_block"},
}
RETRYABLE = {"overloaded_error", "rate_limit_error", "api_error"}
BUSY = "Layanan AI sedang sibuk atau tidak terjangkau. Coba kirim lagi sebentar lagi."
REJECTED = "Layanan AI menolak permintaan ini. Hubungi admin bila terus terjadi."
REFUSED = "Asisten tidak dapat menjawab permintaan ini."
GARBLED = "Jawaban AI tidak terbaca dengan benar. Coba kirim lagi."
TOO_MANY_STEPS = "Pertanyaan ini butuh terlalu banyak langkah. Coba persempit pertanyaannya."


@dataclass(frozen=True)
class Turn:
    conversation_id: uuid.UUID
    user_message: Message
    model: str
    effort: Effort
    user: CurrentUser  # tools call the backend with this user's token


@dataclass
class Reply:
    """What a turn has produced so far. It is stored even when the turn ends early."""

    parts: list[dict[str, Any]] = field(default_factory=list)  # what the user sees
    # Finished tool rounds: the response that called tools, and the results sent back.
    rounds: list[tuple[BetaMessage, list[BetaToolResultBlockParam]]] = field(default_factory=list)
    text: str = ""  # text of the current round only
    final: BetaMessage | None = None  # the response that ended the turn without a tool call
    notice: dict[str, Any] | None = None
    # For the log line of the turn (and the daily quota: usage).
    usage: Usage = field(default_factory=Usage)
    tool_calls: int = 0
    request_ids: list[str] = field(default_factory=list)  # Anthropic's, one per response
    started: float = field(default_factory=time.monotonic)
    first_shown: float | None = None  # when the first text or tool chip was sent

    @property
    def status(self) -> str:
        return "error" if self.notice else "complete" if self.final else "stopped"

    def shown(self) -> None:
        if self.first_shown is None:
            self.first_shown = time.monotonic()

    def add_text(self, delta: str) -> None:
        self.text += delta
        if self.parts and self.parts[-1]["type"] == "text":
            self.parts[-1]["text"] += delta
        else:  # the first text, or text after a chip or a table
            self.parts.append({"type": "text", "text": delta})

    def steps(self) -> list[BetaMessageParam]:
        """The finished rounds as API messages, to send after the stored history."""
        params: list[dict[str, Any]] = []
        for response, results in self.rounds:
            params.append({"role": "assistant", "content": _content(response)})
            params.append({"role": "user", "content": results})
        return cast(list[BetaMessageParam], params)  # same shape as messages.api_history


def title_from(text: str, filenames: Sequence[str] = ()) -> str:
    """A conversation's title from its first message: "Konversi <file>" when a file is
    attached (as the frontend mock names it), else the first line; at most 48 characters."""
    if filenames:
        line = f"Konversi {filenames[0].rsplit('.', 1)[0]}"
    else:
        line = text.strip().splitlines()[0]
    return line if len(line) <= 48 else line[:47].rstrip() + "…"


async def run_turn(
    session: AsyncSession,
    client: anthropic.AsyncAnthropic,
    backend: BackendClient,
    readonly: ReadOnlyDB | None,
    store: FileStore,
    turn: Turn,
) -> AsyncGenerator[ServerSentEvent]:
    assistant_id = uuid.uuid4()
    yield ServerSentEvent(
        event="meta",
        data={
            "conversation": await conversations.get_summary(session, turn.conversation_id),
            "user_message": conversations.shown(turn.user_message),
            "assistant_message_id": str(assistant_id),
        },
    )

    reply = Reply()
    attached = await files.of_conversation(session, turn.user.user_id, turn.conversation_id)
    ctx = ToolContext(
        backend,
        turn.user,
        readonly,
        files=AttachedFiles(store, {f.id: f for f in attached}),
        session=session,
        conversation_id=turn.conversation_id,
    )
    toolset = toolset_for(turn.user, sql_available=readonly is not None)
    fallback = turn.model in FALLBACK_MODELS
    try:
        history = await messages.api_history(session, turn.conversation_id)
        for _ in range(MAX_ROUNDS):
            reply.text = ""
            async with client.beta.messages.stream(
                model=turn.model,
                max_tokens=MAX_TOKENS,
                system=SYSTEM_PROMPT,
                tools=toolset.params,
                messages=[*history, *reply.steps()],
                thinking=THINKING,
                output_config={"effort": turn.effort},  # a change resets the history cache
                cache_control={"type": "ephemeral"},  # the growing history is read from cache
                # If the model declines, the API retries on a fallback model (not on Haiku).
                fallbacks="default" if fallback else omit,
                betas=[THINKING_BETA, FALLBACK_BETA] if fallback else [THINKING_BETA],
            ) as stream:
                if stream.request_id:
                    reply.request_ids.append(stream.request_id)
                async for delta in stream.text_stream:
                    if not reply.text and reply.parts and reply.parts[-1]["type"] == "text":
                        delta = "\n\n" + delta  # this round's text right after the last one's
                    reply.add_text(delta)
                    reply.shown()
                    yield ServerSentEvent(event="text_delta", data={"text": delta})
                response = await stream.get_final_message()
            reply.usage.add(response.usage)

            # Tools run only on "tool_use". On max_tokens or refusal a tool call may be cut off.
            if response.stop_reason != "tool_use":
                reply.final = response
                break
            results: list[BetaToolResultBlockParam] = []
            for call in response.content:
                if call.type != "tool_use":
                    continue
                reply.tool_calls += 1
                tool = toolset.tools.get(call.name)
                chip = None
                if tool is not None and tool.label:  # show_table has none: its table shows
                    chip = {
                        "type": "tool",
                        "id": call.id,
                        "name": call.name,
                        "label": tool.label,
                        "status": "running",
                    }
                    reply.parts.append(chip)
                    reply.shown()
                    yield ServerSentEvent(
                        event="tool_start", data={k: chip[k] for k in ("id", "name", "label")}
                    )
                result, status = await run_tool(tool, ctx, call)
                results.append(result)
                if chip:
                    chip["status"] = status
                    yield ServerSentEvent(
                        event="tool_end", data={k: chip[k] for k in ("id", "status", "label")}
                    )
                # Parts a tool added (a table): the event is named after the part's type.
                for part in ctx.take_parts():
                    reply.parts.append(part)
                    data = {k: v for k, v in part.items() if k != "type"}
                    yield ServerSentEvent(event=part["type"], data=data)
            reply.rounds.append((response, results))  # all results of a round in one message
        else:  # no break: every round called a tool
            reply.notice = {"message": TOO_MANY_STEPS, "retryable": False}

        if reply.final is not None and reply.final.stop_reason == "refusal":
            reply.notice = {"message": REFUSED, "retryable": False}
        if reply.notice:
            yield ServerSentEvent(event="error", data=reply.notice)
        else:
            usage = {
                "input_tokens": reply.usage.input_tokens,
                "output_tokens": reply.usage.output_tokens,
            }
            yield ServerSentEvent(event="usage", data=usage)
            stop_reason = reply.final.stop_reason if reply.final else None
            yield ServerSentEvent(event="done", data={"stop_reason": stop_reason})
    except anthropic.APIError as exc:
        logger.warning(
            "Claude request failed",
            extra={
                "conversation_id": str(turn.conversation_id),
                "error": type(exc).__name__,
                "anthropic_request_id": getattr(exc, "request_id", None),
            },
        )
        reply.notice = _notice_for(exc)
        yield ServerSentEvent(event="error", data=reply.notice)
    except ValueError:  # the SDK could not parse a streamed tool input at all
        logger.exception(
            "Unreadable response", extra={"conversation_id": str(turn.conversation_id)}
        )
        reply.notice = {"message": GARBLED, "retryable": True}
        yield ServerSentEvent(event="error", data=reply.notice)
    finally:
        # Runs on every way out, also when the user presses stop: the request is then
        # cancelled, and the shield keeps that cancellation from stopping these writes.
        with anyio.CancelScope(shield=True):
            try:
                await _save_turn(session, turn, assistant_id, reply)
            finally:
                _log_turn(turn, reply)


def _log_turn(turn: Turn, reply: Reply) -> None:
    """One JSON line per turn: what it cost and how long it took. Never the text."""
    final = reply.final
    now = time.monotonic()
    logger.info(
        "chat turn",
        extra={
            "conversation_id": str(turn.conversation_id),
            "user_id": str(turn.user.user_id),
            "model": final.model if final else turn.model,
            "effort": turn.effort,
            "status": reply.status,
            "stop_reason": final.stop_reason if final else None,
            "tool_calls": reply.tool_calls,
            **reply.usage.as_dict(),
            "latency_ms": round((now - reply.started) * 1000),
            # Until the user saw something: the first text or tool chip.
            "ttft_ms": round((reply.first_shown - reply.started) * 1000)
            if reply.first_shown is not None
            else None,
            "anthropic_request_ids": reply.request_ids,
        },
    )


def _notice_for(exc: anthropic.APIError) -> dict[str, Any]:
    """Busy or unreachable is worth a retry; anything else (bad key, bad request) is not."""
    if isinstance(exc, anthropic.APIConnectionError) or (
        isinstance(exc, anthropic.APIStatusError) and exc.type in RETRYABLE
    ):
        return {"message": BUSY, "retryable": True}
    return {"message": REJECTED, "retryable": False}


def _content(response: BetaMessage) -> list[dict[str, Any]]:
    return [block.to_dict() for block in response.content]  # exactly as received


async def _save_turn(
    session: AsyncSession, turn: Turn, assistant_id: uuid.UUID, reply: Reply
) -> None:
    """Store the turn (also a partial one), add its tokens to the user's day and release the
    turn lock.

    Each finished tool round becomes two hidden messages (display NULL): the response that
    called the tools and the tool results. The last message carries what the user saw.
    """
    seq = await messages.next_seq(session, turn.conversation_id)
    for response, results in reply.rounds:
        session.add_all(
            [
                Message(
                    conversation_id=turn.conversation_id,
                    seq=seq,
                    role="assistant",
                    kind="assistant",
                    api_content=_content(response),
                    model=response.model,
                    effort=turn.effort,
                    stop_reason=response.stop_reason,
                    usage=response.usage.to_dict(),
                ),
                Message(
                    conversation_id=turn.conversation_id,
                    seq=seq + 1,
                    role="user",
                    kind="tool_results",
                    api_content=list(results),
                ),
            ]
        )
        seq += 2

    final = reply.final
    # A tool call without its result must never be replayed (the API rejects it). That is
    # the case when the turn stopped mid-round: then only the text the user saw is kept.
    if final is not None and not any(block.type == "tool_use" for block in final.content):
        content = _content(final)
    else:
        content = [{"type": "text", "text": reply.text}] if reply.text else []

    parts = [
        {**part, "status": "error"} if part.get("status") == "running" else part
        for part in reply.parts
    ]
    if reply.notice:
        parts.append(
            {"type": "notice", "tone": "error", "title": "Jawaban terhenti", **reply.notice}
        )
    session.add(
        Message(
            id=assistant_id,
            conversation_id=turn.conversation_id,
            seq=seq,
            role="assistant",
            kind="assistant",
            api_content=content,
            display={"parts": parts, "status": reply.status},
            search_text="\n".join(p["text"] for p in parts if p["type"] == "text"),
            model=final.model if final else turn.model,
            effort=turn.effort,
            stop_reason=final.stop_reason if final else None,
            usage=final.usage.to_dict() if final else None,
        )
    )
    await token_usage.add(session, turn.user.user_id, reply.usage)
    await session.execute(
        update(Conversation)
        .where(Conversation.id == turn.conversation_id)
        .values(last_message_at=func.now(), turn_started_at=None)
    )
    await session.commit()
