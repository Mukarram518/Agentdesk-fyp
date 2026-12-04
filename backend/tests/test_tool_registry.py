"""Unit tests for Phase 6A Step 2: ToolRegistry and Agent Allowlists.

Tests:
1. Registration & Lookup:
   - Successful registration and lookup by unique name.
   - get() raises ToolNotFoundError for unknown tools.
2. Duplicate Protection & Idempotency:
   - Registering a different class under an existing name raises DuplicateToolError.
   - Idempotent re-registration of the exact same class succeeds.
3. State Isolation & Encapsulation:
   - reset() clears all registered tools.
   - list_tools() returns a copy; mutating the returned list does not affect internal state.
4. Agent Allowlists:
   - get_tools_for_agent() resolves permitted tools strictly according to AGENT_TOOL_ALLOWLISTS.
   - get_definitions_for_agent() generates ToolDefinition list for permitted tools.
5. Authorization Enforcement in execute_tool():
   - Unknown tool returns TOOL_NOT_FOUND.
   - Tool not permitted for active AgentType returns TOOL_UNAUTHORIZED.
6. Sanitized Argument Validation:
   - Missing required argument returns sanitized TOOL_VALIDATION_ERROR.
   - Extra argument returns sanitized TOOL_VALIDATION_ERROR without reflecting raw input.
7. Safe Execution & Rollback Guard:
   - Successful tool execution returns ToolResult with sanitized data.
   - Tool raising unhandled exception returns TOOL_EXECUTION_ERROR and triggers session rollback.
8. Serialization Error Boundary:
   - Tool returning un-serializable object returns sanitized TOOL_SERIALIZATION_ERROR.
   - Tool producing dictionary key collision returns sanitized TOOL_SERIALIZATION_ERROR.
"""

from typing import Any, Dict, Optional, Type
from unittest.mock import AsyncMock
import uuid
import pytest
from pydantic import BaseModel, ConfigDict, Field

from app.orchestrator.schemas import AgentType, ChannelType
from app.providers.llm.schemas import ToolDefinition
from app.tools.base import BaseTool, ToolExecutionContext, ToolResult
from app.tools.exceptions import (
    DuplicateToolError,
    ToolError,
    ToolNotFoundError,
    ToolUnauthorizedError,
)
from app.tools.registry import (
    AGENT_TOOL_ALLOWLISTS,
    ToolRegistry,
    create_tool_registry,
    sanitize_pydantic_error,
)


# Override session DB isolation and rate limit fixtures so pure unit tests run standalone
@pytest.fixture(scope="session", autouse=True)
def verify_test_database_isolation():
    """No live database connection needed for pure tool registry unit tests."""
    yield


@pytest.fixture(autouse=True)
def auto_reset_rate_limits():
    """No rate limit reset needed for pure unit tests."""
    yield


# ============================================================================
# Test Fixtures & Mock Tools
# ============================================================================

class SearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(..., min_length=1, max_length=100)
    limit: Optional[int] = Field(default=5, ge=1, le=10)


class MockSearchKnowledgeTool(BaseTool):
    """Allowed mock tool named 'search_knowledge' matching AGENT_TOOL_ALLOWLISTS."""
    name = "search_knowledge"
    description = "Searches knowledge base."
    args_schema = SearchArgs

    async def execute(self, args: BaseModel, context: ToolExecutionContext) -> ToolResult:
        return ToolResult(
            success=True,
            data={"results": [f"Result for {(args.query)}"]},  # type: ignore[attr-defined]
            formatted_text=f"Result for {(args.query)}",  # type: ignore[attr-defined]
        )


class MockUnallowedTool(BaseTool):
    """Tool registered in registry but NOT permitted in AGENT_TOOL_ALLOWLISTS."""
    name = "restricted_action"
    description = "Restricted tool not on allowlists."
    args_schema = SearchArgs

    async def execute(self, args: BaseModel, context: ToolExecutionContext) -> ToolResult:
        return ToolResult(success=True, formatted_text="Should never execute")


class CrashingTool(BaseTool):
    """Tool that raises an unexpected runtime exception."""
    name = "search_knowledge"
    description = "Crashes on execution."
    args_schema = SearchArgs

    async def execute(self, args: BaseModel, context: ToolExecutionContext) -> ToolResult:
        raise RuntimeError("Database connection suddenly dropped!")


class UnserializableTool(BaseTool):
    """Tool that returns non-JSON-serializable data."""
    name = "search_knowledge"
    description = "Returns complex unsupported objects."
    args_schema = SearchArgs

    async def execute(self, args: BaseModel, context: ToolExecutionContext) -> ToolResult:
        class UnserializableDummy:
            pass

        return ToolResult(
            success=True,
            data={"raw_model": UnserializableDummy()},
        )


class KeyCollisionTool(BaseTool):
    """Tool that returns data with conflicting dictionary keys."""
    name = "search_knowledge"
    description = "Returns conflicting dictionary keys."
    args_schema = SearchArgs

    async def execute(self, args: BaseModel, context: ToolExecutionContext) -> ToolResult:
        return ToolResult(
            success=True,
            data={1: "first", "1": "second"},
        )


class CircularReferenceTool(BaseTool):
    """Tool that returns a circular dictionary structure triggering RecursionError."""
    name = "search_knowledge"
    description = "Returns self-referencing dictionary."
    args_schema = SearchArgs

    async def execute(self, args: BaseModel, context: ToolExecutionContext) -> ToolResult:
        circular: Dict[str, Any] = {}
        circular["self"] = circular
        return ToolResult(
            success=True,
            data=circular,
        )


@pytest.fixture
def registry() -> ToolRegistry:
    """Returns a fresh, isolated ToolRegistry instance."""
    return ToolRegistry()


@pytest.fixture
def mock_context() -> ToolExecutionContext:
    """Returns a valid ToolExecutionContext with a mocked AsyncSession."""
    mock_db = AsyncMock()
    return ToolExecutionContext(
        db=mock_db,
        business_id=uuid.uuid4(),
        agent_type=AgentType.CHAT,
        channel=ChannelType.WEB,
        user_id=uuid.uuid4(),
    )


# ============================================================================
# 1. Registration & Lookup Tests
# ============================================================================

def test_register_and_get_tool(registry: ToolRegistry):
    """Verifies successful registration and retrieval of a tool."""
    tool = MockSearchKnowledgeTool()
    registry.register(tool)

    retrieved = registry.get("search_knowledge")
    assert retrieved is tool
    assert retrieved.name == "search_knowledge"


def test_get_unknown_tool_raises_tool_not_found_error(registry: ToolRegistry):
    """Verifies get() raises ToolNotFoundError for unregistered tool names."""
    with pytest.raises(ToolNotFoundError) as exc_info:
        registry.get("non_existent_tool")
    assert exc_info.value.error_code == "TOOL_NOT_FOUND"
    assert "non_existent_tool" in exc_info.value.message


# ============================================================================
# 2. Duplicate Protection & Idempotency Tests
# ============================================================================

def test_duplicate_registration_different_class_raises_duplicate_tool_error(registry: ToolRegistry):
    """Verifies that attempting to register a different class under an existing name raises DuplicateToolError."""
    tool1 = MockSearchKnowledgeTool()
    tool2 = CrashingTool()  # Different class with name="search_knowledge"

    registry.register(tool1)
    with pytest.raises(DuplicateToolError) as exc_info:
        registry.register(tool2)

    assert exc_info.value.error_code == "DUPLICATE_TOOL_REGISTRATION"
    assert "search_knowledge" in exc_info.value.message


def test_idempotent_re_registration_same_class_succeeds(registry: ToolRegistry):
    """Verifies that registering the exact same tool class again succeeds idempotently."""
    tool = MockSearchKnowledgeTool()
    registry.register(tool)
    # Registering again should log debug and not raise
    registry.register(tool)
    registry.register(MockSearchKnowledgeTool())

    assert len(registry.list_tools()) == 1


# ============================================================================
# 3. Encapsulation & State Isolation Tests
# ============================================================================

def test_registry_reset(registry: ToolRegistry):
    """Verifies reset() removes all registered tools."""
    registry.register(MockSearchKnowledgeTool())
    assert len(registry.list_tools()) == 1

    registry.reset()
    assert len(registry.list_tools()) == 0
    with pytest.raises(ToolNotFoundError):
        registry.get("search_knowledge")


def test_list_tools_returns_copy_not_internal_dict(registry: ToolRegistry):
    """Verifies list_tools() does not allow external callers to mutate internal registry state."""
    tool = MockSearchKnowledgeTool()
    registry.register(tool)

    tools_list = registry.list_tools()
    assert len(tools_list) == 1

    # Mutating returned list must not affect registry
    tools_list.clear()
    assert len(registry.list_tools()) == 1


# ============================================================================
# 4. Agent Allowlists Tests
# ============================================================================

def test_get_tools_for_agent_filters_by_allowlist(registry: ToolRegistry):
    """Verifies get_tools_for_agent returns only tools permitted for that agent type."""
    tool1 = MockSearchKnowledgeTool()  # name = "search_knowledge"
    tool2 = MockUnallowedTool()        # name = "restricted_action"

    registry.register(tool1)
    registry.register(tool2)

    # Registered search_knowledge is permitted across all canonical agents
    for agent_type in [AgentType.CHAT, AgentType.LEAD, AgentType.BOOKING, AgentType.VOICE]:
        allowed = registry.get_tools_for_agent(agent_type)
        assert len(allowed) == 1
        assert allowed[0].name == "search_knowledge"


def test_get_definitions_for_agent_generates_tool_definitions(registry: ToolRegistry):
    """Verifies get_definitions_for_agent returns valid ToolDefinitions for permitted tools."""
    registry.register(MockSearchKnowledgeTool())

    definitions = registry.get_definitions_for_agent(AgentType.CHAT)
    assert len(definitions) == 1
    assert isinstance(definitions[0], ToolDefinition)
    assert definitions[0].function.name == "search_knowledge"
    assert definitions[0].function.parameters["additionalProperties"] is False


# ============================================================================
# 5. Authorization & Execution Gateway Tests
# ============================================================================

@pytest.mark.asyncio
async def test_execute_tool_success(registry: ToolRegistry, mock_context: ToolExecutionContext):
    """Verifies successful execution of an authorized tool with valid arguments."""
    registry.register(MockSearchKnowledgeTool())

    result = await registry.execute_tool(
        name="search_knowledge",
        raw_arguments={"query": "business hours", "limit": 3},
        context=mock_context,
    )

    assert result.success is True
    assert result.error is None
    assert result.data == {"results": ["Result for business hours"]}
    assert result.formatted_text == "Result for business hours"


@pytest.mark.asyncio
async def test_execute_tool_unauthorized_evaluated_before_existence_check(
    registry: ToolRegistry, mock_context: ToolExecutionContext
):
    """Verifies allowlist authorization check precedes registry existence lookup.

    Both unregistered tools and registered tools not permitted for the agent
    must return TOOL_UNAUTHORIZED with a static safe message, preventing existence probing.
    """
    # 1. Unregistered tool name outside allowlist
    result_unregistered = await registry.execute_tool(
        name="secret_admin_tool",
        raw_arguments={},
        context=mock_context,
    )
    assert result_unregistered.success is False
    assert result_unregistered.error_code == "TOOL_UNAUTHORIZED"
    assert result_unregistered.error == "The requested tool is not authorized for this agent."
    assert "secret_admin_tool" not in result_unregistered.error

    # 2. Registered tool outside allowlist
    registry.register(MockUnallowedTool())
    result_registered = await registry.execute_tool(
        name="restricted_action",
        raw_arguments={"query": "test"},
        context=mock_context,
    )
    assert result_registered.success is False
    assert result_registered.error_code == "TOOL_UNAUTHORIZED"
    assert result_registered.error == "The requested tool is not authorized for this agent."
    assert "restricted_action" not in result_registered.error


@pytest.mark.asyncio
async def test_execute_tool_unknown_agent_type_fails_closed(
    registry: ToolRegistry, mock_context: ToolExecutionContext
):
    """Verifies that an unknown or non-allowlisted agent type fails closed immediately."""
    registry.register(MockSearchKnowledgeTool())

    # Create context with an unauthorized / arbitrary agent type value
    class FakeAgentType:
        value = "unsupported_rogue_agent"

    hacked_context = ToolExecutionContext(
        db=mock_context.db,
        business_id=mock_context.business_id,
        agent_type=FakeAgentType(),  # type: ignore[arg-type]
        channel=ChannelType.WEB,
        user_id=mock_context.user_id,
    )

    result = await registry.execute_tool(
        name="search_knowledge",
        raw_arguments={"query": "test"},
        context=hacked_context,
    )

    assert result.success is False
    assert result.error_code == "TOOL_UNAUTHORIZED"
    assert result.error == "The requested tool is not authorized for this agent."


@pytest.mark.asyncio
async def test_execute_tool_authorized_but_unregistered_returns_tool_not_found(
    registry: ToolRegistry, mock_context: ToolExecutionContext
):
    """Verifies that an authorized tool name that has not yet been registered returns TOOL_NOT_FOUND."""
    # "search_knowledge" is in AGENT_TOOL_ALLOWLISTS[CHAT], but registry is empty
    assert len(registry.list_tools()) == 0

    result = await registry.execute_tool(
        name="search_knowledge",
        raw_arguments={"query": "test"},
        context=mock_context,
    )

    assert result.success is False
    assert result.error_code == "TOOL_NOT_FOUND"
    assert result.error == "The requested tool is not available."
    assert "search_knowledge" not in result.error


@pytest.mark.asyncio
async def test_execute_tool_malicious_names_never_echoed_in_public_errors(
    registry: ToolRegistry, mock_context: ToolExecutionContext
):
    """Verifies 500-char injections and path traversal payloads are never echoed in public error messages."""
    # 500-character malicious string
    long_attack_name = "A" * 500
    res_long = await registry.execute_tool(
        name=long_attack_name,
        raw_arguments={},
        context=mock_context,
    )
    assert res_long.success is False
    assert res_long.error_code == "TOOL_UNAUTHORIZED"
    assert res_long.error == "The requested tool is not authorized for this agent."
    assert long_attack_name not in res_long.error

    # Path-traversal and SQL injection style tool names
    path_traversal_name = "../../../../etc/passwd; DROP TABLE users;--"
    res_traversal = await registry.execute_tool(
        name=path_traversal_name,
        raw_arguments={},
        context=mock_context,
    )
    assert res_traversal.success is False
    assert res_traversal.error_code == "TOOL_UNAUTHORIZED"
    assert res_traversal.error == "The requested tool is not authorized for this agent."
    assert path_traversal_name not in res_traversal.error
    assert "passwd" not in res_traversal.error


# ============================================================================
# 6. Argument Validation & Sanitization Tests
# ============================================================================

@pytest.mark.asyncio
async def test_execute_tool_missing_required_arguments(
    registry: ToolRegistry, mock_context: ToolExecutionContext
):
    """Verifies missing required argument returns sanitized TOOL_VALIDATION_ERROR."""
    registry.register(MockSearchKnowledgeTool())

    result = await registry.execute_tool(
        name="search_knowledge",
        raw_arguments={"limit": 5},  # Missing required "query"
        context=mock_context,
    )

    assert result.success is False
    assert result.error_code == "TOOL_VALIDATION_ERROR"
    assert "query" in result.error
    assert "required" in result.error


@pytest.mark.asyncio
async def test_execute_tool_extra_arguments_rejected(
    registry: ToolRegistry, mock_context: ToolExecutionContext
):
    """Verifies extra unrecognized argument is rejected with sanitized message."""
    registry.register(MockSearchKnowledgeTool())

    result = await registry.execute_tool(
        name="search_knowledge",
        raw_arguments={
            "query": "valid query",
            "business_id": "malicious_override",
            "injected_command": "DROP TABLE",
        },
        context=mock_context,
    )

    assert result.success is False
    assert result.error_code == "TOOL_VALIDATION_ERROR"
    assert "Extra fields are not permitted" in result.error
    # Ensure raw injected values are NOT reflected in the error
    assert "malicious_override" not in result.error
    assert "DROP TABLE" not in result.error


# ============================================================================
# 7. Safe Execution & Transaction Independence Tests
# ============================================================================

@pytest.mark.asyncio
async def test_execute_tool_crashes_does_not_call_session_rollback(
    registry: ToolRegistry, mock_context: ToolExecutionContext
):
    """Verifies that an unhandled tool exception does NOT invoke db.rollback() in registry.

    The registry must not hijack the caller's transaction lifecycle.
    """
    registry.register(CrashingTool())

    result = await registry.execute_tool(
        name="search_knowledge",
        raw_arguments={"query": "crash"},
        context=mock_context,
    )

    assert result.success is False
    assert result.error_code == "TOOL_EXECUTION_ERROR"
    assert result.error == "The tool encountered an error during execution."
    # Confirms session rollback was NOT called by the registry
    mock_context.db.rollback.assert_not_called()  # type: ignore[attr-defined]


# ============================================================================
# 8. Serialization Error Boundary Tests
# ============================================================================

@pytest.mark.asyncio
async def test_execute_tool_unserializable_data_returns_serialization_error(
    registry: ToolRegistry, mock_context: ToolExecutionContext
):
    """Verifies that tool returning an unsupported object triggers TOOL_SERIALIZATION_ERROR."""
    registry.register(UnserializableTool())

    result = await registry.execute_tool(
        name="search_knowledge",
        raw_arguments={"query": "test"},
        context=mock_context,
    )

    assert result.success is False
    assert result.error_code == "TOOL_SERIALIZATION_ERROR"
    assert result.error == "Tool output serialization failed."


@pytest.mark.asyncio
async def test_execute_tool_key_collision_returns_serialization_error(
    registry: ToolRegistry, mock_context: ToolExecutionContext
):
    """Verifies that tool returning dictionary key collision triggers TOOL_SERIALIZATION_ERROR."""
    registry.register(KeyCollisionTool())

    result = await registry.execute_tool(
        name="search_knowledge",
        raw_arguments={"query": "test"},
        context=mock_context,
    )

    assert result.success is False
    assert result.error_code == "TOOL_SERIALIZATION_ERROR"
    assert result.error == "Tool output serialization failed."


@pytest.mark.asyncio
async def test_execute_tool_recursion_error_returns_serialization_error(
    registry: ToolRegistry, mock_context: ToolExecutionContext
):
    """Verifies that circular data structures triggering RecursionError are safely caught."""
    registry.register(CircularReferenceTool())

    result = await registry.execute_tool(
        name="search_knowledge",
        raw_arguments={"query": "test"},
        context=mock_context,
    )

    assert result.success is False
    assert result.error_code == "TOOL_SERIALIZATION_ERROR"
    assert result.error == "Tool output serialization failed."
