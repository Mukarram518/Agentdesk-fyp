"""Controlled Tool System for AgentDesk AI Orchestrator.

Provides the foundational interfaces, execution context, safe serialization,
domain exceptions, and central tool registry.
"""

from app.tools.base import (
    BaseTool,
    ToolExecutionContext,
    ToolResult,
    safe_json_serialize,
)
from app.tools.exceptions import (
    DuplicateToolError,
    ToolError,
    ToolExecutionError,
    ToolNotFoundError,
    ToolUnauthorizedError,
    ToolValidationError,
)
from app.tools.registry import (
    AGENT_TOOL_ALLOWLISTS,
    ToolRegistry,
    create_tool_registry,
    default_tool_registry,
)
from app.tools.knowledge_tools import (
    SearchKnowledgeArgs,
    SearchKnowledgeTool,
)
from app.tools.lead_tools import (
    CreateLeadArgs,
    CreateLeadTool,
    UpdateLeadArgs,
    UpdateLeadTool,
)

__all__ = [
    "BaseTool",
    "ToolExecutionContext",
    "ToolResult",
    "safe_json_serialize",
    "ToolError",
    "ToolNotFoundError",
    "ToolUnauthorizedError",
    "ToolValidationError",
    "ToolExecutionError",
    "DuplicateToolError",
    "AGENT_TOOL_ALLOWLISTS",
    "ToolRegistry",
    "create_tool_registry",
    "default_tool_registry",
    "SearchKnowledgeArgs",
    "SearchKnowledgeTool",
    "CreateLeadArgs",
    "CreateLeadTool",
    "UpdateLeadArgs",
    "UpdateLeadTool",
]
