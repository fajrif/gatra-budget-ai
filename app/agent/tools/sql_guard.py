"""The check a run_sql query must pass before it reaches the read-only database.

The role gatra_agent_ro is the real limit (it can read the ai_ro views and nothing else). This
check sits on top and gives the model a clear reason when a query is refused. A query passes
when it is one SELECT (WITH, JOIN, UNION and subqueries included) that reads only the ai_ro
views, calls no system function and locks nothing. LIMIT is lowered to MAX_SQL_ROWS + 1, so
the caller can tell that there were more rows.

What runs is the query as sqlglot writes it back from the checked tree, never the original
text: the database then runs exactly what was checked, even if sqlglot and PostgreSQL would
read a quote or a comment in the original differently.
"""

from collections.abc import Collection

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.expressions.dml import DML  # not re-exported by sqlglot.exp

MAX_SQL_ROWS = 500

# System functions: server files and settings, sleeping, sequences, other databases, and
# the *_to_xml functions that run a query given as text (past the table check below).
FORBIDDEN_PREFIXES = ("pg_", "lo_", "dblink", "txid_")
FORBIDDEN_FUNCTIONS = {"set_config", "current_setting", "nextval", "setval", "currval"}
# SELECT INTO creates a table; FOR UPDATE/SHARE locks rows. Statements that write (also in a
# WITH) are DML; CREATE/DROP are DDL; Command is anything sqlglot cannot parse.
WRITES = (DML, exp.DDL, exp.Command, exp.Into, exp.Lock)


class UnsafeQuery(Exception):
    """The query is refused; the message tells the model why. log: the reason without any
    part of the query, when the message quotes it."""

    def __init__(self, message: str, log: str | None = None) -> None:
        super().__init__(message)
        self.log = log or message


def guard_select(sql: str, views: Collection[str]) -> str:
    """Check a query against the allowed views; return the SQL to run. Raises UnsafeQuery."""
    try:
        parsed = sqlglot.parse(sql, read="postgres")
    except SqlglotError as exc:
        raise UnsafeQuery(f"SQL tidak bisa dibaca: {exc}", log="SQL tidak bisa dibaca") from exc
    statements = [s for s in parsed if s is not None and not isinstance(s, exp.Semicolon)]
    if len(statements) != 1:
        raise UnsafeQuery("kirim tepat satu query SELECT")
    query = statements[0]
    if not isinstance(query, exp.Select | exp.SetOperation):
        raise UnsafeQuery("hanya SELECT yang diizinkan")
    if any(isinstance(node, WRITES) for node in query.walk()):
        raise UnsafeQuery("hanya membaca: tanpa INSERT/UPDATE/DELETE, SELECT INTO, FOR UPDATE")

    _check_tables(query, views)
    _check_functions(query)
    return _cap_limit(query).sql(dialect="postgres", comments=False)


def _check_tables(query: exp.Expr, views: Collection[str]) -> None:
    ctes = {cte.alias_or_name for cte in query.find_all(exp.CTE)}
    for table in query.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            continue  # a function in FROM, e.g. generate_series(): checked as a function
        name = table.name
        # Every relation in pg_catalog starts with pg_, and pg_catalog is searched even when
        # search_path is ai_ro: refuse the prefix outright, also as a WITH name, so a WITH
        # name can never be used to reach the catalog outside the WITH's scope.
        allowed = name in views or (name in ctes and not table.db)
        if table.catalog or table.db not in ("", "ai_ro") or name.startswith("pg_") or not allowed:
            raise UnsafeQuery(
                f"{table.sql(dialect='postgres')} tidak bisa dibaca. View yang ada: "
                f"{', '.join(sorted(views))} (kolomnya: describe_views)"
            )


def _check_functions(query: exp.Expr) -> None:
    for func in query.find_all(exp.Func):
        name = (func.name if isinstance(func, exp.Anonymous) else func.sql_name()).lower()
        if name.startswith(FORBIDDEN_PREFIXES) or name in FORBIDDEN_FUNCTIONS or "_to_xml" in name:
            raise UnsafeQuery(f"fungsi {name} tidak diizinkan")
    for dot in query.find_all(exp.Dot):
        if isinstance(dot.expression, exp.Func):  # schema.function(): outside the views
            raise UnsafeQuery(
                f"fungsi {dot.sql(dialect='postgres')} tidak diizinkan",
                log="fungsi di luar view tidak diizinkan",
            )


def _cap_limit(query: exp.Select | exp.SetOperation) -> exp.Query:
    """LIMIT n stays when n <= MAX_SQL_ROWS; otherwise (none, larger, ALL, an expression)
    it becomes MAX_SQL_ROWS + 1."""
    limit = query.args.get("limit")
    if isinstance(limit, exp.Limit):
        count = limit.expression
    elif isinstance(limit, exp.Fetch):  # FETCH FIRST n ROWS ONLY
        count = limit.args.get("count")
    else:
        count = None
    if isinstance(count, exp.Literal) and count.is_int and int(count.this) <= MAX_SQL_ROWS:
        return query
    return query.limit(MAX_SQL_ROWS + 1)
