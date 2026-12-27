"""The tools the model may call, as two fixed sets: one for everyone, and one with the SQL
tools for admins. Each set keeps its order: the tool list is part of the cached prompt, so a
user must get the same list on every request."""

from dataclasses import dataclass
from typing import Any

from anthropic.types.beta import BetaToolParam

from app.agent.tools.cost_operations import LIST_COST_OPERATIONS
from app.agent.tools.files import INSPECT_FILE, READ_ROWS
from app.agent.tools.imports import APPLY_MAPPING, APPLY_TEMPLATE, PATCH_ROWS
from app.agent.tools.invoices import LIST_INVOICES
from app.agent.tools.master_data import LIST_MASTER_DATA, LIST_PROJECT_GROUPS
from app.agent.tools.projects import LIST_PROJECTS
from app.agent.tools.registry import Tool
from app.agent.tools.reports import (
    GET_MONTHLY_REPORT,
    GET_OPERATIONAL_SUMMARY,
    GET_PROJECT_SUMMARY,
    GET_PROJECTS_SUMMARY,
)
from app.agent.tools.sql import DESCRIBE_VIEWS, RUN_SQL
from app.agent.tools.tables import SHOW_TABLE
from app.agent.tools.transactions import LIST_TRANSACTIONS
from app.core.security import CurrentUser


@dataclass(frozen=True)
class Toolset:
    tools: dict[str, Tool[Any]]  # by name; a call to any other name is answered with an error
    params: list[BetaToolParam]  # what the request sends, built once


def _toolset(*tools: Tool[Any]) -> Toolset:
    return Toolset({tool.name: tool for tool in tools}, [tool.param() for tool in tools])


DATA_TOOLS = (
    LIST_PROJECTS,
    LIST_PROJECT_GROUPS,
    LIST_INVOICES,
    LIST_TRANSACTIONS,
    LIST_COST_OPERATIONS,
    LIST_MASTER_DATA,
    GET_MONTHLY_REPORT,
    GET_PROJECTS_SUMMARY,
    GET_PROJECT_SUMMARY,
    GET_OPERATIONAL_SUMMARY,
    INSPECT_FILE,
    READ_ROWS,
    APPLY_MAPPING,
    APPLY_TEMPLATE,
    PATCH_ROWS,
)
EVERYONE = _toolset(*DATA_TOOLS, SHOW_TABLE)
WITH_SQL = _toolset(*DATA_TOOLS, DESCRIBE_VIEWS, RUN_SQL, SHOW_TABLE)
TOOLS = WITH_SQL.tools  # every tool, by name
# Mapping a sample file for the master page's Upload Template (app/agent/sample.py).
SAMPLE = _toolset(INSPECT_FILE, READ_ROWS, APPLY_MAPPING)


def toolset_for(user: CurrentUser, sql_available: bool) -> Toolset:
    """The SQL tools go to admins only, and only when the read-only database is configured."""
    return WITH_SQL if user.is_admin and sql_available else EVERYONE
