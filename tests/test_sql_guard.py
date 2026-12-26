"""The SQL guard on its own: which queries run_sql lets through, and what it runs."""

import pytest

from app.agent.tools.sql_guard import UnsafeQuery, guard_select

VIEWS = {"invoices", "projects", "transactions", "cost_operations"}


def test_a_select_gets_a_limit_just_above_500() -> None:
    sql = guard_select("SELECT no_invoice FROM invoices WHERE no_invoice LIKE '%A%';", VIEWS)

    assert sql == "SELECT no_invoice FROM invoices WHERE no_invoice LIKE '%A%' LIMIT 501"


@pytest.mark.parametrize(
    ("limit", "kept"),
    [("LIMIT 20", "LIMIT 20"), ("LIMIT 5000", "LIMIT 501"), ("LIMIT ALL", "LIMIT 501")],
)
def test_a_limit_above_500_is_lowered(limit: str, kept: str) -> None:
    sql = guard_select(f"SELECT no_invoice FROM invoices ORDER BY nilai DESC {limit}", VIEWS)

    assert sql.endswith(f"ORDER BY nilai DESC {kept}")


def test_with_join_and_union_pass_and_comments_are_dropped() -> None:
    query = """
        WITH spent AS (  -- per project
            SELECT project_id, SUM(jumlah_realisasi) AS total FROM ai_ro.transactions
            GROUP BY project_id
        )
        SELECT p.no_sp2k, s.total FROM projects p JOIN spent s ON s.project_id = p.id
        UNION ALL
        SELECT 'Operasional', SUM(jumlah) FROM cost_operations /* kantor */
    """

    sql = guard_select(query, VIEWS)

    assert "--" not in sql and "/*" not in sql
    assert sql.startswith("WITH spent AS (") and sql.endswith("LIMIT 501")


@pytest.mark.parametrize(
    "query",
    [
        "DELETE FROM invoices",
        "SELECT 1; DELETE FROM invoices",
        "WITH gone AS (DELETE FROM invoices RETURNING *) SELECT * FROM gone",
        "SELECT * INTO copy_of_invoices FROM invoices",
        "SELECT * FROM invoices FOR UPDATE",
        "COPY invoices TO '/tmp/invoices.csv'",
        "SET search_path = public",
        "SHOW search_path",
        "",
    ],
)
def test_anything_but_one_select_is_refused(query: str) -> None:
    with pytest.raises(UnsafeQuery):
        guard_select(query, VIEWS)


@pytest.mark.parametrize(
    "query",
    [
        "SELECT * FROM users",
        "SELECT * FROM public.invoices",
        "SELECT * FROM information_schema.columns",
        "SELECT * FROM pg_roles",
        # A WITH name is only valid inside its WITH; outside it, pg_roles is the catalog.
        "SELECT * FROM (WITH pg_roles AS (SELECT 1) SELECT * FROM pg_roles) a, pg_roles",
    ],
)
def test_only_the_ai_ro_views_can_be_read(query: str) -> None:
    with pytest.raises(UnsafeQuery, match="describe_views"):
        guard_select(query, VIEWS)


@pytest.mark.parametrize(
    "query",
    [
        "SELECT pg_sleep(10)",
        "SELECT pg_catalog.pg_sleep(1)",
        "SELECT set_config('search_path', 'public', true)",
        "SELECT current_setting('data_directory')",
        "SELECT query_to_xml('SELECT * FROM users', true, true, '')",
        "SELECT * FROM pg_ls_dir('.')",
        "SELECT nextval('invoices_id_seq')",
        "SELECT public.gen_random_uuid()",
    ],
)
def test_system_functions_are_refused(query: str) -> None:
    with pytest.raises(UnsafeQuery, match="fungsi"):
        guard_select(query, VIEWS)


def test_unreadable_sql_is_refused() -> None:
    with pytest.raises(UnsafeQuery, match="tidak bisa dibaca"):
        guard_select("SELECT 1 /* never closed", VIEWS)
