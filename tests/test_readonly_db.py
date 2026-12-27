"""run_sql against the real read-only database: the ai_ro views as role gatra_agent_ro.

Skipped without AI_READONLY_DATABASE_URL. The role cannot write, so these tests only read.
"""

from collections.abc import AsyncIterator

import psycopg
import pytest

from app.agent.tools.registry import ToolContext, ToolError
from app.agent.tools.sql import VIEW_NAMES, RunSqlInput, run_sql
from app.clients.backend import BackendClient
from app.core.config import Settings
from app.core.security import CurrentUser
from app.db.engine import create_engine
from app.db.readonly import ReadOnlyDB
from tests.auth import USER_ID, make_token
from tests.fake_backend import FakeBackend


@pytest.fixture
async def readonly() -> AsyncIterator[ReadOnlyDB]:
    url = Settings().ai_readonly_database_url  # pyright: ignore[reportCallIssue]
    if url is None:
        pytest.skip("AI_READONLY_DATABASE_URL is not set")
    engine = create_engine(url.get_secret_value(), pool_size=1)
    yield ReadOnlyDB(engine, timeout_ms=300)
    await engine.dispose()


@pytest.fixture
async def ctx(readonly: ReadOnlyDB, fake_backend: FakeBackend) -> AsyncIterator[ToolContext]:
    async with fake_backend.client() as http:
        admin = CurrentUser(USER_ID, "admin@example.com", "admin", make_token(role="admin"))
        yield ToolContext(BackendClient(http), admin, readonly, call_id="toolu_1")


async def test_the_views_are_the_ones_of_ai_ro(readonly: ReadOnlyDB) -> None:
    views = await readonly.views()

    assert sorted(views) == sorted(VIEW_NAMES)  # the names run_sql's description gives
    assert views["invoices"].columns["periode_tagihan"] == "character varying(7)[]"
    assert "users" not in views


async def test_a_query_runs_as_the_read_only_role(ctx: ToolContext) -> None:
    query = "SELECT current_user AS peran, COUNT(*) AS jumlah FROM invoices"

    output = await run_sql(ctx, RunSqlInput(query=query))

    assert output["columns"] == ["peran", "jumlah"]
    assert output["rows"][0]["peran"] == "gatra_agent_ro"
    assert ctx.datasets["toolu_1"] == output["rows"]


async def test_values_come_back_as_json(ctx: ToolContext) -> None:
    query = (
        "SELECT 1500000.00::numeric AS nilai, 0.5::numeric AS persen, "
        "DATE '2026-01-31' AS tanggal, ARRAY['2026-01', '2026-02'] AS periode"
    )

    output = await run_sql(ctx, RunSqlInput(query=query))

    assert output["rows"][0] == {
        "nilai": 1500000,
        "persen": 0.5,
        "tanggal": "2026-01-31",
        "periode": ["2026-01", "2026-02"],
    }


async def test_postgres_says_what_is_wrong_with_a_query(ctx: ToolContext) -> None:
    with pytest.raises(ToolError, match='column "tidak_ada" does not exist') as refused:
        await run_sql(ctx, RunSqlInput(query="SELECT tidak_ada FROM invoices"))
    assert refused.value.log == "Database menolak query: UndefinedColumn"


async def test_a_slow_query_is_stopped(ctx: ToolContext) -> None:
    query = "SELECT COUNT(*) AS n FROM generate_series(1, 1000000000) AS g"

    with pytest.raises(ToolError, match="lebih dari 0.3 detik"):
        await run_sql(ctx, RunSqlInput(query=query))


async def test_without_the_guard_the_role_still_cannot_read_tables_or_write(
    readonly: ReadOnlyDB,
) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        await readonly.select("SELECT * FROM public.users", max_rows=1)
    refused = (psycopg.errors.InsufficientPrivilege, psycopg.errors.ReadOnlySqlTransaction)
    with pytest.raises(refused):
        await readonly.select("UPDATE ai_ro.clients SET name = name", max_rows=1)
