"""One chat turn, without tools yet: stream Claude's answer as SSE events and store it.

The history sent to Claude only grows (append-only): every message goes back exactly as it was
sent or received, thinking blocks included. Claude Haiku 5.5 ties each thinking block to the
conversation before it, so editing an earlier message would invalidate the blocks after it.
"""

import logging
import uuid
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from typing import Any

import anthropic
import anyio
from anthropic import omit
from anthropic.types.beta import BetaMessage, BetaThinkingConfigParam
from fastapi.sse import ServerSentEvent
from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.prompts import SYSTEM_PROMPT
from app.core.config import Effort
from app.models import Conversation, Message
from app.repositories import conversations, messages

logger = logging.getLogger(__name__)

MAX_TOKENS = 16_000  # the hidden thinking counts toward it too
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


@dataclass(frozen=True)
class Turn:
    conversation_id: uuid.UUID
    user_message: Message
    model: str
    effort: Effort


def title_from(text: str) -> str:
    """A conversation's title from its first message: the first line, at most 48 characters."""
    line = text.strip().splitlines()[0]
    return line if len(line) <= 48 else line[:47].rstrip() + "…"


async def run_turn(
    session: AsyncSession, client: anthropic.AsyncAnthropic, turn: Turn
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

    text = ""  # the answer so far; kept when the turn ends early
    final: BetaMessage | None = None
    notice: dict[str, Any] | None = None
    fallback = turn.model in FALLBACK_MODELS
    try:
        async with client.beta.messages.stream(
            model=turn.model,
            max_tokens=MAX_TOKENS,
            system=SYSTEM_PROMPT,
            messages=await messages.api_history(session, turn.conversation_id),
            thinking=THINKING,
            output_config={"effort": turn.effort},  # a change resets the history cache
            cache_control={"type": "ephemeral"},  # the growing history is read from cache
            # If the model declines, the API retries on a fallback model (not on Haiku).
            fallbacks="default" if fallback else omit,
            betas=[THINKING_BETA, FALLBACK_BETA] if fallback else [THINKING_BETA],
        ) as stream:
            async for delta in stream.text_stream:
                text += delta
                yield ServerSentEvent(event="text_delta", data={"text": delta})
            final = await stream.get_final_message()

        if final.stop_reason == "refusal":
            notice = {"message": REFUSED, "retryable": False}
            yield ServerSentEvent(event="error", data=notice)
        else:
            usage = {
                "input_tokens": final.usage.input_tokens,
                "output_tokens": final.usage.output_tokens,
            }
            yield ServerSentEvent(event="usage", data=usage)
            yield ServerSentEvent(event="done", data={"stop_reason": final.stop_reason})
    except anthropic.APIError as exc:
        logger.warning(
            "Claude request failed",
            extra={"conversation_id": str(turn.conversation_id), "error": type(exc).__name__},
        )
        notice = _notice_for(exc)
        yield ServerSentEvent(event="error", data=notice)
    finally:
        # Runs on every way out, also when the user presses stop: the request is then
        # cancelled, and the shield keeps that cancellation from stopping these writes.
        with anyio.CancelScope(shield=True):
            await _save_answer(session, turn, assistant_id, text, final, notice)


def _notice_for(exc: anthropic.APIError) -> dict[str, Any]:
    """Busy or unreachable is worth a retry; anything else (bad key, bad request) is not."""
    if isinstance(exc, anthropic.APIConnectionError) or (
        isinstance(exc, anthropic.APIStatusError) and exc.type in RETRYABLE
    ):
        return {"message": BUSY, "retryable": True}
    return {"message": REJECTED, "retryable": False}


async def _save_answer(
    session: AsyncSession,
    turn: Turn,
    assistant_id: uuid.UUID,
    text: str,
    final: BetaMessage | None,
    notice: dict[str, Any] | None,
) -> None:
    """Store the assistant message (also a partial one) and release the turn lock."""
    if final is not None:
        content = [block.to_dict() for block in final.content]  # exactly as received
    else:  # stopped or failed mid-stream: keep the text the user already saw
        content = [{"type": "text", "text": text}] if text else []

    parts: list[dict[str, Any]] = [{"type": "text", "text": text}] if text else []
    if notice:
        parts.append({"type": "notice", "tone": "error", "title": "Jawaban terhenti", **notice})
    status = "error" if notice else "complete" if final else "stopped"

    session.add(
        Message(
            id=assistant_id,
            conversation_id=turn.conversation_id,
            seq=await messages.next_seq(session, turn.conversation_id),
            role="assistant",
            kind="assistant",
            api_content=content,
            display={"parts": parts, "status": status},
            search_text=text,
            model=final.model if final else turn.model,
            effort=turn.effort,
            stop_reason=final.stop_reason if final else None,
            usage=final.usage.to_dict() if final else None,
        )
    )
    await session.execute(
        update(Conversation)
        .where(Conversation.id == turn.conversation_id)
        .values(last_message_at=func.now(), turn_started_at=None)
    )
    await session.commit()
