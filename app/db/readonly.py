"""The transaction database, read only, for the admin SQL tool (run_sql).

The connection logs in as gatra_agent_ro. That role is the real limit: it may read the ai_ro
views and nothing else, its transactions are read-only by default and its search_path is ai_ro
(scripts/setup_ai_db.sql). Each query here adds a READ ONLY transaction, a statement timeout
and search_path ai_ro, and is always rolled back. The SQL guard (agent/tools/sql_guard.py)
checks a query before it gets here.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated, Any, LiteralString, cast

import psycopg
from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings, get_settings
from app.db.engine import create_engine

TIMEOUT_MS = 5_000

# Every view of ai_ro the role may read, its columns in order, and the view's comment.
VIEWS_SQL = """\
SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod),
       obj_description(c.oid, 'pg_class')
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
WHERE n.nspname = 'ai_ro' AND c.relkind = 'v' AND has_table_privilege(c.oid, 'SELECT')
ORDER BY c.relname, a.attnum"""


@dataclass(frozen=True)
class View:
    name: str
    columns: dict[str, str]  # column -> type, e.g. "periode_tagihan": "character varying(7)[]"
    note: str | None


class ReadOnlyDB:
    def __init__(self, engine: AsyncEngine, timeout_ms: int = TIMEOUT_MS) -> None:
        self.engine = engine
        self.timeout_ms = timeout_ms
        self._views: dict[str, View] | None = None

    async def views(self) -> dict[str, View]:
        """The views the role can read, by name. Read once per process: a new view comes with
        a backend migration, and so with a redeploy."""
        if self._views is None:
            views: dict[str, View] = {}
            _, rows = await self.select(VIEWS_SQL, max_rows=10_000)
            for view, column, type_, note in rows:
                views.setdefault(view, View(view, {}, note)).columns[column] = type_
            self._views = views
        return self._views

    async def select(self, sql: str, max_rows: int) -> tuple[list[str], list[tuple[Any, ...]]]:
        """Run one query: its column names and at most max_rows rows. Raises psycopg.Error.

        The query goes to psycopg without parameters, so a % in it (LIKE '%a%') is not read
        as a placeholder.
        """
        async with self.engine.connect() as conn:
            raw = await conn.get_raw_connection()
            pg = cast(psycopg.AsyncConnection[Any], raw.driver_connection)
            try:
                async with pg.cursor() as cursor:
                    await cursor.execute("SET TRANSACTION READ ONLY")
                    # set_config(..., true) is SET LOCAL, with the value as a parameter.
                    await cursor.execute(
                        "SELECT set_config('statement_timeout', %s, true)", [str(self.timeout_ms)]
                    )
                    await cursor.execute("SET LOCAL search_path = ai_ro")
                    # psycopg's types ask for a literal query, against injection; running a
                    # query written elsewhere (and checked by the guard) is this method's job.
                    await cursor.execute(cast(LiteralString, sql))
                    columns = [column.name for column in cursor.description or []]
                    rows = await cursor.fetchmany(max_rows)
            finally:
                await pg.rollback()
        return columns, rows


async def get_readonly_db(
    settings: Annotated[Settings, Depends(get_settings, scope="lifespan")],
) -> AsyncIterator[ReadOnlyDB | None]:
    """Lifespan scope: one small pool. None without AI_READONLY_DATABASE_URL: no SQL tool then."""
    url = settings.ai_readonly_database_url
    if url is None:
        yield None
        return
    engine = create_engine(url.get_secret_value(), pool_size=2)
    try:
        yield ReadOnlyDB(engine)
    finally:
        await engine.dispose()


ReadOnlyDBDep = Annotated[ReadOnlyDB | None, Depends(get_readonly_db, scope="lifespan")]
