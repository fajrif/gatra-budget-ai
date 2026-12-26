"""The tools the model may call. The order is fixed: the tool list is part of the cached
prompt, so it must be the same on every request."""

from typing import Any

from app.agent.tools.cost_operations import LIST_COST_OPERATIONS
from app.agent.tools.invoices import LIST_INVOICES
from app.agent.tools.master_data import LIST_MASTER_DATA, LIST_PROJECT_GROUPS
from app.agent.tools.projects import LIST_PROJECTS
from app.agent.tools.registry import Tool
from app.agent.tools.tables import SHOW_TABLE
from app.agent.tools.transactions import LIST_TRANSACTIONS

TOOLS: dict[str, Tool[Any]] = {
    tool.name: tool
    for tool in [
        LIST_PROJECTS,
        LIST_PROJECT_GROUPS,
        LIST_INVOICES,
        LIST_TRANSACTIONS,
        LIST_COST_OPERATIONS,
        LIST_MASTER_DATA,
        SHOW_TABLE,
    ]
}
TOOL_PARAMS = [tool.param() for tool in TOOLS.values()]
