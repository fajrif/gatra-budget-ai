import uuid
from datetime import UTC, datetime

import httpx2
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Conversation, Message, StoredFile
from tests.auth import USER_ID

URL = "/ai/v1/conversations"


async def add_conversation(
    session: AsyncSession, title: str = "Percakapan", user_id: uuid.UUID = USER_ID
) -> Conversation:
    conversation = Conversation(user_id=user_id, title=title)
    session.add(conversation)
    await session.flush()  # assigns conversation.id
    return conversation


def message(conversation: Conversation, seq: int, role: str, text: str | None) -> Message:
    """A stored message; text None makes a hidden one (a tool call)."""
    if text is None:
        display = None
    elif role == "user":
        display = {"text": text, "files": []}
    else:
        display = {"parts": [{"type": "text", "text": text}], "status": "complete"}
    return Message(
        conversation_id=conversation.id,
        seq=seq,
        role=role,
        kind=role,
        api_content=[{"type": "text", "text": text or "(tool call)"}],
        display=display,
        search_text=text or "",
    )


def source_file(conversation: Conversation, filename: str) -> StoredFile:
    return StoredFile(
        user_id=conversation.user_id,
        conversation_id=conversation.id,
        kind="source",
        filename=filename,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        size_bytes=1024,
        sha256="0" * 64,
        storage_path=f"uploads/{filename}",
        expires_at=datetime(2030, 1, 1, tzinfo=UTC),
    )


async def test_create_then_list(api: httpx2.AsyncClient) -> None:
    created = await api.post(URL)
    assert created.status_code == 201
    body = created.json()
    assert (body["title"], body["message_count"], body["last_message_at"]) == (
        "Percakapan baru",
        0,
        None,
    )

    listed = (await api.get(URL)).json()["conversations"]
    assert [c["id"] for c in listed] == [body["id"]]


async def test_list_counts_shown_messages_and_names_the_source_file(
    api: httpx2.AsyncClient, db_session: AsyncSession
) -> None:
    conversation = await add_conversation(db_session)
    db_session.add_all(
        [
            message(conversation, 1, "user", "Tolong konversi file ini"),
            message(conversation, 2, "assistant", None),  # hidden tool call
            message(conversation, 3, "assistant", "Sudah saya petakan"),
            source_file(conversation, "proyek-maret.xlsx"),
        ]
    )
    await db_session.commit()

    [item] = (await api.get(URL)).json()["conversations"]
    assert item["message_count"] == 2
    assert item["source_filename"] == "proyek-maret.xlsx"


async def test_search_finds_title_or_message_text(
    api: httpx2.AsyncClient, db_session: AsyncSession
) -> None:
    by_title = await add_conversation(db_session, "Invoice ICON Maret")
    by_text = await add_conversation(db_session, "Rekap biaya")
    db_session.add(message(by_text, 1, "user", "Berapa total tagihan ke icon tahun ini?"))
    await add_conversation(db_session, "Tidak cocok")
    await db_session.commit()

    hits = (await api.get(URL, params={"q": "ICON"})).json()["conversations"]
    assert {h["title"] for h in hits} == {by_title.title, by_text.title}
    snippets = {h["title"]: h["snippet"] for h in hits}
    assert snippets[by_title.title] is None
    assert snippets[by_text.title] == "Berapa total tagihan ke icon tahun ini?"

    # % is plain text, not a LIKE wildcard that would match everything.
    assert (await api.get(URL, params={"q": "%"})).json()["conversations"] == []


async def test_rename_and_delete(api: httpx2.AsyncClient) -> None:
    conversation_id = (await api.post(URL)).json()["id"]

    renamed = await api.patch(f"{URL}/{conversation_id}", json={"title": "  Laporan Maret  "})
    assert renamed.json()["title"] == "Laporan Maret"
    assert (await api.patch(f"{URL}/{conversation_id}", json={"title": "  "})).status_code == 422

    assert (await api.delete(f"{URL}/{conversation_id}")).status_code == 204
    assert (await api.get(f"{URL}/{conversation_id}/messages")).status_code == 404


async def test_messages_are_the_shown_ones_in_order(
    api: httpx2.AsyncClient, db_session: AsyncSession
) -> None:
    conversation = await add_conversation(db_session)
    db_session.add_all(
        [
            message(conversation, 2, "assistant", None),
            message(conversation, 1, "user", "Halo"),
            message(conversation, 3, "assistant", "Halo juga"),
        ]
    )
    await db_session.commit()

    body = (await api.get(f"{URL}/{conversation.id}/messages")).json()
    assert body["conversation"]["id"] == str(conversation.id)
    assert [m["role"] for m in body["messages"]] == ["user", "assistant"]
    assert body["messages"][0]["text"] == "Halo"
    assert body["messages"][1]["parts"] == [{"type": "text", "text": "Halo juga"}]


async def test_another_users_conversation_is_invisible(
    api: httpx2.AsyncClient, db_session: AsyncSession
) -> None:
    other = await add_conversation(db_session, "Milik orang lain", user_id=uuid.uuid4())
    await db_session.commit()

    assert (await api.get(URL)).json()["conversations"] == []
    assert (await api.get(f"{URL}/{other.id}/messages")).status_code == 404
    assert (await api.patch(f"{URL}/{other.id}", json={"title": "x"})).status_code == 404
    assert (await api.delete(f"{URL}/{other.id}")).status_code == 404
