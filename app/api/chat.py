"""POST /ai/v1/conversations/{id}/chat: send a message, receive the answer as SSE events."""

from collections.abc import AsyncIterable
from contextlib import aclosing
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.sse import EventSourceResponse, ServerSentEvent

from app.agent.chat import Turn, run_turn, title_from
from app.agent.prompts import attachment_note, card_note, mapping_note, today_note
from app.api.conversations import OwnedConversationDep
from app.clients.backend import BackendDep
from app.core.config import SettingsDep
from app.core.security import UserDep
from app.db.engine import SessionDep
from app.db.readonly import ReadOnlyDBDep
from app.files.storage import FileStoreDep
from app.imports import jobs
from app.llm import quota
from app.llm.client import AnthropicDep
from app.models import Message
from app.repositories import conversations, files, import_mappings, messages
from app.schemas.chat import ChatRequest
from app.schemas.conversation import NEW_TITLE
from app.schemas.files import FileRef

router = APIRouter(prefix="/conversations", tags=["chat"])

ATTACHMENT_GONE = "File lampiran tidak ditemukan atau sudah kedaluwarsa. Unggah ulang file-nya."
MAPPING_GONE = (
    "Template mapping yang disebut tidak ditemukan, mungkin sudah dihapus atau diubah namanya. "
    "Pilih lagi lewat @."
)


async def start_turn(
    conversation: OwnedConversationDep,
    user: UserDep,
    body: ChatRequest,
    session: SessionDep,
    settings: SettingsDep,
) -> Turn:
    """Check the quota, lock the conversation, attach the files and store the user's message,
    before the stream starts: an error raised here is still an ordinary JSON response
    (400/404/409/429)."""
    await quota.check(session, settings, user.user_id)
    if not await conversations.lock_turn(session, conversation.id):
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail="Percakapan ini masih menjawab pesan sebelumnya"
        )
    attached = await files.attach(session, user.user_id, conversation.id, body.file_ids)
    if attached is None:
        await session.rollback()  # the lock too
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=ATTACHMENT_GONE)
    refs = [FileRef.of(stored) for stored in attached]
    named = await import_mappings.by_ids(session, body.mapping_ids)
    if len(named) != len(set(body.mapping_ids)):
        await session.rollback()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=MAPPING_GONE)
    # What the user did on the cards since the last answer; taken off the jobs in this same
    # transaction, so it reaches the model once.
    notes = await jobs.take_notes(session, conversation.id)

    seq = await messages.next_seq(session, conversation.id)
    user_message = Message(
        conversation_id=conversation.id,
        seq=seq,
        role="user",
        kind="user",
        api_content=[
            today_note(),
            *([card_note(notes)] if notes else []),
            *(attachment_note(ref) for ref in refs),
            *(mapping_note(mapping) for mapping in named),
            {"type": "text", "text": body.message},
        ],
        display={
            "text": body.message,
            "files": [ref.model_dump(mode="json") for ref in refs],
            **({"mappings": [{"id": str(m.id), "name": m.name} for m in named]} if named else {}),
        },
        search_text=body.message,
    )
    session.add(user_message)
    if seq == 1 and conversation.title == NEW_TITLE:
        conversation.title = title_from(body.message, [ref.filename for ref in refs])
    conversation.last_message_at = datetime.now(UTC)
    await session.commit()  # the lock and the message in one transaction
    effort = body.effort or settings.llm_effort
    return Turn(conversation.id, user_message, settings.llm_model, effort, user)


@router.post("/{conversation_id}/chat", response_class=EventSourceResponse)
async def chat(
    turn: Annotated[Turn, Depends(start_turn)],
    session: SessionDep,
    client: AnthropicDep,
    backend: BackendDep,
    readonly: ReadOnlyDBDep,
    store: FileStoreDep,
) -> AsyncIterable[ServerSentEvent]:
    # aclosing: when this stream is closed early (the user pressed stop), run_turn is closed
    # right away too, so its cleanup runs now and not whenever it is garbage collected.
    async with aclosing(run_turn(session, client, backend, readonly, store, turn)) as events:
        async for event in events:
            yield event
