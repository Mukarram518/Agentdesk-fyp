"""Tool registry coordinating tool registration, agent allowlist enforcement, and safe execution."""

import logging
from typing import Any, Dict, FrozenSet, List, Optional
from pydantic import ValidationError

from app.orchestrator.schemas import AgentType
from app.providers.llm.schemas import ToolDefinition
from app.tools.base import BaseTool, ToolExecutionContext, ToolResult
from app.tools.exceptions import (
    DuplicateToolError,
    ToolNotFoundError,
)

logger = logging.getLogger(__name__)

# Canonical tool allowlists per AgentType (governed by docs/06_AI_ORCHESTRATOR.md §22)
AGENT_TOOL_ALLOWLISTS: Dict[AgentType, FrozenSet[str]] = {
    AgentType.CHAT: frozenset({"search_knowledge"}),
    AgentType.LEAD: frozenset({"search_knowledge", "create_lead", "update_lead"}),
    AgentType.BOOKING: frozenset(
        {
            "search_knowledge",
            "check_appointment_availability",
            "create_appointment",
            "reschedule_appointment",
            "cancel_appointment",
        }
    ),
    AgentType.VOICE: frozenset({"search_knowledge"}),
}

SAFE_ERROR_MESSAGES = {
    "missing": "This argument is required.",
    "extra_forbidden": "Unrecognized argument. Extra fields are not permitted.",
    "string_too_short": "Value cannot be empty.",
    "string_too_long": "Value exceeds maximum allowed length.",
    "greater_than": "Value is below the minimum allowed limit.",
    "greater_than_equal": "Value is below the minimum allowed limit.",
    "less_than": "Value exceeds the maximum allowed limit.",
    "less_than_equal": "Value exceeds the maximum allowed limit.",
    "int_parsing": "Value must be a valid integer.",
    "int_type": "Value must be an integer.",
    "string_type": "Value must be text.",
}


def sanitize_pydantic_error(error: ValidationError) -> str:
    """Produces sanitized, safe error strings without reflecting untrusted input."""
    formatted_errors = []
    for err in error.errors():
        field_name = ".".join(str(loc) for loc in err.get("loc", [])) or "arguments"
        error_type = err.get("type", "")
        safe_msg = SAFE_ERROR_MESSAGES.get(error_type, "Invalid argument value.")
        formatted_errors.append(f"Field '{field_name}': {safe_msg}")
    return "Tool argument validation failed: " + "; ".join(formatted_errors)


class ToolRegistry:
    """Maintains registered tools and provides an authorized execution gateway."""

    def __init__(self) -> None:
        self._tools: Dict[str, BaseTool] = {}

    def register(self, tool: BaseTool) -> None:
        """Registers a tool instance.

        Allows idempotent re-registration of the same tool class.
        Raises DuplicateToolError if a different tool class attempts to register
        under an existing tool name.
        """
        if tool.name in self._tools:
            existing = self._tools[tool.name]
            if type(existing) is type(tool):
                logger.debug(f"Tool '{tool.name}' re-registered idempotently.")
                return
            raise DuplicateToolError(
                f"Cannot register tool '{type(tool).__name__}' as '{tool.name}'; "
                f"already registered by '{type(existing).__name__}'."
            )
        self._tools[tool.name] = tool
        logger.info(f"Registered tool: {tool.name}")

    def get(self, name: str) -> BaseTool:
        """Retrieves a registered tool by its unique name."""
        if name not in self._tools:
            raise ToolNotFoundError(name)
        return self._tools[name]

    def list_tools(self) -> List[BaseTool]:
        """Returns a shallow copy list of all registered tools."""
        return list(self._tools.values())

    def reset(self) -> None:
        """Clears all registered tools (used for test isolation)."""
        self._tools.clear()

    def get_tools_for_agent(self, agent_type: AgentType) -> List[BaseTool]:
        """Resolves permitted tool instances for the given AgentType."""
        allowed_names = AGENT_TOOL_ALLOWLISTS.get(agent_type, frozenset())
        return [self._tools[name] for name in allowed_names if name in self._tools]

    def get_definitions_for_agent(self, agent_type: AgentType) -> List[ToolDefinition]:
        """Generates ToolDefinition list for tools permitted for an agent."""
        return [tool.get_tool_definition() for tool in self.get_tools_for_agent(agent_type)]

    async def execute_tool(
        self,
        name: str,
        raw_arguments: Dict[str, Any],
        context: ToolExecutionContext,
    ) -> ToolResult:
        """Validates tool authorization and arguments, executes tool, and safely serializes output."""
        # 1. Agent allowlist authorization check (evaluated FIRST to prevent existence discovery)
        allowed_names = AGENT_TOOL_ALLOWLISTS.get(context.agent_type, frozenset())
        if name not in allowed_names:
            logger.warning(
                f"Unauthorized tool execution requested: '{str(name)[:64]}' "
                f"for agent '{getattr(context.agent_type, 'value', str(context.agent_type))}'"
            )
            return ToolResult(
                success=False,
                error="The requested tool is not authorized for this agent.",
                error_code="TOOL_UNAUTHORIZED",
            )

        # 2. Tool existence check (evaluated only after allowlist authorization succeeds)
        if name not in self._tools:
            logger.warning(f"Authorized tool not found in registry: '{str(name)[:64]}'")
            return ToolResult(
                success=False,
                error="The requested tool is not available.",
                error_code="TOOL_NOT_FOUND",
            )

        tool = self._tools[name]

        # 3. Argument validation with sanitized error feedback
        try:
            validated_args = tool.args_schema.model_validate(raw_arguments)
        except ValidationError as val_err:
            sanitized_msg = sanitize_pydantic_error(val_err)
            logger.warning(f"Tool argument validation failed: {sanitized_msg}")
            return ToolResult(
                success=False,
                error=sanitized_msg,
                error_code="TOOL_VALIDATION_ERROR",
            )

        # 4. Safe execution (caller owns transaction lifecycle; no unconditional session rollback)
        try:
            result = await tool.execute(validated_args, context)
        except Exception as exc:
            logger.error(f"Error during execution of tool '{str(name)[:64]}': {exc}", exc_info=True)
            return ToolResult(
                success=False,
                error="The tool encountered an error during execution.",
                error_code="TOOL_EXECUTION_ERROR",
            )

        # 5. Serialization safety boundary
        try:
            safe_dict = result.to_safe_dict()
            return ToolResult(
                success=safe_dict["success"],
                data=safe_dict["data"],
                formatted_text=safe_dict["formatted_text"],
                error=safe_dict["error"],
                error_code=safe_dict["error_code"],
                metadata=safe_dict["metadata"],
            )
        except (TypeError, ValueError, RecursionError) as ser_err:
            logger.error(
                f"Serialization error for tool '{str(name)[:64]}' output: {ser_err}",
                exc_info=True,
            )
            return ToolResult(
                success=False,
                error="Tool output serialization failed.",
                error_code="TOOL_SERIALIZATION_ERROR",
            )


def create_tool_registry() -> ToolRegistry:
    """Factory creating and populating a default ToolRegistry instance."""
    from app.tools.booking_tools import (
        CancelAppointmentTool,
        CheckAppointmentAvailabilityTool,
        CreateAppointmentTool,
        RescheduleAppointmentTool,
    )
    from app.tools.knowledge_tools import SearchKnowledgeTool
    from app.tools.lead_tools import CreateLeadTool, UpdateLeadTool

    registry = ToolRegistry()
    registry.register(SearchKnowledgeTool())
    registry.register(CreateLeadTool())
    registry.register(UpdateLeadTool())
    registry.register(CheckAppointmentAvailabilityTool())
    registry.register(CreateAppointmentTool())
    registry.register(RescheduleAppointmentTool())
    registry.register(CancelAppointmentTool())
    return registry


# Default singleton instance
default_tool_registry = create_tool_registry()
