"""Segmen 24: tokens per user per day, the daily quota, the log line of a turn, request ids."""

import json
import logging
import uuid
from datetime import timedelta

import httpx2
import pytest
from fastapi import HTTPException
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import request_id
from app.core.clock import today_wib
from app.core.config import Settings
from app.core.logging import JsonFormatter
from app.llm import quota
from app.llm.usage import Usage
from app.models import Conversation, TokenUsage
from app.repositories import token_usage
from tests.auth import SECRET, USER_ID
from tests.fake_backend import FakeBackend
from tests.fake_claude import FakeClaude
from tests.test_chat import PROJECT, URL, events, new_conversation

PER_ANSWER = 12 + 100 + 7  # fake_claude: input + cache writes + output; cache reads not counted


async def day_of(session: AsyncSession, user_id: uuid.UUID = USER_ID) -> TokenUsage:
    stmt = select(TokenUsage).where(TokenUsage.user_id == user_id)
    (row,) = (await session.scalars(stmt.execution_options(populate_existing=True))).all()
    return row


async def use(session: AsyncSession, tokens: int, days_ago: int = 0) -> None:
    """Tokens the user already used, `days_ago` days before today (WIB)."""
    used = Usage(requests=1, input_tokens=tokens)
    await token_usage.add(session, USER_ID, used, today_wib() - timedelta(days=days_ago))
    await session.commit()


async def test_a_turn_adds_every_response_to_the_users_day(
    api: httpx2.AsyncClient,
    db_session: AsyncSession,
    fake_claude: FakeClaude,
    fake_backend: FakeBackend,
) -> None:
    fake_backend.reply("/api/projects", {"projects": [PROJECT], "pagination": {}})
    fake_claude.call_tool("list_projects", {})
    fake_claude.answer("Ada 1 proyek.")
    fake_claude.answer("Sama-sama.")
    conversation_id = await new_conversation(api)

    await api.post(f"{URL}/{conversation_id}/chat", json={"message": "Proyek apa saja?"})
    day = await day_of(db_session)
    assert day.day == today_wib()
    assert (day.requests, day.input_tokens, day.output_tokens) == (2, 24, 14)
    assert (day.cache_creation_input_tokens, day.cache_read_input_tokens) == (200, 2000)

    # The next turn adds to the same row.
    await api.post(f"{URL}/{conversation_id}/chat", json={"message": "Terima kasih"})
    assert (await day_of(db_session)).requests == 3
    assert await token_usage.counted_on(db_session, USER_ID, today_wib()) == 3 * PER_ANSWER


async def test_a_used_up_quota_refuses_the_turn_before_claude_is_asked(
    api: httpx2.AsyncClient, db_session: AsyncSession, fake_claude: FakeClaude
) -> None:
    conversation_id = await new_conversation(api)
    await use(db_session, Settings(jwt_secret=SecretStr(SECRET)).ai_daily_token_limit)

    response = await api.post(f"{URL}/{conversation_id}/chat", json={"message": "Halo"})

    assert response.status_code == 429
    assert response.json() == {
        "error": "Kuota AI harian Anda (1.000.000 token) sudah habis. "
        "Kuota terisi lagi besok pukul 00.00 WIB."
    }
    assert fake_claude.requests == []
    # Nothing stored and the conversation is not left locked.
    assert (await api.get(f"{URL}/{conversation_id}/messages")).json()["messages"] == []
    conversation = await db_session.get(Conversation, uuid.UUID(conversation_id))
    assert conversation is not None and conversation.turn_started_at is None


async def test_yesterdays_tokens_do_not_count(
    api: httpx2.AsyncClient, db_session: AsyncSession, fake_claude: FakeClaude
) -> None:
    await use(db_session, 5_000_000, days_ago=1)
    await use(db_session, 999_999)  # one token left today
    fake_claude.answer("Halo")
    conversation_id = await new_conversation(api)

    response = await api.post(f"{URL}/{conversation_id}/chat", json={"message": "Halo"})

    assert [name for name, _ in events(response)][-1] == "done"
    # A turn that starts under the limit finishes, even past it; the next one is refused.
    again = await api.post(f"{URL}/{conversation_id}/chat", json={"message": "Lagi"})
    assert again.status_code == 429


@pytest.mark.parametrize(("limit", "refused"), [(0, False), (500, True), (501, False)])
async def test_the_limit_comes_from_the_settings(
    db_session: AsyncSession, limit: int, refused: bool
) -> None:
    """0 means no limit; the quota is used up once the counted tokens reach the limit."""
    await use(db_session, 500)
    settings = Settings(jwt_secret=SecretStr(SECRET), ai_daily_token_limit=limit)

    if refused:
        with pytest.raises(HTTPException) as caught:
            await quota.check(db_session, settings, USER_ID)
        assert caught.value.status_code == 429
    else:
        await quota.check(db_session, settings, USER_ID)


async def test_cache_reads_are_recorded_but_not_counted(db_session: AsyncSession) -> None:
    used = Usage(
        requests=3,
        input_tokens=10,
        cache_creation_input_tokens=20,
        cache_read_input_tokens=900,
        output_tokens=5,
    )
    await token_usage.add(db_session, USER_ID, used)
    await token_usage.add(db_session, USER_ID, Usage())  # no responses: nothing to add
    await db_session.commit()

    assert used.counted == 35
    assert await token_usage.counted_on(db_session, USER_ID, today_wib()) == 35
    assert (await day_of(db_session)).cache_read_input_tokens == 900
    assert await token_usage.counted_on(db_session, uuid.uuid4(), today_wib()) == 0


async def test_each_turn_writes_one_log_line(
    api: httpx2.AsyncClient,
    fake_claude: FakeClaude,
    fake_backend: FakeBackend,
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake_backend.reply("/api/projects", {"projects": [PROJECT], "pagination": {}})
    fake_claude.call_tool("list_projects", {})
    fake_claude.answer("Ada 1 proyek.")
    conversation_id = await new_conversation(api)

    with caplog.at_level(logging.INFO, logger="app.agent.chat"):
        await api.post(f"{URL}/{conversation_id}/chat", json={"message": "Proyek apa saja?"})

    (record,) = [r for r in caplog.records if r.getMessage() == "chat turn"]
    line = json.loads(JsonFormatter().format(record))
    assert {k: line[k] for k in ("conversation_id", "user_id", "model", "effort")} == {
        "conversation_id": conversation_id,
        "user_id": str(USER_ID),
        "model": "claude-haiku-5-5",
        "effort": "low",
    }
    assert (line["status"], line["stop_reason"], line["tool_calls"]) == ("complete", "end_turn", 1)
    assert (line["requests"], line["input_tokens"], line["output_tokens"]) == (2, 24, 14)
    assert (line["cache_creation_input_tokens"], line["cache_read_input_tokens"]) == (200, 2000)
    assert line["anthropic_request_ids"] == ["req_test_1", "req_test_2"]
    assert 0 <= line["ttft_ms"] <= line["latency_ms"]
    assert "Proyek apa saja?" not in json.dumps(line)  # never the text


async def test_a_failed_turn_is_logged_as_an_error(
    api: httpx2.AsyncClient, fake_claude: FakeClaude, caplog: pytest.LogCaptureFixture
) -> None:
    fake_claude.fail(529, "overloaded_error")
    conversation_id = await new_conversation(api)

    with caplog.at_level(logging.INFO, logger="app.agent.chat"):
        await api.post(f"{URL}/{conversation_id}/chat", json={"message": "Halo"})

    (record,) = [r for r in caplog.records if r.getMessage() == "chat turn"]
    line = json.loads(JsonFormatter().format(record))
    assert (line["status"], line["requests"], line["ttft_ms"]) == ("error", 0, None)


async def test_every_response_carries_a_request_id(api: httpx2.AsyncClient) -> None:
    made = await api.get("/ai/v1/conversations")
    assert len(made.headers["x-request-id"]) == 32

    given = await api.get("/ai/v1/conversations", headers={"X-Request-ID": "caddy-abc.123"})
    assert given.headers["x-request-id"] == "caddy-abc.123"

    odd = await api.get("/ai/v1/conversations", headers={"X-Request-ID": "a b\tc"})
    assert odd.headers["x-request-id"] != "a b\tc"


def test_log_lines_written_during_a_request_carry_its_id() -> None:
    record = logging.LogRecord("t", logging.INFO, __file__, 1, "hello", None, None)
    assert "request_id" not in json.loads(JsonFormatter().format(record))

    token = request_id.current.set("req-1")
    try:
        assert json.loads(JsonFormatter().format(record))["request_id"] == "req-1"
    finally:
        request_id.current.reset(token)


async def test_the_profile_shows_the_users_own_last_30_days(
    api: httpx2.AsyncClient, db_session: AsyncSession
) -> None:
    await use(db_session, 1200)
    await use(db_session, 300, days_ago=29)
    await use(db_session, 999, days_ago=30)  # too old
    await token_usage.add(db_session, uuid.uuid4(), Usage(requests=1, input_tokens=5))  # not theirs
    await db_session.commit()

    response = await api.get("/ai/v1/me/usage")

    assert response.status_code == 200
    usage = response.json()
    today = today_wib()
    assert usage["today"] == today.isoformat()
    assert (usage["daily_limit"], usage["used_today"]) == (1_000_000, 1200)
    assert usage["resets_at"] == f"{(today + timedelta(days=1)).isoformat()}T00:00:00+07:00"
    assert [(d["day"], d["counted_tokens"]) for d in usage["days"]] == [
        (today.isoformat(), 1200),
        ((today - timedelta(days=29)).isoformat(), 300),
    ]
    assert usage["days"][0] == {
        "day": today.isoformat(),
        "requests": 1,
        "counted_tokens": 1200,
        "input_tokens": 1200,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
        "output_tokens": 0,
    }
    assert (usage["chat_retention_days"], usage["file_ttl_days"]) == (180, 7)


async def test_a_user_who_never_used_the_ai_sees_nothing_used(api: httpx2.AsyncClient) -> None:
    usage = (await api.get("/ai/v1/me/usage")).json()
    assert (usage["used_today"], usage["days"]) == (0, [])
