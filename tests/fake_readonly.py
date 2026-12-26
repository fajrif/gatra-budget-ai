"""A stand-in for the read-only database in chat tests: fixed views, queued results, and every
query that reached it. The real database is tested in test_readonly_db.py."""

from typing import Any, cast

from sqlalchemy.ext.asyncio import AsyncEngine

from app.db.readonly import ReadOnlyDB, View

VIEWS = {
    "invoices": View(
        "invoices",
        {"no_invoice": "character varying(100)", "status": "character varying(20)"},
        None,
    ),
}


class FakeReadOnlyDB(ReadOnlyDB):
    def __init__(self) -> None:
        super().__init__(cast(AsyncEngine, None))  # never connects
        self._views = VIEWS
        self.queries: list[str] = []
        self.results: list[tuple[list[str], list[tuple[Any, ...]]]] = []

    def reply(self, columns: list[str], rows: list[tuple[Any, ...]]) -> None:
        """Queue the result of the next query."""
        self.results.append((columns, rows))

    async def select(self, sql: str, max_rows: int) -> tuple[list[str], list[tuple[Any, ...]]]:
        self.queries.append(sql)
        columns, rows = self.results.pop(0)
        return columns, rows[:max_rows]
