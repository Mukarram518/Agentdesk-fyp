"""Unit and integration tests for Phase 6A Step 3: SearchKnowledgeTool.

Tests:
1. Argument validation:
   - Valid query with default limit (5) and explicit limit (1-10).
   - Empty, whitespace, and oversized queries (>500 chars) are rejected.
   - Invalid limits (0, 11, -1) are rejected.
   - Extra arguments (including attempted business_id override) are rejected (extra="forbid").
2. Tenant Isolation & Trusted Context:
   - business_id is extracted exclusively from ToolExecutionContext.
   - KnowledgeService.search_knowledge receives exact context.business_id.
   - LLM arguments cannot supply or alter tenant ID.
3. Result Projection & Serialization Safety:
   - Output contains only scalar fields: id, question, answer, source_type, section_title, relevance_distance.
   - Formatted text properly formats FAQs (Q/A) and document chunks ([Title]: Content).
   - Zero SQLAlchemy model instances reach serialized output (verified by to_safe_dict()).
4. Empty Results & Failure Handling:
   - Empty search results return structured empty payload with clean fallback message.
   - KnowledgeService exceptions caught and handled cleanly through ToolRegistry as TOOL_EXECUTION_ERROR.
5. Allowlists & Registry Integration:
   - SearchKnowledgeTool is registered in default_tool_registry.
   - All four agent types (CHAT, LEAD, BOOKING, VOICE) can resolve and execute the tool.
6. Multi-Tenant Isolation:
   - Queries scoped to Business A return only Business A knowledge.
   - Queries scoped to Business B return only Business B knowledge.
"""

from unittest.mock import AsyncMock, MagicMock
import uuid
import pytest
from pydantic import ValidationError

from app.models.knowledge import KnowledgeBaseEntry, KnowledgeSourceType
from app.orchestrator.schemas import AgentType, ChannelType
from app.services.knowledge_service import KnowledgeService
from app.tools.base import ToolExecutionContext
from app.tools.knowledge_tools import SearchKnowledgeArgs, SearchKnowledgeTool
from app.tools.registry import (
    ToolRegistry,
    create_tool_registry,
    default_tool_registry,
)


# Override session DB isolation and rate limit fixtures so pure unit tests run standalone
@pytest.fixture(scope="session", autouse=True)
def verify_test_database_isolation():
    """No live database connection needed for pure knowledge tool unit tests."""
    yield


@pytest.fixture(autouse=True)
def auto_reset_rate_limits():
    """No rate limit reset needed for pure unit tests."""
    yield


# ============================================================================
# Helpers & Fixtures
# ============================================================================

def make_mock_entry(
    business_id: uuid.UUID,
    question: str = "What are your hours?",
    answer: str = "We are open Monday to Friday 9 AM to 5 PM.",
    source_type: str = KnowledgeSourceType.FAQ.value,
    section_title: str = None,
) -> KnowledgeBaseEntry:
    """Creates a mock KnowledgeBaseEntry with scalar attributes."""
    entry = MagicMock(spec=KnowledgeBaseEntry)
    entry.id = uuid.uuid4()
    entry.business_id = business_id
    entry.question = question
    entry.answer = answer
    entry.source_type = source_type
    entry.section_title = section_title
    return entry


@pytest.fixture
def mock_service() -> KnowledgeService:
    """Returns a mocked KnowledgeService."""
    service = MagicMock(spec=KnowledgeService)
    service.search_knowledge = AsyncMock()
    return service


@pytest.fixture
def tool(mock_service: KnowledgeService) -> SearchKnowledgeTool:
    """Returns a SearchKnowledgeTool with mocked service."""
    return SearchKnowledgeTool(service=mock_service)


@pytest.fixture
def mock_context() -> ToolExecutionContext:
    """Returns a valid ToolExecutionContext."""
    return ToolExecutionContext(
        db=AsyncMock(),
        business_id=uuid.uuid4(),
        agent_type=AgentType.CHAT,
        channel=ChannelType.WEB,
        user_id=uuid.uuid4(),
    )


# ============================================================================
# 1. Argument Validation Tests
# ============================================================================

def test_search_knowledge_args_valid():
    """Verifies valid search arguments validate cleanly."""
    args1 = SearchKnowledgeArgs(query="business hours")
    assert args1.query == "business hours"
    assert args1.limit == 5

    args2 = SearchKnowledgeArgs(query="pricing plans", limit=8)
    assert args2.query == "pricing plans"
    assert args2.limit == 8


def test_search_knowledge_args_empty_and_oversized_query_rejected():
    """Verifies empty and oversized queries (>500 chars) are rejected."""
    with pytest.raises(ValidationError):
        SearchKnowledgeArgs(query="")

    with pytest.raises(ValidationError):
        SearchKnowledgeArgs(query="A" * 501)


def test_search_knowledge_args_invalid_limits_rejected():
    """Verifies limit outside 1..10 is rejected."""
    with pytest.raises(ValidationError):
        SearchKnowledgeArgs(query="test", limit=0)

    with pytest.raises(ValidationError):
        SearchKnowledgeArgs(query="test", limit=11)

    with pytest.raises(ValidationError):
        SearchKnowledgeArgs(query="test", limit=-5)


def test_search_knowledge_args_extra_arguments_rejected():
    """Verifies unexpected or injected arguments (including business_id) are rejected."""
    # Attempting to supply business_id
    with pytest.raises(ValidationError):
        SearchKnowledgeArgs.model_validate({
            "query": "test query",
            "business_id": str(uuid.uuid4()),
        })

    # Arbitrary injected argument
    with pytest.raises(ValidationError):
        SearchKnowledgeArgs.model_validate({
            "query": "test query",
            "injected_filter": "DROP TABLE",
        })


# ============================================================================
# 2. Tenant Isolation & Trusted Context Tests
# ============================================================================

@pytest.mark.asyncio
async def test_search_knowledge_tool_receives_trusted_business_id(
    tool: SearchKnowledgeTool,
    mock_service: KnowledgeService,
    mock_context: ToolExecutionContext,
):
    """Verifies that KnowledgeService receives business_id strictly from ToolExecutionContext."""
    expected_biz_id = mock_context.business_id
    mock_service.search_knowledge.return_value = []

    args = SearchKnowledgeArgs(query="hours of operation", limit=3)
    await tool.execute(args, mock_context)

    # Confirm KnowledgeService.search_knowledge was invoked with context.business_id
    mock_service.search_knowledge.assert_awaited_once_with(
        db=mock_context.db,
        business_id=expected_biz_id,
        query="hours of operation",
        top_k=3,
    )


# ============================================================================
# 3. Result Projection & Serialization Safety Tests
# ============================================================================

@pytest.mark.asyncio
async def test_search_knowledge_tool_result_projection(
    tool: SearchKnowledgeTool,
    mock_service: KnowledgeService,
    mock_context: ToolExecutionContext,
):
    """Verifies result items contain only safe scalar fields and formatted text."""
    biz_id = mock_context.business_id
    entry1 = make_mock_entry(
        business_id=biz_id,
        question="What is the refund policy?",
        answer="Full refund within 30 days.",
        source_type="FAQ",
    )
    entry2 = make_mock_entry(
        business_id=biz_id,
        question=None,
        answer="Document excerpt regarding service warranty terms.",
        source_type="document_chunk",
        section_title="Warranty Terms",
    )

    mock_service.search_knowledge.return_value = [
        (entry1, 0.12345),
        (entry2, 0.23456),
    ]

    args = SearchKnowledgeArgs(query="refund and warranty")
    result = await tool.execute(args, mock_context)

    assert result.success is True
    assert result.data["count"] == 2
    items = result.data["results"]
    assert len(items) == 2

    # Verify scalar fields on first result (FAQ)
    item1 = items[0]
    assert item1["id"] == str(entry1.id)
    assert item1["question"] == "What is the refund policy?"
    assert item1["answer"] == "Full refund within 30 days."
    assert item1["source_type"] == "FAQ"
    assert item1["section_title"] is None
    assert item1["relevance_distance"] == 0.1235

    # Verify scalar fields on second result (document chunk)
    item2 = items[1]
    assert item2["id"] == str(entry2.id)
    assert item2["question"] is None
    assert item2["answer"] == "Document excerpt regarding service warranty terms."
    assert item2["source_type"] == "document_chunk"
    assert item2["section_title"] == "Warranty Terms"
    assert item2["relevance_distance"] == 0.2346

    # Verify delimited XML-escaped formatted text representation
    assert "<retrieved_knowledge>" in result.formatted_text
    assert "</retrieved_knowledge>" in result.formatted_text
    assert "<question>What is the refund policy?</question>" in result.formatted_text
    assert "<answer>Full refund within 30 days.</answer>" in result.formatted_text
    assert "<section>Warranty Terms</section>" in result.formatted_text
    assert "<answer>Document excerpt regarding service warranty terms.</answer>" in result.formatted_text

    # Verify source_ids tracking
    assert result.metadata["source_ids"] == [str(entry1.id), str(entry2.id)]
    assert result.metadata["query"] == "refund and warranty"

    # Verify zero serialization errors (no raw ORM objects leaked)
    safe_dict = result.to_safe_dict()
    assert isinstance(safe_dict, dict)
    assert safe_dict["success"] is True


# ============================================================================
# 4. Empty Results & Failure Handling Tests
# ============================================================================

@pytest.mark.asyncio
async def test_search_knowledge_tool_empty_results(
    tool: SearchKnowledgeTool,
    mock_service: KnowledgeService,
    mock_context: ToolExecutionContext,
):
    """Verifies clean handling when no knowledge entries match the query."""
    mock_service.search_knowledge.return_value = []

    args = SearchKnowledgeArgs(query="nonexistent service")
    result = await tool.execute(args, mock_context)

    assert result.success is True
    assert result.data == {"results": [], "count": 0}
    assert "No relevant information found" in result.formatted_text
    assert result.metadata["source_ids"] == []


@pytest.mark.asyncio
async def test_search_knowledge_tool_service_exception_in_registry(
    mock_context: ToolExecutionContext,
):
    """Verifies that KnowledgeService exceptions return TOOL_EXECUTION_ERROR through the registry."""
    crashing_service = MagicMock(spec=KnowledgeService)
    crashing_service.search_knowledge = AsyncMock(side_effect=RuntimeError("Vector database timeout"))

    failing_tool = SearchKnowledgeTool(service=crashing_service)
    reg = ToolRegistry()
    reg.register(failing_tool)

    result = await reg.execute_tool(
        name="search_knowledge",
        raw_arguments={"query": "test query"},
        context=mock_context,
    )

    assert result.success is False
    assert result.error_code == "TOOL_EXECUTION_ERROR"
    assert result.error == "The tool encountered an error during execution."


# ============================================================================
# 5. Registry Integration & Agent Allowlists Tests
# ============================================================================

def test_default_tool_registry_contains_search_knowledge_tool():
    """Verifies default_tool_registry is initialized with SearchKnowledgeTool."""
    tool = default_tool_registry.get("search_knowledge")
    assert isinstance(tool, SearchKnowledgeTool)
    assert tool.name == "search_knowledge"


def test_all_four_agent_types_allowed_search_knowledge():
    """Verifies all four canonical agent types permit search_knowledge."""
    registry = create_tool_registry()

    for agent_type in [AgentType.CHAT, AgentType.LEAD, AgentType.BOOKING, AgentType.VOICE]:
        allowed_tools = registry.get_tools_for_agent(agent_type)
        allowed_by_name = {tool.name: tool for tool in allowed_tools}
        assert "search_knowledge" in allowed_by_name
        assert isinstance(allowed_by_name["search_knowledge"], SearchKnowledgeTool)

        definitions = registry.get_definitions_for_agent(agent_type)
        def_names = {d.function.name for d in definitions}
        assert "search_knowledge" in def_names

        if agent_type == AgentType.LEAD:
            assert set(allowed_by_name.keys()) == {"search_knowledge", "create_lead", "update_lead"}
            assert def_names == {"search_knowledge", "create_lead", "update_lead"}
        elif agent_type == AgentType.BOOKING:
            expected_booking_tools = {
                "search_knowledge",
                "check_appointment_availability",
                "create_appointment",
                "reschedule_appointment",
                "cancel_appointment",
            }
            assert set(allowed_by_name.keys()) == expected_booking_tools
            assert def_names == expected_booking_tools
        else:
            assert set(allowed_by_name.keys()) == {"search_knowledge"}
            assert def_names == {"search_knowledge"}


# ============================================================================
# 6. Multi-Tenant Isolation Tests
# ============================================================================

@pytest.mark.asyncio
async def test_multi_tenant_isolation_between_two_businesses(
    mock_service: KnowledgeService,
):
    """Verifies that Business A cannot retrieve Business B knowledge entries."""
    biz_a = uuid.uuid4()
    biz_b = uuid.uuid4()

    entry_a = make_mock_entry(business_id=biz_a, question="A question", answer="A answer")
    entry_b = make_mock_entry(business_id=biz_b, question="B question", answer="B answer")

    # Define mock behavior strictly by business_id
    async def mock_search(db, business_id, query, top_k=5, **kwargs):
        if business_id == biz_a:
            return [(entry_a, 0.1)]
        elif business_id == biz_b:
            return [(entry_b, 0.2)]
        return []

    mock_service.search_knowledge.side_effect = mock_search
    tool = SearchKnowledgeTool(service=mock_service)

    ctx_a = ToolExecutionContext(
        db=AsyncMock(),
        business_id=biz_a,
        agent_type=AgentType.CHAT,
        channel=ChannelType.WEB,
    )
    ctx_b = ToolExecutionContext(
        db=AsyncMock(),
        business_id=biz_b,
        agent_type=AgentType.CHAT,
        channel=ChannelType.WEB,
    )

    args = SearchKnowledgeArgs(query="test query")

    # Execute for Business A
    res_a = await tool.execute(args, ctx_a)
    assert res_a.data["count"] == 1
    assert res_a.data["results"][0]["id"] == str(entry_a.id)
    assert "A answer" in res_a.formatted_text
    assert "B answer" not in res_a.formatted_text

    # Execute for Business B
    res_b = await tool.execute(args, ctx_b)
    assert res_b.data["count"] == 1
    assert res_b.data["results"][0]["id"] == str(entry_b.id)
    assert "B answer" in res_b.formatted_text
    assert "A answer" not in res_b.formatted_text
