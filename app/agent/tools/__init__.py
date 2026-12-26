"""The tools the model may call. The order is fixed: the tool list is part of the cached
prompt, so it must be the same on every request."""

from typing import Any

from app.agent.tools.invoices import LIST_INVOICES
from app.agent.tools.projects import LIST_PROJECTS
from app.agent.tools.registry import Tool
from app.agent.tools.tables import SHOW_TABLE

TOOLS: dict[str, Tool[Any]] = {
    tool.name: tool for tool in [LIST_PROJECTS, LIST_INVOICES, SHOW_TABLE]
}
TOOL_PARAMS = [tool.param() for tool in TOOLS.values()]
