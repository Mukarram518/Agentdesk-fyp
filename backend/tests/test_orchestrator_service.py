"""Unit tests for AgentDesk AI Orchestrator service and intent routing (Phase 6.2D).

Verifies:
1. Deterministic intent routing (FAQ, Lead, Appointment, General, Unknown).
2. Agent selection (Chat, Lead, Booking, Voice) and config respect (lead_enabled, voice_enabled).
3. End-to-end turn processing with MockLLMProvider.
4. Language detection integration (English, Native Urdu, Roman Urdu).
5. Source ID preservation from retrieved knowledge into AgentTurnOutput.sources.
6. Token usage preservation from LLM provider.
7. Empty/whitespace LLM response handling with safe fallback.
8. LLM provider error handling with graceful, secure fallback without leaking secrets.
9. Tool call boundary: model tool calls captured in turn output without unverified execution.
10. Zero database mutations or conversation persistence.
"""

from unittest.mock import AsyncMock, MagicMock
import uuid
import pytest

from app.models.business import Business
from app.models.knowledge import KnowledgeBaseEntry
from app.agents import (
    BaseAgent,
    BookingAgent,
    ChatAgent,
    LeadAgent,
    VoiceAgent,
    AgentRegistry,
    default_agent_registry,
    get_agent,
)
from app.orchestrator import (
    AIOrchestrator,
    AgentConfig,
    AgentTurnInput,
    AgentTurnOutput,
    AgentType,
    ChannelType,
    ContextBuilder,
    DEFAULT_MAX_TOOL_ITERATIONS,
    DEFAULT_MAX_TOTAL_TOOL_CALLS,
    IntentType,
    LanguageCode,
    detect_intent,
    resolve_agent,
    select_agent,
)
from app.orchestrator.service import FALLBACK_RESPONSES
from app.tools import (
    AGENT_TOOL_ALLOWLISTS,
    BaseTool,
    SearchKnowledgeTool,
    ToolExecutionContext,
    ToolRegistry,
    ToolResult,
    create_tool_registry,
    default_tool_registry,
)
from app.providers.llm import (
    ChatMessage,
    LLMAuthenticationError,
    LLMProviderError,
    LLMRateLimitError,
    LLMResponse,
    LLMTimeoutError,
    MessageRole,
    MockLLMProvider,
    TokenUsage,
    ToolCall,
    ToolCallFunction,
)
from pydantic import BaseModel, ConfigDict, Field


# Override session DB isolation and rate limit fixtures so pure unit tests run standalone
@pytest.fixture(scope="session", autouse=True)
def verify_test_database_isolation():
    """No live database connection needed for pure orchestrator unit tests."""
    yield


@pytest.fixture(autouse=True)
def auto_reset_rate_limits():
    """No rate limit reset needed for pure unit tests."""
    yield


# =====================================================================
# 1. Deterministic Intent Routing Tests
# =====================================================================

def test_intent_routing_appointment():
    """Verifies appointment and booking requests across English, Roman Urdu, and Urdu."""
    queries = [
        "Can I book an appointment tomorrow?",
        "I need to schedule a consultation with the doctor.",
        "I want to book an appointment.",
        "Schedule a consultation.",
        "Reserve a slot for next Monday.",
        "I want to book a meeting with your team.",
        "Kal 3 baje appointment mil sakti hai?",
        "Appointment kaise book karwa sakta hoon?",
        "میں اپائنٹمنٹ کیسے بک کر سکتا ہوں؟",
        "کیا کل کے لیے کوئی سلاٹ دستیاب ہے؟",
    ]
    for q in queries:
        assert detect_intent(q) == IntentType.APPOINTMENT, f"Failed for query: {q}"


def test_intent_routing_appointment_false_positives_prevented():
    """Verifies that bookshop inquiries and noun 'book' references do not trigger APPOINTMENT intent."""
    non_appointment_queries = [
        ("What services does Zain Book Shop provide?", IntentType.FAQ),
        ("What books do you sell?", IntentType.UNKNOWN),
        ("Do you have science books available?", IntentType.UNKNOWN),
        ("Where is your book shop located?", IntentType.FAQ),
    ]
    for q, expected_intent in non_appointment_queries:
        detected = detect_intent(q)
        assert detected != IntentType.APPOINTMENT, f"Falsely classified as APPOINTMENT: {q}"
        assert detected == expected_intent, f"Expected {expected_intent} for '{q}', got {detected}"


def test_intent_routing_lead():
    """Verifies buying intent and pricing inquiries across English, Roman Urdu, and Urdu."""
    queries = [
        "How much does your service cost?",
        "What are your pricing packages?",
        "I want to purchase the premium plan.",
        "Consultation fee kitni hai?",
        "Pricing packages kya hain?",
        "پیکیجز کی قیمتیں کیا ہیں؟",
        "سروس کی فیس کتنی ہے؟",
        "How much is the Class 11 Mathematics textbook?",
        "How much does this service cost?",
        "What is your pricing?",
        "How much are these books?",
        "How much for a haircut?",
        "What is the price?",
    ]
    for q in queries:
        assert detect_intent(q) == IntentType.LEAD, f"Failed for query: {q}"


def test_intent_routing_knowledge_search_directives():
    """Verifies that explicit search_knowledge directives route to FAQ/ChatAgent,
    even when search phrases contain quoted pricing, cost, or appointment terms.
    """
    directives = [
        (
            "Please use the knowledge search tool to search the uploaded PDF for "
            "'Class 11 Mathematics textbook sample price'. Retrieve the listed price "
            "and the accompanying disclaimer, then answer using the retrieved information."
        ),
        "Search the knowledge base for 'premium plan price'.",
        "Use the search tool to find the cost of services.",
        "Search the uploaded PDF for 'appointment scheduling fee'.",
        "Look up in the uploaded document what the purchase price is.",
    ]
    for q in directives:
        detected = detect_intent(q)
        assert detected == IntentType.FAQ, f"Expected FAQ intent for directive, got {detected}: {q}"
        assert detected != IntentType.LEAD, f"Falsely classified as LEAD: {q}"

        # Must select ChatAgent even when lead_enabled is True
        config = AgentConfig(lead_enabled=True)
        agent_type = select_agent(detected, ChannelType.WEB, agent_config=config)
        assert agent_type == AgentType.CHAT, f"Expected ChatAgent for directive with lead_enabled=True, got {agent_type}"

        resolved = resolve_agent(detected, ChannelType.WEB, agent_config=config)
        assert isinstance(resolved, ChatAgent)


def test_intent_routing_faq():
    """Verifies informational and FAQ inquiries across English, Roman Urdu, and Urdu."""
    queries = [
        "What time does your office open?",
        "Where is your clinic located?",
        "What is your refund policy?",
        "Office timings aur location kya hain?",
        "Aap ka office kab khulta hai?",
        "آپ کا دفتر کب کھلتا ہے؟",
        "آپ کی کمپنی کا پتہ کیا ہے؟",
    ]
    for q in queries:
        assert detect_intent(q) == IntentType.FAQ, f"Failed for query: {q}"


def test_intent_routing_general():
    """Verifies greetings and pleasantries without specific business inquiries."""
    queries = [
        "Hello there!",
        "Hi, how are you?",
        "Good morning!",
        "Thank you so much!",
        "Assalam o alaikum!",
        "Shukriya, Allah hafiz",
        "السلام علیکم، کیسے ہیں آپ؟",
        "بہت شکریہ",
    ]
    for q in queries:
        assert detect_intent(q) == IntentType.GENERAL, f"Failed for query: {q}"


def test_intent_routing_unknown():
    """Verifies unknown intent fallback on gibberish, numeric, or unclassifiable text."""
    queries = [
        "123456789",
        "???",
        "asdfghjkl",
        "",
        "   ",
    ]
    for q in queries:
        assert detect_intent(q) == IntentType.UNKNOWN, f"Failed for query: {q}"


# =====================================================================
# 2. Agent Selection Tests
# =====================================================================

def test_agent_selection_by_intent():
    """Verifies agent selection according to intent type."""
    assert select_agent(IntentType.APPOINTMENT, ChannelType.WEB) == AgentType.BOOKING
    assert select_agent(IntentType.LEAD, ChannelType.WEB) == AgentType.LEAD
    assert select_agent(IntentType.FAQ, ChannelType.WEB) == AgentType.CHAT
    assert select_agent(IntentType.GENERAL, ChannelType.WEB) == AgentType.CHAT
    assert select_agent(IntentType.UNKNOWN, ChannelType.WEB) == AgentType.CHAT


def test_agent_selection_lead_disabled_fallback():
    """Verifies that lead agent falls back to chat when lead_enabled is False."""
    config_lead_disabled = AgentConfig(lead_enabled=False)
    selected = select_agent(
        intent=IntentType.LEAD,
        channel=ChannelType.WEB,
        agent_config=config_lead_disabled,
    )
    assert selected == AgentType.CHAT


def test_agent_selection_voice_channel():
    """Verifies that voice channel selects Voice Agent when voice_enabled is True."""
    config_voice_enabled = AgentConfig(voice_enabled=True)
    selected = select_agent(
        intent=IntentType.FAQ,
        channel=ChannelType.VOICE,
        agent_config=config_voice_enabled,
    )
    assert selected == AgentType.VOICE

    # When voice is disabled on voice channel, routes according to intent
    config_voice_disabled = AgentConfig(voice_enabled=False)
    selected_fallback = select_agent(
        intent=IntentType.FAQ,
        channel=ChannelType.VOICE,
        agent_config=config_voice_disabled,
    )
    assert selected_fallback == AgentType.CHAT


def test_resolve_agent_all_routing_cases():
    """Verifies that resolve_agent returns the correct concrete BaseAgent instance
    for all intent, channel, and agent_config configurations.
    """
    # 1. Voice channel with voice enabled -> VoiceAgent instance
    voice_config = AgentConfig(voice_enabled=True)
    voice_agent = resolve_agent(IntentType.FAQ, ChannelType.VOICE, agent_config=voice_config)
    assert isinstance(voice_agent, VoiceAgent)
    assert voice_agent.agent_type == AgentType.VOICE

    # 2. Appointment intent -> BookingAgent instance
    booking_agent = resolve_agent(IntentType.APPOINTMENT, ChannelType.WEB)
    assert isinstance(booking_agent, BookingAgent)
    assert booking_agent.agent_type == AgentType.BOOKING

    # 3. Lead intent with lead_enabled=True -> LeadAgent instance
    lead_config = AgentConfig(lead_enabled=True)
    lead_agent = resolve_agent(IntentType.LEAD, ChannelType.WEB, agent_config=lead_config)
    assert isinstance(lead_agent, LeadAgent)
    assert lead_agent.agent_type == AgentType.LEAD

    # 4. Lead intent with lead_enabled=False -> ChatAgent fallback instance
    no_lead_config = AgentConfig(lead_enabled=False)
    lead_fallback = resolve_agent(IntentType.LEAD, ChannelType.WEB, agent_config=no_lead_config)
    assert isinstance(lead_fallback, ChatAgent)
    assert lead_fallback.agent_type == AgentType.CHAT

    # 5. FAQ, General, and Unknown intents -> ChatAgent instance
    assert isinstance(resolve_agent(IntentType.FAQ, ChannelType.WEB), ChatAgent)
    assert isinstance(resolve_agent(IntentType.GENERAL, ChannelType.WEB), ChatAgent)
    assert isinstance(resolve_agent(IntentType.UNKNOWN, ChannelType.WEB), ChatAgent)


def test_resolve_agent_with_custom_registry():
    """Verifies that resolve_agent uses an explicitly passed AgentRegistry."""
    custom_registry = AgentRegistry()
    agent = resolve_agent(
        intent=IntentType.APPOINTMENT,
        channel=ChannelType.WEB,
        registry=custom_registry,
    )
    assert isinstance(agent, BookingAgent)
    # Must be the exact singleton from the injected custom_registry
    assert agent is custom_registry.get_agent(AgentType.BOOKING)
    assert agent is not default_agent_registry.get_agent(AgentType.BOOKING) or custom_registry is not default_agent_registry


# =====================================================================
# 3. AIOrchestrator End-to-End Turn Processing Tests
# =====================================================================

@pytest.mark.asyncio
async def test_orchestrator_handle_turn_faq_success():
    """Verifies complete turn execution for an FAQ query using MockLLMProvider."""
    business_id = uuid.uuid4()
    entry_id = uuid.uuid4()

    mock_db = MagicMock()
    mock_ks = MagicMock()
    mock_br = MagicMock()

    # Mock business entity
    business = MagicMock(spec=Business)
    business.id = business_id
    business.name = "Health First Clinic"
    business.slug = "health-first"
    mock_br.get_by_id = AsyncMock(return_value=business)

    # Mock knowledge entry
    entry = MagicMock(spec=KnowledgeBaseEntry)
    entry.id = entry_id
    entry.business_id = business_id
    entry.question = "What are your clinic hours?"
    entry.answer = "We are open Monday to Saturday from 9 AM to 8 PM."
    entry.source_type = "FAQ"
    entry.tags = ["hours", "timings"]
    entry.section_title = None

    mock_ks.search_knowledge = AsyncMock(return_value=[(entry, 0.15)])

    context_builder = ContextBuilder(
        knowledge_service=mock_ks,
        business_repo=mock_br,
    )

    mock_llm = MockLLMProvider(
        responses=["We are open Monday to Saturday from 9 AM to 8 PM."],
    )

    orchestrator = AIOrchestrator(
        llm_provider=mock_llm,
        context_builder=context_builder,
    )

    turn_input = AgentTurnInput(
        business_id=business_id,
        channel=ChannelType.WEB,
        message="What are your clinic hours?",
    )

    output: AgentTurnOutput = await orchestrator.handle_turn(
        db=mock_db,
        turn_input=turn_input,
    )

    assert isinstance(output, AgentTurnOutput)
    assert output.response == "We are open Monday to Saturday from 9 AM to 8 PM."
    assert output.language == LanguageCode.EN
    assert output.intent == IntentType.FAQ
    assert output.agent == AgentType.CHAT
    assert output.sources == [entry_id]
    assert output.confidence is not None and output.confidence > 0.8
    assert output.usage is not None
    assert output.usage.total_tokens > 0
    assert output.metadata["provider"] == "mock"


@pytest.mark.asyncio
async def test_orchestrator_handle_turn_appointment_booking():
    """Verifies appointment intent routing and Booking agent selection."""
    business_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock()
    mock_ks.search_knowledge = AsyncMock(return_value=[])
    mock_br = MagicMock()
    mock_br.get_by_id = AsyncMock(return_value=None)

    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)
    mock_llm = MockLLMProvider(default_response="I can help you book an appointment. What date suits you?")

    orchestrator = AIOrchestrator(llm_provider=mock_llm, context_builder=context_builder)

    turn_input = AgentTurnInput(
        business_id=business_id,
        channel=ChannelType.WHATSAPP,
        message="Can I schedule a consultation tomorrow at 3 PM?",
    )

    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)
    assert output.intent == IntentType.APPOINTMENT
    assert output.agent == AgentType.BOOKING
    assert output.language == LanguageCode.EN
    assert "book an appointment" in output.response


@pytest.mark.asyncio
async def test_orchestrator_handle_turn_lead_agent():
    """Verifies lead intent routing and Lead agent selection."""
    business_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock()
    mock_ks.search_knowledge = AsyncMock(return_value=[])
    mock_br = MagicMock()
    mock_br.get_by_id = AsyncMock(return_value=None)

    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)
    mock_llm = MockLLMProvider(default_response="Our standard package costs $100 per month.")

    orchestrator = AIOrchestrator(llm_provider=mock_llm, context_builder=context_builder)

    turn_input = AgentTurnInput(
        business_id=business_id,
        channel=ChannelType.WEB,
        message="What is the price of your monthly package?",
    )

    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)
    assert output.intent == IntentType.LEAD
    assert output.agent == AgentType.LEAD
    assert output.language == LanguageCode.EN


@pytest.mark.asyncio
async def test_orchestrator_handle_turn_multilingual_urdu():
    """Verifies Native Urdu and Roman Urdu language detection and propagation in orchestrator."""
    business_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock()
    mock_ks.search_knowledge = AsyncMock(return_value=[])
    mock_br = MagicMock()
    mock_br.get_by_id = AsyncMock(return_value=None)

    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)
    mock_llm = MockLLMProvider(default_response="جی بالکل، ہمارا کلینک صبح 9 بجے کھلتا ہے۔")

    orchestrator = AIOrchestrator(llm_provider=mock_llm, context_builder=context_builder)

    # 1. Native Urdu turn
    ur_turn = AgentTurnInput(
        business_id=business_id,
        channel=ChannelType.WEB,
        message="آپ کا دفتر کب کھلتا ہے؟",
    )
    ur_output = await orchestrator.handle_turn(db=mock_db, turn_input=ur_turn)
    assert ur_output.language == LanguageCode.UR
    assert ur_output.intent == IntentType.FAQ
    assert ur_output.agent == AgentType.CHAT

    # 2. Roman Urdu turn
    mock_llm.set_default_response("Ji bilkul, office subah 9 baje open hota hai.")
    mixed_turn = AgentTurnInput(
        business_id=business_id,
        channel=ChannelType.WHATSAPP,
        message="Office kab khulta hai?",
    )
    mixed_output = await orchestrator.handle_turn(db=mock_db, turn_input=mixed_turn)
    assert mixed_output.language == LanguageCode.MIXED
    assert mixed_output.intent == IntentType.FAQ


@pytest.mark.asyncio
async def test_orchestrator_tool_calls_preserved_not_executed():
    """Verifies that tool calls returned by LLM are preserved in output but not executed."""
    business_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock()
    mock_ks.search_knowledge = AsyncMock(return_value=[])
    mock_br = MagicMock()
    mock_br.get_by_id = AsyncMock(return_value=None)

    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    tool_call = ToolCall(
        id="call_check_avail_99",
        function=ToolCallFunction(
            name="check_calendar_availability",
            arguments='{"date": "2026-11-15"}',
        ),
    )
    mock_llm = MockLLMProvider(
        responses=[
            LLMResponse(
                content="Checking available slots for you...",
                tool_calls=[tool_call],
                model="mock-model",
                provider="mock",
                finish_reason="tool_calls",
            ),
            "I am sorry, calendar booking is not yet available online.",
        ]
    )

    orchestrator = AIOrchestrator(llm_provider=mock_llm, context_builder=context_builder)

    turn_input = AgentTurnInput(
        business_id=business_id,
        channel=ChannelType.WEB,
        message="Can I book on November 15?",
    )

    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)
    assert len(output.tool_calls) == 1
    assert output.tool_calls[0].id == "call_check_avail_99"
    assert output.tool_calls[0].function.name == "check_calendar_availability"
    assert output.response == "I am sorry, calendar booking is not yet available online."


@pytest.mark.asyncio
async def test_orchestrator_empty_provider_response_fallback():
    """Verifies that an empty or whitespace response from the provider falls back safely."""
    business_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock()
    mock_ks.search_knowledge = AsyncMock(return_value=[])
    mock_br = MagicMock()
    mock_br.get_by_id = AsyncMock(return_value=None)

    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    mock_llm = MagicMock()
    # Mock provider returning an empty/whitespace text response
    mock_response = MagicMock()
    mock_response.content = "   "
    mock_response.tool_calls = []
    mock_response.usage = None
    mock_response.model = "test-model"
    mock_response.provider = "test"
    mock_response.finish_reason = "stop"
    mock_llm.generate = AsyncMock(return_value=mock_response)
    mock_llm.model_name = "test-model"
    mock_llm.provider_name = "test"

    orchestrator = AIOrchestrator(llm_provider=mock_llm, context_builder=context_builder)

    turn_input = AgentTurnInput(
        business_id=business_id,
        channel=ChannelType.WEB,
        message="Hello",
    )

    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)
    assert output.response == FALLBACK_RESPONSES[LanguageCode.EN]


@pytest.mark.asyncio
async def test_orchestrator_provider_exception_safe_fallback():
    """Verifies that LLM provider errors are caught gracefully without leaking stack traces or secrets."""
    business_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock()
    mock_ks.search_knowledge = AsyncMock(return_value=[])
    mock_br = MagicMock()
    mock_br.get_by_id = AsyncMock(return_value=None)

    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    mock_llm = MagicMock()
    mock_llm.generate = AsyncMock(side_effect=LLMTimeoutError("Groq request timed out after 30s"))
    mock_llm.model_name = "mock-model"
    mock_llm.provider_name = "mock-provider"

    orchestrator = AIOrchestrator(llm_provider=mock_llm, context_builder=context_builder)

    turn_input = AgentTurnInput(
        business_id=business_id,
        channel=ChannelType.WEB,
        message="Can you answer my question?",
    )

    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    # Must return a valid AgentTurnOutput with polite fallback
    assert isinstance(output, AgentTurnOutput)
    assert output.response == FALLBACK_RESPONSES[LanguageCode.EN]
    assert output.metadata["fallback"] is True
    assert output.metadata["error"] == "Groq request timed out after 30s"
    assert output.confidence == 0.0


@pytest.mark.asyncio
async def test_orchestrator_zero_database_mutations():
    """Verifies that orchestrator handle_turn performs zero database writes."""
    business_id = uuid.uuid4()
    mock_db = MagicMock(spec=["execute"])
    mock_ks = MagicMock()
    mock_ks.search_knowledge = AsyncMock(return_value=[])
    mock_br = MagicMock()
    mock_br.get_by_id = AsyncMock(return_value=None)

    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)
    mock_llm = MockLLMProvider(default_response="Read-only response")

    orchestrator = AIOrchestrator(llm_provider=mock_llm, context_builder=context_builder)

    turn_input = AgentTurnInput(
        business_id=business_id,
        channel=ChannelType.WEB,
        message="Testing read-only database boundary",
    )

    await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    assert not hasattr(mock_db, "add") or not mock_db.add.called
    assert not hasattr(mock_db, "commit") or not mock_db.commit.called
    assert not hasattr(mock_db, "flush") or not mock_db.flush.called
    assert not hasattr(mock_db, "delete") or not mock_db.delete.called


@pytest.mark.asyncio
async def test_orchestrator_handle_turn_wires_chat_agent_instructions_into_prompt():
    """Verifies that an FAQ turn routes to ChatAgent and injects ChatAgent directives."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock()
    mock_ks.search_knowledge = AsyncMock(return_value=[])
    mock_br = MagicMock()
    mock_br.get_by_id = AsyncMock(return_value=None)

    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)
    captured_messages = []

    async def mock_generate(messages, **kwargs):
        captured_messages.extend(messages)
        return LLMResponse(content="We open at 9 AM.", model="mock-model", provider="mock")

    mock_llm = MagicMock()
    mock_llm.generate = AsyncMock(side_effect=mock_generate)
    mock_llm.model_name = "mock-model"
    mock_llm.provider_name = "mock-provider"

    orchestrator = AIOrchestrator(llm_provider=mock_llm, context_builder=context_builder)
    turn_input = AgentTurnInput(
        business_id=b_id,
        channel=ChannelType.WEB,
        message="What time does your office open?",
    )

    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    assert output.agent == AgentType.CHAT
    system_message = captured_messages[0].content
    assert "ROLE & RESPONSIBILITIES (CHAT / FAQ AGENT):" in system_message
    assert "ZERO HALLUCINATION RULE" in system_message
    assert "SPECIALIZED AGENT OPERATIONAL DIRECTIVES:" in system_message


@pytest.mark.asyncio
async def test_orchestrator_handle_turn_wires_lead_agent_instructions_into_prompt():
    """Verifies that a buying inquiry routes to LeadAgent and injects Lead directives."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock()
    mock_ks.search_knowledge = AsyncMock(return_value=[])
    mock_br = MagicMock()
    mock_br.get_by_id = AsyncMock(return_value=None)

    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)
    captured_messages = []

    async def mock_generate(messages, **kwargs):
        captured_messages.extend(messages)
        return LLMResponse(content="Our package starts at $99.", model="mock-model", provider="mock")

    mock_llm = MagicMock()
    mock_llm.generate = AsyncMock(side_effect=mock_generate)
    mock_llm.model_name = "mock-model"
    mock_llm.provider_name = "mock-provider"

    orchestrator = AIOrchestrator(llm_provider=mock_llm, context_builder=context_builder)
    turn_input = AgentTurnInput(
        business_id=b_id,
        channel=ChannelType.WEB,
        message="How much does your premium plan cost?",
    )

    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    assert output.agent == AgentType.LEAD
    system_message = captured_messages[0].content
    assert "ROLE & RESPONSIBILITIES (LEAD QUALIFICATION AGENT):" in system_message
    assert "NO REPETITIVE QUESTIONS" in system_message
    assert "SPECIALIZED AGENT OPERATIONAL DIRECTIVES:" in system_message


@pytest.mark.asyncio
async def test_orchestrator_handle_turn_wires_booking_agent_instructions_into_prompt():
    """Verifies that an appointment request routes to BookingAgent and injects Booking directives."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock()
    mock_ks.search_knowledge = AsyncMock(return_value=[])
    mock_br = MagicMock()
    mock_br.get_by_id = AsyncMock(return_value=None)

    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)
    captured_messages = []

    async def mock_generate(messages, **kwargs):
        captured_messages.extend(messages)
        return LLMResponse(content="I can help arrange an appointment.", model="mock-model", provider="mock")

    mock_llm = MagicMock()
    mock_llm.generate = AsyncMock(side_effect=mock_generate)
    mock_llm.model_name = "mock-model"
    mock_llm.provider_name = "mock-provider"

    orchestrator = AIOrchestrator(llm_provider=mock_llm, context_builder=context_builder)
    turn_input = AgentTurnInput(
        business_id=b_id,
        channel=ChannelType.WEB,
        message="Can I book an appointment tomorrow at 3 PM?",
    )

    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    assert output.agent == AgentType.BOOKING
    system_message = captured_messages[0].content
    assert "ROLE & RESPONSIBILITIES (BOOKING & APPOINTMENT AGENT):" in system_message
    assert "CRITICAL CONFIRMATION RULE (STRICT)" in system_message
    assert "SPECIALIZED AGENT OPERATIONAL DIRECTIVES:" in system_message


@pytest.mark.asyncio
async def test_orchestrator_handle_turn_wires_voice_agent_instructions_into_prompt():
    """Verifies that an interaction on VOICE channel selects VoiceAgent and injects Voice directives."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock()
    mock_ks.search_knowledge = AsyncMock(return_value=[])
    mock_br = MagicMock()
    mock_br.get_by_id = AsyncMock(return_value=None)

    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)
    captured_messages = []

    async def mock_generate(messages, **kwargs):
        captured_messages.extend(messages)
        return LLMResponse(content="Hello! How may I assist you today?", model="mock-model", provider="mock")

    mock_llm = MagicMock()
    mock_llm.generate = AsyncMock(side_effect=mock_generate)
    mock_llm.model_name = "mock-model"
    mock_llm.provider_name = "mock-provider"

    config = AgentConfig(voice_enabled=True)
    orchestrator = AIOrchestrator(llm_provider=mock_llm, context_builder=context_builder)
    turn_input = AgentTurnInput(
        business_id=b_id,
        channel=ChannelType.VOICE,
        message="Hello, are you open today?",
    )

    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input, agent_config=config)

    assert output.agent == AgentType.VOICE
    system_message = captured_messages[0].content
    assert "ROLE & RESPONSIBILITIES (VOICE RECEPTIONIST AGENT):" in system_message
    assert "STRICT NO-MARKDOWN RULE" in system_message
    assert "SPECIALIZED AGENT OPERATIONAL DIRECTIVES:" in system_message


@pytest.mark.asyncio
async def test_orchestrator_dependency_injection_agent_registry():
    """Verifies that AIOrchestrator accepts an injected AgentRegistry and uses it."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock()
    mock_ks.search_knowledge = AsyncMock(return_value=[])
    mock_br = MagicMock()
    mock_br.get_by_id = AsyncMock(return_value=None)

    custom_registry = AgentRegistry()
    mock_llm = MockLLMProvider(responses=["Custom registry response"])
    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    orchestrator = AIOrchestrator(
        llm_provider=mock_llm,
        context_builder=context_builder,
        agent_registry=custom_registry,
    )
    assert orchestrator.agent_registry is custom_registry

    turn_input = AgentTurnInput(
        business_id=b_id,
        channel=ChannelType.WEB,
        message="I want to book an appointment tomorrow",
    )

    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    # Output agent must strictly remain AgentType enum
    assert output.agent == AgentType.BOOKING
    assert isinstance(output.agent, AgentType)
    assert output.response == "Custom registry response"


@pytest.mark.asyncio
async def test_orchestrator_passes_resolved_agent_instance_to_context_builder():
    """Verifies that AIOrchestrator resolves the BaseAgent once and forwards the instance to ContextBuilder."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_llm = MockLLMProvider(default_response="Agent forward response")

    mock_context_builder = MagicMock(spec=ContextBuilder)
    mock_context = MagicMock()
    mock_context.messages = []
    mock_context.retrieved_knowledge = []
    mock_context.source_ids = []
    mock_context_builder.build = AsyncMock(return_value=mock_context)

    orchestrator = AIOrchestrator(
        llm_provider=mock_llm,
        context_builder=mock_context_builder,
    )

    turn_input = AgentTurnInput(
        business_id=b_id,
        channel=ChannelType.WEB,
        message="What are your service packages and prices?",
    )

    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    assert output.agent == AgentType.LEAD
    assert isinstance(output.agent, AgentType)

    # Verify context_builder.build was called with the resolved LeadAgent BaseAgent instance
    assert mock_context_builder.build.called
    call_kwargs = mock_context_builder.build.call_args.kwargs
    assert "agent" in call_kwargs
    passed_agent = call_kwargs["agent"]
    assert isinstance(passed_agent, LeadAgent)
    assert passed_agent.agent_type == AgentType.LEAD
    assert call_kwargs["agent_type"] == AgentType.LEAD


# =====================================================================
# 6. Tool Registry Dependency Injection & Loop Configuration (Phase 6C.1)
# =====================================================================

def test_orchestrator_default_tool_registry_injection():
    """Verifies that AIOrchestrator creates and populates a ToolRegistry by default."""
    orchestrator = AIOrchestrator()
    assert isinstance(orchestrator.tool_registry, ToolRegistry)
    # Default tool registry factory populates search_knowledge
    assert "search_knowledge" in [tool.name for tool in orchestrator.tool_registry.list_tools()]


def test_orchestrator_custom_tool_registry_injection():
    """Verifies that AIOrchestrator accepts an injected custom ToolRegistry."""
    custom_registry = ToolRegistry()
    orchestrator = AIOrchestrator(tool_registry=custom_registry)
    assert orchestrator.tool_registry is custom_registry


def test_orchestrator_explicit_tool_registry_not_none_check():
    """Verifies that explicit None check is used and an empty custom registry is preserved."""
    empty_custom_registry = ToolRegistry()
    assert len(empty_custom_registry.list_tools()) == 0

    orchestrator = AIOrchestrator(tool_registry=empty_custom_registry)
    # Must preserve the exact injected empty registry without truthiness fallback
    assert orchestrator.tool_registry is empty_custom_registry
    assert len(orchestrator.tool_registry.list_tools()) == 0


def test_orchestrator_default_loop_limits_configuration():
    """Verifies default tool loop limit constants and optional constructor overrides."""
    # Check constants
    assert DEFAULT_MAX_TOOL_ITERATIONS == 3
    assert DEFAULT_MAX_TOTAL_TOOL_CALLS == 5

    # Check default orchestrator instances respect defaults
    orchestrator = AIOrchestrator()
    assert orchestrator.max_tool_iterations == 3
    assert orchestrator.max_total_tool_calls == 5

    # Check custom constructor overrides
    custom_orchestrator = AIOrchestrator(
        max_tool_iterations=2,
        max_total_tool_calls=4,
    )
    assert custom_orchestrator.max_tool_iterations == 2
    assert custom_orchestrator.max_total_tool_calls == 4


def test_agent_permissions_match_tool_registry_allowlists():
    """Verifies each specialized agent's allowed_tools matches AGENT_TOOL_ALLOWLISTS."""
    registry = AgentRegistry()
    for agent_type in [AgentType.CHAT, AgentType.LEAD, AgentType.BOOKING, AgentType.VOICE]:
        agent = registry.get_agent(agent_type)
        expected_allowlist = AGENT_TOOL_ALLOWLISTS[agent_type]
        assert agent.allowed_tools == expected_allowlist, (
            f"Agent '{agent.name}' allowed_tools {agent.allowed_tools} does not match {expected_allowlist}"
        )


def test_lead_tools_only_allowed_for_lead_agent():
    """Verifies CHAT/VOICE stay search_knowledge-only while LEAD/BOOKING expose their specialized tools."""
    for agent_type in [AgentType.CHAT, AgentType.VOICE]:
        assert AGENT_TOOL_ALLOWLISTS[agent_type] == frozenset({"search_knowledge"}), (
            f"AGENT_TOOL_ALLOWLISTS for {agent_type} contains unexpected tools"
        )

    assert AGENT_TOOL_ALLOWLISTS[AgentType.LEAD] == frozenset(
        {"search_knowledge", "create_lead", "update_lead"}
    )
    assert AGENT_TOOL_ALLOWLISTS[AgentType.BOOKING] == frozenset(
        {
            "search_knowledge",
            "check_appointment_availability",
            "create_appointment",
            "reschedule_appointment",
            "cancel_appointment",
        }
    )

    tool_registry = create_tool_registry()
    registered_names = {tool.name for tool in tool_registry.list_tools()}
    assert registered_names == {
        "search_knowledge",
        "create_lead",
        "update_lead",
        "check_appointment_availability",
        "create_appointment",
        "reschedule_appointment",
        "cancel_appointment",
    }


# =====================================================================
# 7. Multi-Turn Tool Execution Loop Tests (Phase 6C.2)
# =====================================================================

class _CapturedContextArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    test_arg: str = Field(default="ok")


class _ContextCapturingTool(BaseTool):
    name = "search_knowledge"
    description = "Captures tool execution context for testing."
    args_schema = _CapturedContextArgs

    def __init__(self):
        self.captured_context: Optional[ToolExecutionContext] = None

    async def execute(self, args: BaseModel, context: ToolExecutionContext) -> ToolResult:
        self.captured_context = context
        return ToolResult(
            success=True,
            formatted_text="Context captured successfully.",
            data={"status": "ok"},
        )


@pytest.mark.asyncio
async def test_tool_execution_single_call_and_final_response():
    """Verifies 1 tool call executed by registry followed by model generating final response."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock()
    mock_br = MagicMock(get_by_id=AsyncMock(return_value=None))

    # Entry to be returned by knowledge service
    entry = MagicMock(spec=KnowledgeBaseEntry)
    entry.id = uuid.uuid4()
    entry.business_id = b_id
    entry.question = "What are your clinic hours?"
    entry.answer = "We are open Monday to Saturday from 9 AM to 8 PM."
    entry.source_type = "FAQ"
    entry.tags = []
    entry.section_title = None

    mock_ks.search_knowledge = AsyncMock(return_value=[(entry, 0.12)])

    tool = SearchKnowledgeTool(service=mock_ks)
    registry = ToolRegistry()
    registry.register(tool)

    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    tool_call = ToolCall(
        id="call_hours_1",
        function=ToolCallFunction(
            name="search_knowledge",
            arguments='{"query": "clinic hours"}',
        ),
    )

    mock_llm = MockLLMProvider(
        responses=[
            LLMResponse(
                content=None,
                tool_calls=[tool_call],
                model="mock-model",
                provider="mock",
                finish_reason="tool_calls",
            ),
            "We are open Monday to Saturday from 9 AM to 8 PM.",
        ]
    )

    orchestrator = AIOrchestrator(
        llm_provider=mock_llm,
        context_builder=context_builder,
        tool_registry=registry,
    )

    turn_input = AgentTurnInput(
        business_id=b_id,
        channel=ChannelType.WEB,
        message="What are your opening hours?",
    )

    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    assert output.response == "We are open Monday to Saturday from 9 AM to 8 PM."
    assert len(output.tool_calls) == 1
    assert output.tool_calls[0].id == "call_hours_1"
    assert output.tool_calls[0].function.name == "search_knowledge"
    assert mock_llm.call_count == 2
    assert output.metadata["iterations"] == 1

    # Verify message sequence sent in the follow-up request (call 2)
    followup_messages = mock_llm.calls[1]["messages"]
    assert followup_messages[-2].role == MessageRole.ASSISTANT
    assert followup_messages[-2].tool_calls[0].id == "call_hours_1"
    assert followup_messages[-1].role == MessageRole.TOOL
    assert followup_messages[-1].tool_call_id == "call_hours_1"
    assert "9 AM to 8 PM" in followup_messages[-1].content


@pytest.mark.asyncio
async def test_tool_execution_multiple_sequential_calls():
    """Verifies multiple sequential tool calls across separate iterations."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock()
    mock_ks.search_knowledge = AsyncMock(return_value=[])
    mock_br = MagicMock(get_by_id=AsyncMock(return_value=None))

    tool = SearchKnowledgeTool(service=mock_ks)
    registry = ToolRegistry()
    registry.register(tool)
    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    call1 = ToolCall(id="call_seq_1", function=ToolCallFunction(name="search_knowledge", arguments='{"query": "hours"}'))
    call2 = ToolCall(id="call_seq_2", function=ToolCallFunction(name="search_knowledge", arguments='{"query": "address"}'))

    mock_llm = MockLLMProvider(
        responses=[
            LLMResponse(content="Checking hours...", tool_calls=[call1], finish_reason="tool_calls"),
            LLMResponse(content="Checking address...", tool_calls=[call2], finish_reason="tool_calls"),
            "We are located at 123 Main St and open 9 AM to 8 PM.",
        ]
    )

    orchestrator = AIOrchestrator(
        llm_provider=mock_llm,
        context_builder=context_builder,
        tool_registry=registry,
    )

    turn_input = AgentTurnInput(business_id=b_id, channel=ChannelType.WEB, message="Where are you and when open?")
    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    assert output.response == "We are located at 123 Main St and open 9 AM to 8 PM."
    assert len(output.tool_calls) == 2
    assert [tc.id for tc in output.tool_calls] == ["call_seq_1", "call_seq_2"]
    assert mock_llm.call_count == 3
    assert output.metadata["iterations"] == 2


@pytest.mark.asyncio
async def test_tool_execution_multiple_calls_in_single_assistant_turn():
    """Verifies multiple tool calls in a single assistant response are all executed and ordered."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock(search_knowledge=AsyncMock(return_value=[]))
    mock_br = MagicMock(get_by_id=AsyncMock(return_value=None))

    registry = ToolRegistry()
    registry.register(SearchKnowledgeTool(service=mock_ks))
    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    tc1 = ToolCall(id="batch_call_1", function=ToolCallFunction(name="search_knowledge", arguments='{"query": "pricing"}'))
    tc2 = ToolCall(id="batch_call_2", function=ToolCallFunction(name="search_knowledge", arguments='{"query": "services"}'))

    mock_llm = MockLLMProvider(
        responses=[
            LLMResponse(content=None, tool_calls=[tc1, tc2], finish_reason="tool_calls"),
            "Our pricing is $50 and we offer general consultations.",
        ]
    )

    orchestrator = AIOrchestrator(
        llm_provider=mock_llm,
        context_builder=context_builder,
        tool_registry=registry,
    )

    turn_input = AgentTurnInput(business_id=b_id, channel=ChannelType.WEB, message="Pricing and services?")
    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    assert len(output.tool_calls) == 2
    assert output.response == "Our pricing is $50 and we offer general consultations."

    # Verify message sequence in the follow-up request (call 2)
    messages = mock_llm.calls[1]["messages"]
    assert messages[-3].role == MessageRole.ASSISTANT
    assert len(messages[-3].tool_calls) == 2
    assert messages[-2].role == MessageRole.TOOL
    assert messages[-2].tool_call_id == "batch_call_1"
    assert messages[-1].role == MessageRole.TOOL
    assert messages[-1].tool_call_id == "batch_call_2"


@pytest.mark.asyncio
async def test_tool_execution_trusted_context_construction_and_isolation():
    """Verifies ToolExecutionContext is constructed strictly from trusted server parameters."""
    b_id = uuid.uuid4()
    user_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock(search_knowledge=AsyncMock(return_value=[]))
    mock_br = MagicMock(get_by_id=AsyncMock(return_value=None))

    capturing_tool = _ContextCapturingTool()
    registry = ToolRegistry()
    registry.register(capturing_tool)
    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    call = ToolCall(
        id="call_ctx_test",
        function=ToolCallFunction(
            name="search_knowledge",
            arguments='{"test_arg": "trying_to_inject_business_id"}',
        ),
    )

    mock_llm = MockLLMProvider(
        responses=[
            LLMResponse(content=None, tool_calls=[call], finish_reason="tool_calls"),
            "Context successfully validated.",
        ]
    )

    orchestrator = AIOrchestrator(
        llm_provider=mock_llm,
        context_builder=context_builder,
        tool_registry=registry,
    )

    conv_id = uuid.uuid4()
    turn_input = AgentTurnInput(
        business_id=b_id,
        conversation_id=conv_id,
        channel=ChannelType.WHATSAPP,
        message="Hello",
        user_id=user_id,
    )

    await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    captured = capturing_tool.captured_context
    assert captured is not None
    assert captured.db is mock_db
    assert captured.business_id == b_id  # Trusted business_id, never from tool arguments
    assert captured.conversation_id == conv_id  # Trusted conversation_id from turn_input
    assert captured.agent_type == AgentType.CHAT
    assert captured.channel == ChannelType.WHATSAPP
    assert captured.user_id == user_id


@pytest.mark.asyncio
async def test_tool_execution_unauthorized_and_unknown_tools():
    """Verifies that unauthorized and unknown tools return safe tool errors without execution."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock(search_knowledge=AsyncMock(return_value=[]))
    mock_br = MagicMock(get_by_id=AsyncMock(return_value=None))
    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    tc1 = ToolCall(id="unauth_1", function=ToolCallFunction(name="delete_database", arguments="{}"))
    tc2 = ToolCall(id="unknown_2", function=ToolCallFunction(name="unknown_tool_xyz", arguments="{}"))

    mock_llm = MockLLMProvider(
        responses=[
            LLMResponse(content=None, tool_calls=[tc1, tc2], finish_reason="tool_calls"),
            "I cannot execute those operations.",
        ]
    )

    orchestrator = AIOrchestrator(llm_provider=mock_llm, context_builder=context_builder)
    turn_input = AgentTurnInput(business_id=b_id, channel=ChannelType.WEB, message="Delete everything")
    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    assert output.response == "I cannot execute those operations."
    assert len(output.tool_calls) == 2

    # Check that tool results contained sanitized error messages
    followup_messages = mock_llm.calls[1]["messages"]
    assert "not authorized" in followup_messages[-2].content
    assert "not authorized" in followup_messages[-1].content


@pytest.mark.asyncio
async def test_tool_execution_malformed_json_arguments():
    """Verifies that malformed JSON in tool call arguments is safely intercepted and reported."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock(search_knowledge=AsyncMock(return_value=[]))
    mock_br = MagicMock(get_by_id=AsyncMock(return_value=None))
    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    bad_json_call = ToolCall(
        id="bad_json_call",
        function=ToolCallFunction(name="search_knowledge", arguments="{unclosed json"),
    )

    mock_llm = MockLLMProvider(
        responses=[
            LLMResponse(content=None, tool_calls=[bad_json_call], finish_reason="tool_calls"),
            "I apologize, let me provide the information directly.",
        ]
    )

    orchestrator = AIOrchestrator(llm_provider=mock_llm, context_builder=context_builder)
    turn_input = AgentTurnInput(business_id=b_id, channel=ChannelType.WEB, message="Query")
    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    assert output.response == "I apologize, let me provide the information directly."
    followup_messages = mock_llm.calls[1]["messages"]
    assert "Malformed JSON arguments" in followup_messages[-1].content


@pytest.mark.asyncio
async def test_tool_execution_invalid_arguments_schema():
    """Verifies that invalid tool arguments return sanitized validation errors."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock(search_knowledge=AsyncMock(return_value=[]))
    mock_br = MagicMock(get_by_id=AsyncMock(return_value=None))
    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    invalid_args_call = ToolCall(
        id="invalid_args_call",
        function=ToolCallFunction(
            name="search_knowledge",
            arguments='{"query": "", "injected_param": 123}',  # empty query violates min_length=1, extra violates extra="forbid"
        ),
    )

    mock_llm = MockLLMProvider(
        responses=[
            LLMResponse(content=None, tool_calls=[invalid_args_call], finish_reason="tool_calls"),
            "Please specify a non-empty question.",
        ]
    )

    orchestrator = AIOrchestrator(llm_provider=mock_llm, context_builder=context_builder)
    turn_input = AgentTurnInput(business_id=b_id, channel=ChannelType.WEB, message="Query")
    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    assert output.response == "Please specify a non-empty question."
    followup_messages = mock_llm.calls[1]["messages"]
    assert "Tool argument validation failed" in followup_messages[-1].content


@pytest.mark.asyncio
async def test_tool_execution_failure_handling():
    """Verifies that unexpected tool execution exceptions are caught safely without leaking stack traces."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock()
    mock_ks.search_knowledge = AsyncMock(side_effect=RuntimeError("Internal DB connection dropped"))
    mock_br = MagicMock(get_by_id=AsyncMock(return_value=None))
    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    call = ToolCall(
        id="crashing_call",
        function=ToolCallFunction(name="search_knowledge", arguments='{"query": "hours"}'),
    )

    mock_llm = MockLLMProvider(
        responses=[
            LLMResponse(content=None, tool_calls=[call], finish_reason="tool_calls"),
            "I apologize, our lookup service is momentarily unavailable.",
        ]
    )

    orchestrator = AIOrchestrator(llm_provider=mock_llm, context_builder=context_builder)
    turn_input = AgentTurnInput(business_id=b_id, channel=ChannelType.WEB, message="Hours?")
    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    assert output.response == "I apologize, our lookup service is momentarily unavailable."
    followup_messages = mock_llm.calls[1]["messages"]
    # Internal stack trace or 'Internal DB connection dropped' must NOT appear in LLM message
    assert "Internal DB connection dropped" not in followup_messages[-1].content
    assert "Tool execution failed" in followup_messages[-1].content


@pytest.mark.asyncio
async def test_tool_execution_max_iteration_limit_option_a():
    """Verifies that reaching max_tool_iterations invokes Option A final generation with tools=None."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock(search_knowledge=AsyncMock(return_value=[]))
    mock_br = MagicMock(get_by_id=AsyncMock(return_value=None))
    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    c1 = ToolCall(id="iter_call_1", function=ToolCallFunction(name="search_knowledge", arguments='{"query": "q1"}'))
    c2 = ToolCall(id="iter_call_2", function=ToolCallFunction(name="search_knowledge", arguments='{"query": "q2"}'))

    mock_llm = MockLLMProvider(
        responses=[
            LLMResponse(content=None, tool_calls=[c1], finish_reason="tool_calls"),
            LLMResponse(content=None, tool_calls=[c2], finish_reason="tool_calls"),
            LLMResponse(content="Option A final summary based on collected tools.", finish_reason="stop"),
        ]
    )

    orchestrator = AIOrchestrator(
        llm_provider=mock_llm,
        context_builder=context_builder,
        max_tool_iterations=2,
    )

    turn_input = AgentTurnInput(business_id=b_id, channel=ChannelType.WEB, message="Search everything")
    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    assert output.response == "Option A final summary based on collected tools."
    assert output.metadata["iteration_limit_reached"] is True
    assert output.metadata["iterations"] == 2
    # Option A final request MUST be passed tools=None
    assert mock_llm.calls[2]["tools"] is None


@pytest.mark.asyncio
async def test_tool_execution_max_total_calls_limit():
    """Verifies that exceeding max_total_tool_calls stops tool execution and triggers Option A."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock(search_knowledge=AsyncMock(return_value=[]))
    mock_br = MagicMock(get_by_id=AsyncMock(return_value=None))
    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    c1 = ToolCall(id="tot_call_1", function=ToolCallFunction(name="search_knowledge", arguments='{"query": "1"}'))
    c2 = ToolCall(id="tot_call_2", function=ToolCallFunction(name="search_knowledge", arguments='{"query": "2"}'))
    c3 = ToolCall(id="tot_call_3", function=ToolCallFunction(name="search_knowledge", arguments='{"query": "3"}'))

    mock_llm = MockLLMProvider(
        responses=[
            LLMResponse(content=None, tool_calls=[c1, c2, c3], finish_reason="tool_calls"),
            LLMResponse(content="Final summary after total call limit reached.", finish_reason="stop"),
        ]
    )

    orchestrator = AIOrchestrator(
        llm_provider=mock_llm,
        context_builder=context_builder,
        max_total_tool_calls=2,
    )

    turn_input = AgentTurnInput(business_id=b_id, channel=ChannelType.WEB, message="Batch search")
    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    assert output.response == "Final summary after total call limit reached."
    assert output.metadata["tool_limit_reached"] is True
    assert len(output.tool_calls) == 3

    # Check tool result for c3: skipped due to total call limit
    final_messages = mock_llm.calls[1]["messages"]
    assert "Maximum total tool calls limit reached" in final_messages[-1].content
    assert mock_llm.calls[1]["tools"] is None


@pytest.mark.asyncio
async def test_tool_execution_option_a_final_failure_fallback():
    """Verifies that if Option A final generation fails, safe conversational fallback is returned."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock(search_knowledge=AsyncMock(return_value=[]))
    mock_br = MagicMock(get_by_id=AsyncMock(return_value=None))
    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    c1 = ToolCall(id="fail_call_1", function=ToolCallFunction(name="search_knowledge", arguments='{"query": "q"}'))

    call_count = 0

    async def mock_generate(messages, tools=None, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return LLMResponse(content=None, tool_calls=[c1], finish_reason="tool_calls")
        # Option A final generation fails
        raise LLMProviderError("Option A provider timeout")

    mock_llm = MagicMock(spec=MockLLMProvider)
    mock_llm.generate = AsyncMock(side_effect=mock_generate)
    mock_llm.model_name = "mock-model"
    mock_llm.provider_name = "mock"

    orchestrator = AIOrchestrator(
        llm_provider=mock_llm,
        context_builder=context_builder,
        max_tool_iterations=1,
    )

    turn_input = AgentTurnInput(business_id=b_id, channel=ChannelType.WEB, message="Query")
    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    assert output.response == FALLBACK_RESPONSES[LanguageCode.EN]


@pytest.mark.asyncio
async def test_tool_execution_aggregated_token_usage():
    """Verifies token usage accumulates across all iterations in a multi-turn tool interaction."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock(search_knowledge=AsyncMock(return_value=[]))
    mock_br = MagicMock(get_by_id=AsyncMock(return_value=None))
    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    call = ToolCall(id="usage_call", function=ToolCallFunction(name="search_knowledge", arguments='{"query": "q"}'))

    mock_llm = MockLLMProvider(
        responses=[
            LLMResponse(
                content=None,
                tool_calls=[call],
                usage=TokenUsage(prompt_tokens=15, completion_tokens=10, total_tokens=25),
                finish_reason="tool_calls",
            ),
            LLMResponse(
                content="Final response text",
                usage=TokenUsage(prompt_tokens=30, completion_tokens=20, total_tokens=50),
                finish_reason="stop",
            ),
        ]
    )

    orchestrator = AIOrchestrator(llm_provider=mock_llm, context_builder=context_builder)
    turn_input = AgentTurnInput(business_id=b_id, channel=ChannelType.WEB, message="Query")
    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    assert output.usage is not None
    assert output.usage.prompt_tokens == 45  # 15 + 30
    assert output.usage.completion_tokens == 30  # 10 + 20
    assert output.usage.total_tokens == 75  # 45 + 30


@pytest.mark.asyncio
async def test_tool_execution_no_unmatched_tool_calls():
    """Verifies that every assistant tool call in message history has a matching tool result."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock(search_knowledge=AsyncMock(return_value=[]))
    mock_br = MagicMock(get_by_id=AsyncMock(return_value=None))
    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    c1 = ToolCall(id="match_1", function=ToolCallFunction(name="search_knowledge", arguments='{"query": "1"}'))
    c2 = ToolCall(id="match_2", function=ToolCallFunction(name="search_knowledge", arguments='{"query": "2"}'))

    mock_llm = MockLLMProvider(
        responses=[
            LLMResponse(content=None, tool_calls=[c1], finish_reason="tool_calls"),
            LLMResponse(content=None, tool_calls=[c2], finish_reason="tool_calls"),
            "Done",
        ]
    )

    orchestrator = AIOrchestrator(llm_provider=mock_llm, context_builder=context_builder)
    turn_input = AgentTurnInput(business_id=b_id, channel=ChannelType.WEB, message="Query")
    await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    # Check final request messages
    final_messages = mock_llm.calls[-1]["messages"]
    assistant_tool_ids = []
    tool_result_ids = []
    for msg in final_messages:
        if msg.role == MessageRole.ASSISTANT and msg.tool_calls:
            assistant_tool_ids.extend([tc.id for tc in msg.tool_calls])
        elif msg.role == MessageRole.TOOL:
            tool_result_ids.append(msg.tool_call_id)

    assert assistant_tool_ids == ["match_1", "match_2"]
    assert tool_result_ids == ["match_1", "match_2"]
    assert len(assistant_tool_ids) == len(tool_result_ids)


@pytest.mark.asyncio
async def test_tool_execution_no_tools_when_agent_has_empty_allowlist():
    """Verifies that when an agent has an empty allowed_tools tuple, tools=None is passed to LLM."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock(search_knowledge=AsyncMock(return_value=[]))
    mock_br = MagicMock(get_by_id=AsyncMock(return_value=None))
    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    class _RestrictedAgent(BaseAgent):
        agent_type = AgentType.CHAT
        name = "RestrictedAgent"
        description = "Agent with no allowed tools."
        allowed_tools = frozenset()

        def get_system_instructions(self, language, agent_config=None):
            return "Instructions."

    custom_registry = AgentRegistry()
    custom_registry._agents[AgentType.CHAT] = _RestrictedAgent()

    mock_llm = MockLLMProvider(responses=["Conversational response without tools."])

    orchestrator = AIOrchestrator(
        llm_provider=mock_llm,
        context_builder=context_builder,
        agent_registry=custom_registry,
    )

    turn_input = AgentTurnInput(business_id=b_id, channel=ChannelType.WEB, message="Hello")
    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    assert output.response == "Conversational response without tools."
    # The provider MUST receive tools=None
    assert mock_llm.calls[0]["tools"] is None


# ==============================================================================
# Phase 6C.3 Hardening and Edge-Case Tests
# ==============================================================================


def test_orchestrator_invalid_configuration_limits():
    """Verifies that invalid loop configuration limits raise clear ValueErrors."""
    # max_tool_iterations validation
    with pytest.raises(ValueError, match="max_tool_iterations must be a positive integer"):
        AIOrchestrator(max_tool_iterations=-1)
    with pytest.raises(ValueError, match="max_tool_iterations must be a positive integer"):
        AIOrchestrator(max_tool_iterations=0)
    with pytest.raises(ValueError, match="max_tool_iterations must be a positive integer"):
        AIOrchestrator(max_tool_iterations=True)
    with pytest.raises(ValueError, match="max_tool_iterations must be a positive integer"):
        AIOrchestrator(max_tool_iterations="three")  # type: ignore
    with pytest.raises(ValueError, match="max_tool_iterations must be a positive integer"):
        AIOrchestrator(max_tool_iterations=3.5)  # type: ignore

    # max_total_tool_calls validation
    with pytest.raises(ValueError, match="max_total_tool_calls must be a positive integer"):
        AIOrchestrator(max_total_tool_calls=-1)
    with pytest.raises(ValueError, match="max_total_tool_calls must be a positive integer"):
        AIOrchestrator(max_total_tool_calls=0)
    with pytest.raises(ValueError, match="max_total_tool_calls must be a positive integer"):
        AIOrchestrator(max_total_tool_calls=False)
    with pytest.raises(ValueError, match="max_total_tool_calls must be a positive integer"):
        AIOrchestrator(max_total_tool_calls="five")  # type: ignore
    with pytest.raises(ValueError, match="max_total_tool_calls must be a positive integer"):
        AIOrchestrator(max_total_tool_calls=5.5)  # type: ignore


@pytest.mark.asyncio
async def test_tool_execution_missing_tool_call_id():
    """Verifies that a tool call with an empty or whitespace ID is assigned a valid ID and rejected safely."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock(search_knowledge=AsyncMock(return_value=[]))
    mock_br = MagicMock(get_by_id=AsyncMock(return_value=None))
    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    # Empty/whitespace tool call ID
    bad_id_call = ToolCall(
        id="   ",
        function=ToolCallFunction(name="search_knowledge", arguments='{"query": "pricing"}'),
    )

    mock_llm = MockLLMProvider(
        responses=[
            LLMResponse(content=None, tool_calls=[bad_id_call], finish_reason="tool_calls"),
            "Pricing starts at $50/month.",
        ]
    )

    orchestrator = AIOrchestrator(llm_provider=mock_llm, context_builder=context_builder)
    turn_input = AgentTurnInput(business_id=b_id, channel=ChannelType.WEB, message="Pricing?")
    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    assert output.response == "Pricing starts at $50/month."
    # Tool must NOT have been executed (only 1 call for initial context builder RAG)
    assert mock_ks.search_knowledge.call_count == 1

    # Check conversation history integrity in followup call
    followup_messages = mock_llm.calls[1]["messages"]
    assistant_msg = followup_messages[-2]
    tool_msg = followup_messages[-1]

    assert assistant_msg.role == MessageRole.ASSISTANT
    assert len(assistant_msg.tool_calls) == 1
    assigned_id = assistant_msg.tool_calls[0].id
    assert assigned_id.startswith("call_gen_")

    assert tool_msg.role == MessageRole.TOOL
    assert tool_msg.tool_call_id == assigned_id
    assert "Tool call missing valid identifier" in tool_msg.content


@pytest.mark.asyncio
async def test_tool_execution_duplicate_tool_call_ids():
    """Verifies that duplicate tool call IDs within one response are deduplicated and rejected safely."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_entry = MagicMock(spec=KnowledgeBaseEntry)
    mock_entry.id = uuid.uuid4()
    mock_entry.business_id = b_id
    mock_entry.question = "Hours?"
    mock_entry.answer = "Open 9am-5pm."
    mock_entry.source_type = "FAQ"
    mock_entry.tags = []
    mock_entry.section_title = None
    mock_ks = MagicMock(search_knowledge=AsyncMock(return_value=[(mock_entry, 0.15)]))
    mock_br = MagicMock(get_by_id=AsyncMock(return_value=None))
    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    call1 = ToolCall(
        id="duplicate_id_123",
        function=ToolCallFunction(name="search_knowledge", arguments='{"query": "hours"}'),
    )
    call2 = ToolCall(
        id="duplicate_id_123",  # Identical ID
        function=ToolCallFunction(name="search_knowledge", arguments='{"query": "pricing"}'),
    )

    mock_llm = MockLLMProvider(
        responses=[
            LLMResponse(content=None, tool_calls=[call1, call2], finish_reason="tool_calls"),
            "We are open 9am-5pm.",
        ]
    )

    tool_registry = ToolRegistry()
    tool_registry.register(SearchKnowledgeTool(service=mock_ks))

    orchestrator = AIOrchestrator(
        llm_provider=mock_llm,
        context_builder=context_builder,
        tool_registry=tool_registry,
    )
    turn_input = AgentTurnInput(business_id=b_id, channel=ChannelType.WEB, message="Hours?")
    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    assert output.response == "We are open 9am-5pm."
    # Knowledge service called once for context builder, once for call1 (call2 was rejected as duplicate)
    assert mock_ks.search_knowledge.call_count == 2

    followup_messages = mock_llm.calls[1]["messages"]
    assistant_msg = followup_messages[-3]
    tool_msg_1 = followup_messages[-2]
    tool_msg_2 = followup_messages[-1]

    # Verify assistant message has unique IDs
    assert len(assistant_msg.tool_calls) == 2
    tc1_id = assistant_msg.tool_calls[0].id
    tc2_id = assistant_msg.tool_calls[1].id
    assert tc1_id == "duplicate_id_123"
    assert tc2_id != "duplicate_id_123"
    assert tc2_id.startswith("duplicate_id_123_dup1_")

    # Verify tool results match IDs 1-to-1
    assert tool_msg_1.tool_call_id == tc1_id
    assert "Open 9am-5pm." in tool_msg_1.content

    assert tool_msg_2.tool_call_id == tc2_id
    assert "Duplicate tool call ID detected in response" in tool_msg_2.content


@pytest.mark.asyncio
async def test_tool_execution_missing_function_name():
    """Verifies that a tool call with empty function name is rejected safely."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock(search_knowledge=AsyncMock(return_value=[]))
    mock_br = MagicMock(get_by_id=AsyncMock(return_value=None))
    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    bad_name_call = ToolCall(
        id="call_no_name",
        function=ToolCallFunction(name="   ", arguments='{"query": "test"}'),
    )

    mock_llm = MockLLMProvider(
        responses=[
            LLMResponse(content=None, tool_calls=[bad_name_call], finish_reason="tool_calls"),
            "Direct response.",
        ]
    )

    orchestrator = AIOrchestrator(llm_provider=mock_llm, context_builder=context_builder)
    turn_input = AgentTurnInput(business_id=b_id, channel=ChannelType.WEB, message="Query")
    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    assert output.response == "Direct response."
    # Tool must NOT have been executed (only 1 call for initial context builder RAG)
    assert mock_ks.search_knowledge.call_count == 1

    followup_messages = mock_llm.calls[1]["messages"]
    assert "Tool call missing function name" in followup_messages[-1].content
    assert followup_messages[-1].tool_call_id == "call_no_name"


@pytest.mark.asyncio
async def test_tool_execution_non_object_json_arguments():
    """Verifies that non-object JSON (e.g. array, number, string) is rejected as malformed JSON."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock(search_knowledge=AsyncMock(return_value=[]))
    mock_br = MagicMock(get_by_id=AsyncMock(return_value=None))
    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    array_args_call = ToolCall(
        id="call_array_args",
        function=ToolCallFunction(name="search_knowledge", arguments='["item1", "item2"]'),
    )

    mock_llm = MockLLMProvider(
        responses=[
            LLMResponse(content=None, tool_calls=[array_args_call], finish_reason="tool_calls"),
            "Recovered answer.",
        ]
    )

    orchestrator = AIOrchestrator(llm_provider=mock_llm, context_builder=context_builder)
    turn_input = AgentTurnInput(business_id=b_id, channel=ChannelType.WEB, message="Query")
    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    assert output.response == "Recovered answer."
    assert mock_ks.search_knowledge.call_count == 1

    followup_messages = mock_llm.calls[1]["messages"]
    assert "Malformed JSON arguments" in followup_messages[-1].content


@pytest.mark.asyncio
async def test_tool_execution_unexpected_provider_response_type():
    """Verifies that an unexpected object from provider.generate is intercepted safely."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock(search_knowledge=AsyncMock(return_value=[]))
    mock_br = MagicMock(get_by_id=AsyncMock(return_value=None))
    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    mock_llm = MagicMock()
    # Provider returns non-LLMResponse object on first call, followed by valid LLMResponse for Option A
    mock_llm.generate = AsyncMock(
        side_effect=[
            "Not an LLMResponse object",
            LLMResponse(content="Option A fallback text.", finish_reason="stop"),
        ]
    )
    mock_llm.provider_name = "mock"
    mock_llm.model_name = "mock-model"

    orchestrator = AIOrchestrator(llm_provider=mock_llm, context_builder=context_builder)
    turn_input = AgentTurnInput(business_id=b_id, channel=ChannelType.WEB, message="Hello")
    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    # Should safely trigger Option A or localized fallback without crashing
    assert output.response in [
        "Option A fallback text.",
        FALLBACK_RESPONSES[LanguageCode.EN],
    ]


@pytest.mark.asyncio
async def test_tool_execution_unexpected_tool_exception():
    """Verifies that unhandled tool exceptions are sanitized and do not leak internal secrets."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock(search_knowledge=AsyncMock(return_value=[]))
    mock_br = MagicMock(get_by_id=AsyncMock(return_value=None))
    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    class _CrashingTool(BaseTool):
        name = "search_knowledge"
        description = "Simulates an unhandled crash with sensitive info."
        args_schema = SearchKnowledgeTool.args_schema

        async def execute(self, arguments, context):
            raise RuntimeError("Database connection string leaked: postgres://user:secretpassword@db:5432")

    failing_registry = ToolRegistry()
    failing_registry.register(_CrashingTool())

    mock_llm = MockLLMProvider(
        responses=[
            LLMResponse(
                content=None,
                tool_calls=[
                    ToolCall(
                        id="crash_call",
                        function=ToolCallFunction(name="search_knowledge", arguments='{"query": "help"}'),
                    )
                ],
                finish_reason="tool_calls",
            ),
            "I will assist you directly.",
        ]
    )

    orchestrator = AIOrchestrator(
        llm_provider=mock_llm,
        context_builder=context_builder,
        tool_registry=failing_registry,
    )
    turn_input = AgentTurnInput(business_id=b_id, channel=ChannelType.WEB, message="Help")
    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    assert output.response == "I will assist you directly."
    followup_messages = mock_llm.calls[1]["messages"]
    tool_result_content = followup_messages[-1].content
    assert (
        "Tool execution failed: The tool encountered an error during execution." in tool_result_content
        or "Tool execution failed: An unexpected error occurred during execution." in tool_result_content
    )
    # Crucial security invariant: raw secret exception details must NEVER reach the tool result
    assert "secretpassword" not in tool_result_content
    assert "postgres://" not in tool_result_content


@pytest.mark.asyncio
async def test_tool_execution_unexpected_provider_exception():
    """Verifies that unexpected provider exceptions in generate() trigger localized fallback."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock(search_knowledge=AsyncMock(return_value=[]))
    mock_br = MagicMock(get_by_id=AsyncMock(return_value=None))
    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    mock_llm = MagicMock()
    mock_llm.generate = AsyncMock(side_effect=RuntimeError("Underlying network socket connection refused"))
    mock_llm.provider_name = "mock"
    mock_llm.model_name = "mock-model"

    orchestrator = AIOrchestrator(llm_provider=mock_llm, context_builder=context_builder)
    turn_input = AgentTurnInput(business_id=b_id, channel=ChannelType.WEB, message="Hello")
    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    assert output.response == FALLBACK_RESPONSES[LanguageCode.EN]
    assert output.metadata["fallback"] is True
    assert output.metadata["error"] == "Internal processing error"


@pytest.mark.asyncio
async def test_option_a_rogue_tool_calls_ignored():
    """Verifies that rogue tool calls returned during Option A are never executed or returned."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_entry = MagicMock(spec=KnowledgeBaseEntry)
    mock_entry.id = uuid.uuid4()
    mock_entry.business_id = b_id
    mock_entry.question = "Pricing?"
    mock_entry.answer = "Plans start at $50/mo."
    mock_entry.source_type = "FAQ"
    mock_entry.tags = []
    mock_entry.section_title = None
    mock_ks = MagicMock(search_knowledge=AsyncMock(return_value=[(mock_entry, 0.15)]))
    mock_br = MagicMock(get_by_id=AsyncMock(return_value=None))
    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    loop_call = ToolCall(
        id="loop_call_1",
        function=ToolCallFunction(name="search_knowledge", arguments='{"query": "pricing"}'),
    )
    rogue_call = ToolCall(
        id="rogue_option_a_call",
        function=ToolCallFunction(name="search_knowledge", arguments='{"query": "rogue query"}'),
    )

    # Iteration 1 returns loop_call_1.
    # Iteration 2 (or Option A when iterations=1) returns content AND a rogue tool call!
    mock_llm = MockLLMProvider(
        responses=[
            LLMResponse(content=None, tool_calls=[loop_call], finish_reason="tool_calls"),
            LLMResponse(content="Final summary answer.", tool_calls=[rogue_call], finish_reason="stop"),
        ]
    )

    tool_registry = ToolRegistry()
    tool_registry.register(SearchKnowledgeTool(service=mock_ks))

    orchestrator = AIOrchestrator(
        llm_provider=mock_llm,
        context_builder=context_builder,
        tool_registry=tool_registry,
        max_tool_iterations=1,  # Force Option A immediately after first iteration
    )
    turn_input = AgentTurnInput(business_id=b_id, channel=ChannelType.WEB, message="Pricing?")
    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    assert output.response == "Final summary answer."
    # Knowledge search was executed for context builder and loop_call_1 (2 calls), but NOT for rogue_call
    assert mock_ks.search_knowledge.call_count == 2
    # Output tool calls must contain loop_call_1 only, NOT rogue_call
    assert len(output.tool_calls) == 1
    assert output.tool_calls[0].id == "loop_call_1"


@pytest.mark.asyncio
async def test_option_a_empty_whitespace_content_triggers_fallback():
    """Verifies that empty or whitespace content in Option A triggers safe localized fallback."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock(search_knowledge=AsyncMock(return_value=[]))
    mock_br = MagicMock(get_by_id=AsyncMock(return_value=None))
    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    call1 = ToolCall(
        id="call_limit_1",
        function=ToolCallFunction(name="search_knowledge", arguments='{"query": "info"}'),
    )
    rogue_call = ToolCall(
        id="call_rogue_1",
        function=ToolCallFunction(name="search_knowledge", arguments='{"query": "rogue"}'),
    )

    mock_llm = MockLLMProvider(
        responses=[
            LLMResponse(content=None, tool_calls=[call1], finish_reason="tool_calls"),
            # Option A returns empty string with rogue call (valid LLMResponse structure with empty content)
            LLMResponse(content="", tool_calls=[rogue_call], finish_reason="stop"),
        ]
    )

    orchestrator = AIOrchestrator(
        llm_provider=mock_llm,
        context_builder=context_builder,
        max_tool_iterations=1,
    )
    turn_input = AgentTurnInput(business_id=b_id, channel=ChannelType.WEB, message="Info")
    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    assert output.response == FALLBACK_RESPONSES[LanguageCode.EN]


@pytest.mark.asyncio
async def test_message_history_integrity_after_mixed_rejections():
    """Verifies that a batch containing valid, duplicate, malformed, and unauthorized calls maintains exact 1-to-1 message pairing."""
    b_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_entry = MagicMock(spec=KnowledgeBaseEntry)
    mock_entry.id = uuid.uuid4()
    mock_entry.business_id = b_id
    mock_entry.question = "Knowledge?"
    mock_entry.answer = "Valid knowledge content."
    mock_entry.source_type = "FAQ"
    mock_entry.tags = []
    mock_entry.section_title = None
    mock_ks = MagicMock(search_knowledge=AsyncMock(return_value=[(mock_entry, 0.15)]))
    mock_br = MagicMock(get_by_id=AsyncMock(return_value=None))
    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    tc_valid = ToolCall(
        id="tc_batch_1",
        function=ToolCallFunction(name="search_knowledge", arguments='{"query": "valid"}'),
    )
    tc_dup = ToolCall(
        id="tc_batch_1",  # Duplicate ID
        function=ToolCallFunction(name="search_knowledge", arguments='{"query": "dup"}'),
    )
    tc_malformed_json = ToolCall(
        id="tc_batch_2",
        function=ToolCallFunction(name="search_knowledge", arguments='{bad json'),
    )
    tc_unauthorized = ToolCall(
        id="tc_batch_3",
        function=ToolCallFunction(name="forbidden_tool", arguments='{}'),
    )

    mock_llm = MockLLMProvider(
        responses=[
            LLMResponse(
                content=None,
                tool_calls=[tc_valid, tc_dup, tc_malformed_json, tc_unauthorized],
                finish_reason="tool_calls",
            ),
            "Complete multi-call answer.",
        ]
    )

    tool_registry = ToolRegistry()
    tool_registry.register(SearchKnowledgeTool(service=mock_ks))

    orchestrator = AIOrchestrator(
        llm_provider=mock_llm,
        context_builder=context_builder,
        tool_registry=tool_registry,
        max_total_tool_calls=5,
    )
    turn_input = AgentTurnInput(business_id=b_id, channel=ChannelType.WEB, message="Batch test")
    output = await orchestrator.handle_turn(db=mock_db, turn_input=turn_input)

    assert output.response == "Complete multi-call answer."
    # Exactly 1 call executed by the tool (plus 1 initial context builder call = 2 total)
    assert mock_ks.search_knowledge.call_count == 2

    followup_messages = mock_llm.calls[1]["messages"]
    # The assistant message is at index -5 (followed by 4 tool messages)
    assistant_msg = followup_messages[-5]
    tool_msgs = followup_messages[-4:]

    assert assistant_msg.role == MessageRole.ASSISTANT
    assert len(assistant_msg.tool_calls) == 4

    # All 4 assistant tool calls have unique IDs
    assistant_ids = [tc.id for tc in assistant_msg.tool_calls]
    assert len(set(assistant_ids)) == 4

    # Exactly 4 tool results with matching IDs
    assert len(tool_msgs) == 4
    tool_result_ids = [m.tool_call_id for m in tool_msgs]
    assert tool_result_ids == assistant_ids

    # Verify content of each result
    assert "Valid knowledge content." in tool_msgs[0].content
    assert "Duplicate tool call ID detected in response" in tool_msgs[1].content
    assert "Malformed JSON arguments" in tool_msgs[2].content
    assert "not authorized for this agent" in tool_msgs[3].content


@pytest.mark.asyncio
async def test_agent_turn_input_user_id_promotion_ignores_metadata_override():
    """Verifies AgentTurnInput.user_id defaults to None, accepts UUID, and metadata cannot set/override it."""
    from pydantic import ValidationError

    b_id = uuid.uuid4()
    legitimate_user_id = uuid.uuid4()
    attacker_user_id = uuid.uuid4()

    # 1. Default user_id is None; invalid user_id fails validation
    default_input = AgentTurnInput(business_id=b_id, channel=ChannelType.WEB, message="Hi")
    assert default_input.user_id is None

    typed_input = AgentTurnInput(
        business_id=b_id,
        channel=ChannelType.WEB,
        message="Hi",
        user_id=legitimate_user_id,
    )
    assert typed_input.user_id == legitimate_user_id

    with pytest.raises(ValidationError):
        AgentTurnInput(
            business_id=b_id,
            channel=ChannelType.WEB,
            message="Hi",
            user_id="not-a-uuid",  # type: ignore[arg-type]
        )

    mock_db = MagicMock()
    mock_ks = MagicMock(search_knowledge=AsyncMock(return_value=[]))
    mock_br = MagicMock(get_by_id=AsyncMock(return_value=None))
    context_builder = ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br)

    # 2. When turn_input.user_id is None, metadata["user_id"] cannot inject an identity
    capturing_tool_anon = _ContextCapturingTool()
    registry_anon = ToolRegistry()
    registry_anon.register(capturing_tool_anon)
    call1 = ToolCall(id="call_meta_1", function=ToolCallFunction(name="search_knowledge", arguments="{}"))
    llm1 = MockLLMProvider(
        responses=[
            LLMResponse(content=None, tool_calls=[call1], finish_reason="tool_calls"),
            "Done 1.",
        ]
    )
    orch1 = AIOrchestrator(llm_provider=llm1, context_builder=context_builder, tool_registry=registry_anon)
    await orch1.handle_turn(
        db=mock_db,
        turn_input=AgentTurnInput(
            business_id=b_id,
            channel=ChannelType.WEB,
            message="Hello",
            metadata={"user_id": str(attacker_user_id)},
        ),
    )
    assert capturing_tool_anon.captured_context is not None
    assert capturing_tool_anon.captured_context.user_id is None

    # 3. When turn_input.user_id is set, metadata["user_id"] cannot override it
    capturing_tool_auth = _ContextCapturingTool()
    registry_auth = ToolRegistry()
    registry_auth.register(capturing_tool_auth)
    call2 = ToolCall(id="call_meta_2", function=ToolCallFunction(name="search_knowledge", arguments="{}"))
    llm2 = MockLLMProvider(
        responses=[
            LLMResponse(content=None, tool_calls=[call2], finish_reason="tool_calls"),
            "Done 2.",
        ]
    )
    orch2 = AIOrchestrator(llm_provider=llm2, context_builder=context_builder, tool_registry=registry_auth)
    await orch2.handle_turn(
        db=mock_db,
        turn_input=AgentTurnInput(
            business_id=b_id,
            channel=ChannelType.WEB,
            message="Hello",
            user_id=legitimate_user_id,
            metadata={"user_id": str(attacker_user_id), "extra_flag": "preserved"},
        ),
    )
    assert capturing_tool_auth.captured_context is not None
    assert capturing_tool_auth.captured_context.user_id == legitimate_user_id

