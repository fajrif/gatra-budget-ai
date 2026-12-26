"""The tools the model may call. The order is fixed: the tool list is part of the cached
prompt, so it must be the same on every request."""

from typing import Any

from app.agent.tools.projects import LIST_PROJECTS
from app.agent.tools.registry import Tool

TOOLS: dict[str, Tool[Any]] = {tool.name: tool for tool in [LIST_PROJECTS]}
TOOL_PARAMS = [tool.param() for tool in TOOLS.values()]
