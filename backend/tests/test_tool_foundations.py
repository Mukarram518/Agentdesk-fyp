"""Unit tests for Phase 6A Step 1: Foundational Tool Abstractions & Domain Exceptions.

Tests:
1. ToolExecutionContext immutability:
   - Frozen dataclass raises FrozenInstanceError on field re-assignment.
2. safe_json_serialize utility:
   - Primitives: None, bool, int, float, str are preserved.
   - Complex types: UUID, datetime, date, time, Enum are properly serialized to JSON-safe primitives.
   - Nested structures: lists, dicts, tuples, sets, frozensets are recursively traversed.
   - Unsupported objects: custom classes, functions, and objects raise TypeError.
3. ToolResult serialization:
   - to_safe_dict() produces JSON-safe dictionaries without TypeError.
   - Handles None data and metadata gracefully.
4. BaseTool abstract class behavior:
   - Subclassing without implementing execute raises TypeError on instantiation.
   - Concrete subclass generates valid ToolDefinition adhering to provider expectations.
   - JSON Schema sets additionalProperties: False.
5. Domain exception hierarchy:
   - All exceptions inherit from ToolError and contain clean error codes.
"""

from dataclasses import FrozenInstanceError
from datetime import date, datetime, time, timezone
import enum
from typing import Any, Dict, Optional, Type
import uuid
import pytest
from pydantic import BaseModel, Field

from app.orchestrator.schemas import AgentType, ChannelType
from app.providers.llm.schemas import ToolDefinition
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


# Override session DB isolation and rate limit fixtures so pure unit tests run standalone
@pytest.fixture(scope="session", autouse=True)
def verify_test_database_isolation():
    """No live database connection needed for pure tool foundation unit tests."""
    yield


@pytest.fixture(autouse=True)
def auto_reset_rate_limits():
    """No rate limit reset needed for pure unit tests."""
    yield


class SampleEnum(str, enum.Enum):
    ALPHA = "alpha"
    BETA = "beta"


class UnsupportedDummyObject:
    """Dummy class representing arbitrary non-serializable objects (like ORM models)."""
    def __init__(self, val: str):
        self.val = val


# ============================================================================
# 1. ToolExecutionContext Immutability Tests
# ============================================================================

def test_tool_execution_context_is_frozen():
    """Verifies that ToolExecutionContext cannot be mutated after creation."""
    dummy_db = object()  # Placeholder for AsyncSession in unit test
    biz_id = uuid.uuid4()
    user_id = uuid.uuid4()

    ctx = ToolExecutionContext(
        db=dummy_db,  # type: ignore[arg-type]
        business_id=biz_id,
        agent_type=AgentType.CHAT,
        channel=ChannelType.WEB,
        user_id=user_id,
        conversation_id=biz_id,
    )

    assert ctx.business_id == biz_id
    assert ctx.agent_type == AgentType.CHAT
    assert ctx.channel == ChannelType.WEB
    assert ctx.user_id == user_id
    assert ctx.conversation_id == biz_id

    # Attempting to reassign any field must raise FrozenInstanceError
    with pytest.raises(FrozenInstanceError):
        ctx.business_id = uuid.uuid4()  # type: ignore[misc]

    with pytest.raises(FrozenInstanceError):
        ctx.conversation_id = uuid.uuid4()  # type: ignore[misc]

    with pytest.raises(FrozenInstanceError):
        ctx.agent_type = AgentType.LEAD  # type: ignore[misc]

    with pytest.raises(FrozenInstanceError):
        ctx.channel = ChannelType.VOICE  # type: ignore[misc]

    with pytest.raises(FrozenInstanceError):
        ctx.db = object()  # type: ignore[misc]


# ============================================================================
# 2. safe_json_serialize Tests
# ============================================================================

def test_safe_json_serialize_primitives():
    """Verifies primitives are returned as-is."""
    assert safe_json_serialize(None) is None
    assert safe_json_serialize(True) is True
    assert safe_json_serialize(False) is False
    assert safe_json_serialize(42) == 42
    assert safe_json_serialize(3.14159) == 3.14159
    assert safe_json_serialize("hello world") == "hello world"


def test_safe_json_serialize_complex_types():
    """Verifies UUID, datetime, date, time, and Enums are converted to primitives."""
    test_uuid = uuid.uuid4()
    assert safe_json_serialize(test_uuid) == str(test_uuid)

    now = datetime(2026, 11, 25, 12, 30, 0, tzinfo=timezone.utc)
    assert safe_json_serialize(now) == "2026-11-25T12:30:00+00:00"

    test_date = date(2026, 11, 25)
    assert safe_json_serialize(test_date) == "2026-11-25"

    test_time = time(14, 45, 0)
    assert safe_json_serialize(test_time) == "14:45:00"

    assert safe_json_serialize(SampleEnum.ALPHA) == "alpha"
    assert safe_json_serialize(AgentType.CHAT) == "chat"
    assert safe_json_serialize(ChannelType.WHATSAPP) == "whatsapp"


def test_safe_json_serialize_nested_collections():
    """Verifies recursive traversal of lists, dicts, tuples, and sets."""
    test_uuid = uuid.uuid4()
    now = datetime(2026, 11, 25, 12, 0, 0)

    data = {
        "id": test_uuid,
        "tags": ("faq", SampleEnum.BETA),
        "nested": {
            "timestamp": now,
            "counts": [1, 2, 3],
            "unique_items": {SampleEnum.ALPHA},
        },
    }

    serialized = safe_json_serialize(data)
    assert serialized == {
        "id": str(test_uuid),
        "tags": ["faq", "beta"],
        "nested": {
            "timestamp": "2026-11-25T12:00:00",
            "counts": [1, 2, 3],
            "unique_items": ["alpha"],
        },
    }


def test_safe_json_serialize_unsupported_object_raises_type_error():
    """Verifies that arbitrary or complex objects raise TypeError."""
    unsupported = UnsupportedDummyObject("test")
    with pytest.raises(TypeError) as exc_info:
        safe_json_serialize(unsupported)
    assert "UnsupportedDummyObject" in str(exc_info.value)
    assert "not JSON serializable" in str(exc_info.value)

    # In a nested structure, it should still fail safely
    nested_with_unsupported = {"key": [1, unsupported]}
    with pytest.raises(TypeError):
        safe_json_serialize(nested_with_unsupported)


def test_safe_json_serialize_dict_key_collision_int_str():
    """Verifies that integer and string key collision raises ValueError."""
    data = {1: "value_int", "1": "value_str"}
    with pytest.raises(ValueError) as exc_info:
        safe_json_serialize(data)
    assert "Dictionary key collision detected" in str(exc_info.value)
    assert "'1'" in str(exc_info.value)


def test_safe_json_serialize_dict_key_collision_uuid_str():
    """Verifies that UUID and string key collision raises ValueError."""
    test_uuid = uuid.uuid4()
    data = {test_uuid: "from_uuid", str(test_uuid): "from_str"}
    with pytest.raises(ValueError) as exc_info:
        safe_json_serialize(data)
    assert "Dictionary key collision detected" in str(exc_info.value)
    assert str(test_uuid) in str(exc_info.value)


def test_safe_json_serialize_dict_unsupported_key_type():
    """Verifies that unsupported dictionary key types raise TypeError."""
    unsupported_keys = [
        {(1, 2): "tuple_key"},
        {None: "none_key"},
        {UnsupportedDummyObject("test"): "custom_obj_key"},
    ]
    for bad_dict in unsupported_keys:
        with pytest.raises(TypeError) as exc_info:
            safe_json_serialize(bad_dict)
        assert "Unsupported dictionary key type" in str(exc_info.value)


def test_safe_json_serialize_deterministic_set():
    """Verifies that set serialization is always deterministic and stably sorted."""
    items = {"zebra", "apple", "mango", "banana"}
    res1 = safe_json_serialize(items)
    res2 = safe_json_serialize(set(reversed(list(items))))
    assert res1 == ["apple", "banana", "mango", "zebra"]
    assert res1 == res2

    # Mixed types: numbers, strings, UUIDs
    u1 = uuid.UUID("00000000-0000-0000-0000-000000000001")
    u2 = uuid.UUID("00000000-0000-0000-0000-000000000002")
    mixed_set = {u2, u1, "text", 100, 25}
    res_mixed = safe_json_serialize(mixed_set)
    assert isinstance(res_mixed, list)
    assert len(res_mixed) == 5
    assert res_mixed == safe_json_serialize(set(reversed(list(mixed_set))))


def test_safe_json_serialize_deterministic_frozenset():
    """Verifies that frozenset serialization is deterministic and stably sorted."""
    items = frozenset({"charlie", "alpha", "bravo"})
    res1 = safe_json_serialize(items)
    res2 = safe_json_serialize(frozenset(reversed(list(items))))
    assert res1 == ["alpha", "bravo", "charlie"]
    assert res1 == res2


# ============================================================================
# 3. ToolResult Tests
# ============================================================================

def test_tool_result_to_safe_dict():
    """Verifies ToolResult.to_safe_dict converts all nested contents cleanly."""
    res_id = uuid.uuid4()
    result = ToolResult(
        success=True,
        data={"id": res_id, "status": SampleEnum.ALPHA},
        formatted_text="Operation succeeded.",
        metadata={"created_at": datetime(2026, 11, 25, 10, 0, 0)},
    )

    safe_dict = result.to_safe_dict()
    assert safe_dict["success"] is True
    assert safe_dict["data"] == {"id": str(res_id), "status": "alpha"}
    assert safe_dict["formatted_text"] == "Operation succeeded."
    assert safe_dict["error"] is None
    assert safe_dict["metadata"] == {"created_at": "2026-11-25T10:00:00"}


def test_tool_result_empty_fields():
    """Verifies ToolResult handles empty/None data and metadata."""
    result = ToolResult(
        success=False,
        error="Something failed.",
        error_code="TOOL_ERROR",
    )

    safe_dict = result.to_safe_dict()
    assert safe_dict["success"] is False
    assert safe_dict["data"] is None
    assert safe_dict["formatted_text"] == ""
    assert safe_dict["error"] == "Something failed."
    assert safe_dict["error_code"] == "TOOL_ERROR"
    assert safe_dict["metadata"] == {}


# ============================================================================
# 4. BaseTool Abstract Class & ToolDefinition Tests
# ============================================================================

class MockArgs(BaseModel):
    query: str = Field(..., min_length=1, max_length=100, description="Search query")
    limit: Optional[int] = Field(default=5, ge=1, le=20, description="Max results")


class MockTool(BaseTool):
    name = "mock_tool"
    description = "A mock tool for testing definition generation."
    args_schema = MockArgs

    async def execute(self, args: BaseModel, context: ToolExecutionContext) -> ToolResult:
        return ToolResult(success=True, formatted_text=f"Result for {(args.query)}")  # type: ignore


def test_base_tool_abstract_behavior():
    """Verifies BaseTool cannot be instantiated directly without implementing execute."""
    class IncompleteTool(BaseTool):
        name = "incomplete"
        description = "Incomplete"
        args_schema = MockArgs

    with pytest.raises(TypeError):
        IncompleteTool()  # type: ignore[abstract]


def test_base_tool_get_tool_definition():
    """Verifies get_tool_definition() creates a valid ToolDefinition with additionalProperties: False."""
    tool = MockTool()
    tool_def = tool.get_tool_definition()

    assert isinstance(tool_def, ToolDefinition)
    assert tool_def.type == "function"
    assert tool_def.function.name == "mock_tool"
    assert tool_def.function.description == "A mock tool for testing definition generation."

    params = tool_def.function.parameters
    assert params["type"] == "object"
    assert params["additionalProperties"] is False
    assert "query" in params["properties"]
    assert "limit" in params["properties"]
    assert params["required"] == ["query"]


# ============================================================================
# 5. Domain Exception Hierarchy Tests
# ============================================================================

def test_tool_exceptions_hierarchy():
    """Verifies all domain exceptions inherit from ToolError and contain clean error codes."""
    exc1 = ToolNotFoundError("search_test")
    assert isinstance(exc1, ToolError)
    assert exc1.error_code == "TOOL_NOT_FOUND"
    assert "search_test" in exc1.message
    assert exc1.tool_name == "search_test"

    exc2 = ToolUnauthorizedError("Not permitted for agent.")
    assert isinstance(exc2, ToolError)
    assert exc2.error_code == "TOOL_UNAUTHORIZED"
    assert exc2.message == "Not permitted for agent."

    exc3 = ToolValidationError("Invalid argument types.")
    assert isinstance(exc3, ToolError)
    assert exc3.error_code == "TOOL_VALIDATION_ERROR"

    exc4 = ToolExecutionError("Execution crashed.")
    assert isinstance(exc4, ToolError)
    assert exc4.error_code == "TOOL_EXECUTION_ERROR"

    exc5 = DuplicateToolError("Tool already exists.")
    assert isinstance(exc5, ToolError)
    assert exc5.error_code == "DUPLICATE_TOOL_REGISTRATION"
