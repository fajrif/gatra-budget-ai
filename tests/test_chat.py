import json
from datetime import UTC, datetime
from typing import Any

import httpx2
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Conversation
from tests.auth import USER_ID
from tests.fake_claude import FakeClaude

URL = "/ai/v1/conversations"


def events(response: httpx2.Response) -> list[tuple[str, Any]]:
    """The (event, data) pairs of an SSE response; keepalive comments are skipped."""
    parsed = []
    for block in response.text.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "event" in fields:
            parsed.append((fields["event"], json.loads(fields["data"])))
    return parsed


async def new_conversation(api: httpx2.AsyncClient) -> str:
    return (await api.post(URL)).json()["id"]


async def test_answer_is_streamed_and_both_messages_are_stored(
    api: httpx2.AsyncClient, fake_claude: FakeClaude
) -> None:
    fake_claude.answer("Halo, ", "ada yang bisa saya bantu?")
    conversation_id = await new_conversation(api)

    response = await api.post(f"{URL}/{conversation_id}/chat", json={"message": "Halo"})

    stream = events(response)
    assert [name for name, _ in stream] == ["meta", "text_delta", "text_delta", "usage", "done"]
    meta = stream[0][1]
    assert meta["user_message"]["text"] == "Halo"
    assert meta["conversation"]["title"] == "Halo"  # named after the first message

    user, assistant = (await api.get(f"{URL}/{conversation_id}/messages")).json()["messages"]
    assert user["id"] == meta["user_message"]["id"]
    assert assistant["id"] == meta["assistant_message_id"]
    assert assistant["parts"] == [{"type": "text", "text": "Halo, ada yang bisa saya bantu?"}]
    assert assistant["status"] == "complete"


async def test_history_is_sent_back_unchanged(
    api: httpx2.AsyncClient, fake_claude: FakeClaude
) -> None:
    fake_claude.answer("Jawaban pertama")
    fake_claude.answer("Jawaban kedua")
    conversation_id = await new_conversation(api)
    await api.post(f"{URL}/{conversation_id}/chat", json={"message": "Pertanyaan 1"})
    await api.post(f"{URL}/{conversation_id}/chat", json={"message": "Pertanyaan 2"})

    first, second = fake_claude.body(0), fake_claude.body(1)
    assert second["thinking"]["block_binding"] == {"prefix_mismatch_behavior": "drop_block"}
    assert second["fallbacks"] == "default"
    # Append-only: the first request's messages, the stored answer with its thinking block
    # (signature included) exactly as received, then the new question.
    assert second["messages"] == [
        *first["messages"],
        {
            "role": "assistant",
            "content": [
                {"type": "thinking", "thinking": "", "signature": "sig-1"},
                {"type": "text", "text": "Jawaban pertama"},
            ],
        },
        {"role": "user", "content": [{"type": "text", "text": "Pertanyaan 2"}]},
    ]


async def test_overloaded_api_ends_the_turn_with_a_retryable_error(
    api: httpx2.AsyncClient, fake_claude: FakeClaude
) -> None:
    fake_claude.fail(529, "overloaded_error")
    conversation_id = await new_conversation(api)

    stream = events(await api.post(f"{URL}/{conversation_id}/chat", json={"message": "Halo"}))
    name, data = stream[-1]
    assert (name, data["retryable"]) == ("error", True)
    assistant = (await api.get(f"{URL}/{conversation_id}/messages")).json()["messages"][-1]
    assert assistant["status"] == "error"
    assert assistant["parts"][-1]["type"] == "notice"

    # The turn lock was released, and the failed (empty) answer is not sent to Claude.
    fake_claude.answer("Sudah normal")
    stream = events(await api.post(f"{URL}/{conversation_id}/chat", json={"message": "Lagi"}))
    assert stream[-1][0] == "done"
    assert [m["role"] for m in fake_claude.body()["messages"]] == ["user", "user"]


async def test_a_running_turn_blocks_a_second_one(
    api: httpx2.AsyncClient, db_session: AsyncSession
) -> None:
    busy = Conversation(user_id=USER_ID, title="Sibuk", turn_started_at=datetime.now(UTC))
    db_session.add(busy)
    await db_session.commit()

    response = await api.post(f"{URL}/{busy.id}/chat", json={"message": "Halo"})

    assert response.status_code == 409
    assert response.json() == {"error": "Percakapan ini masih menjawab pesan sebelumnya"}


async def test_an_empty_message_is_rejected(api: httpx2.AsyncClient) -> None:
    conversation_id = await new_conversation(api)

    response = await api.post(f"{URL}/{conversation_id}/chat", json={"message": "   "})

    assert response.status_code == 422
    body = response.json()
    assert body["error"] == "Data permintaan tidak valid"
    assert body["errors"][0]["loc"] == ["body", "message"]
