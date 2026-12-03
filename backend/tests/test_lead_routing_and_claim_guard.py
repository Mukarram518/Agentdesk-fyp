"""Focused tests for lead follow-up routing and unconfirmed action-claim safeguards."""

import json
import uuid
from typing import Optional
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import BaseModel

from app.agents.chat import ChatAgent
from app.orchestrator.context import ContextBuilder
from app.orchestrator.prompts import SECURITY_GUARDRAILS
from app.orchestrator.routing import detect_intent, resolve_agent, select_agent
from app.orchestrator.schemas import (
    AgentConfig,
    AgentTurnInput,
    AgentType,
    ChannelType,
    IntentType,
    LanguageCode,
)
from app.orchestrator.service import (
    AIOrchestrator,
    UNCONFIRMED_LEAD_DISABLED_RESPONSES,
    UNCONFIRMED_LEAD_FAILED_RESPONSES,
    _contains_unconfirmed_lead_action_claim,
)
from app.providers.llm import LLMResponse, MockLLMProvider, ToolCall, ToolCallFunction
from app.tools import BaseTool, ToolExecutionContext, ToolRegistry, ToolResult, create_tool_registry


# =====================================================================
# 1. Lead Follow-Up Intent Routing Tests
# =====================================================================


@pytest.mark.parametrize(
    "message",
    [
        "Please contact me",
        "Reach out to me",
        "Forward my email",
        "Call me",
        "I'm interested in purchasing",
        "Yes, please have the Zain Book Shop team contact me at ahmed@example.com.",
        "Can someone call me back about the 1st year CS books?",
        "Please pass along my phone number to your staff",
        "Barah-e-karam mujhe call karein",
        "براہ کرم مجھ سے رابطہ کریں",
    ],
)
def test_explicit_contact_and_callback_phrases_detect_lead_intent(message: str):
    """Explicit contact, callback, forwarding, and purchasing phrases route to IntentType.LEAD."""
    assert detect_intent(message) == IntentType.LEAD


def test_non_lead_intents_remain_preserved():
    """Preserves appointment scheduling, FAQs, and explicit knowledge-search priority."""
    assert detect_intent("I want to book a call for tomorrow at 3 PM") == IntentType.APPOINTMENT
    assert detect_intent("What are your office timings?") == IntentType.FAQ
    assert detect_intent("Use search_knowledge first: please contact me") == IntentType.FAQ


@pytest.mark.parametrize(
    "message",
    [
        "Please contact me",
        "Reach out to me",
        "Forward my email",
        "Call me",
        "I'm interested in purchasing",
    ],
)
def test_routing_respects_lead_enabled_flag(message: str):
    """Contact-back messages route to LeadAgent when enabled and fall back to ChatAgent when disabled."""
    b_id = uuid.uuid4()
    intent = detect_intent(message)
    assert intent == IntentType.LEAD

    disabled_config = AgentConfig(business_id=b_id, chat_enabled=True, lead_enabled=False)
    agent_disabled = resolve_agent(
        intent=intent,
        channel=ChannelType.WEB,
        agent_config=disabled_config,
    )
    assert agent_disabled.agent_type == AgentType.CHAT
    assert select_agent(IntentType.LEAD, ChannelType.WEB, disabled_config) == AgentType.CHAT

    enabled_config = AgentConfig(business_id=b_id, chat_enabled=True, lead_enabled=True)
    agent_enabled = resolve_agent(
        intent=intent,
        channel=ChannelType.WEB,
        agent_config=enabled_config,
    )
    assert agent_enabled.agent_type == AgentType.LEAD
    assert select_agent(IntentType.LEAD, ChannelType.WEB, enabled_config) == AgentType.LEAD


# =====================================================================
# 2. Prompt & Guardrail Honesty Instructions Tests
# =====================================================================


def test_prompts_forbid_false_forwarding_and_saving_claims():
    """ChatAgent instructions and SECURITY_GUARDRAILS explicitly forbid unconfirmed forwarding claims."""
    chat_agent = ChatAgent()

    disabled_instructions = chat_agent.get_system_instructions(
        LanguageCode.EN,
        AgentConfig(lead_enabled=False),
    )
    assert "LEAD CAPTURE DISABLED BOUNDARY" in disabled_instructions
    assert "cannot save, forward, record, or notify" in disabled_instructions.lower()

    enabled_instructions = chat_agent.get_system_instructions(
        LanguageCode.EN,
        AgentConfig(lead_enabled=True),
    )
    assert "HONEST ACTION BOUNDARY" in enabled_instructions
    assert "never claim or promise" in enabled_instructions.lower()

    assert "saved, forwarded, recorded, or notified" in SECURITY_GUARDRAILS.lower()
    assert "unless explicitly confirmed by a successful backend tool result" in SECURITY_GUARDRAILS.lower()


def test_claim_detector_ignores_honest_negations_and_neutral_responses():
    """Safeguard helper matches affirmative action claims but ignores honest inability statements."""
    assert _contains_unconfirmed_lead_action_claim(
        "I'll forward your email address and your request to the Zain Book Shop team."
    )
    assert _contains_unconfirmed_lead_action_claim(
        "I have saved your contact details and our team will reach out shortly."
    )
    assert _contains_unconfirmed_lead_action_claim(
        "Your inquiry has been forwarded to the staff."
    )

    assert not _contains_unconfirmed_lead_action_claim(
        "I cannot forward your email right now because lead capture is disabled. Please contact the shop directly."
    )
    assert not _contains_unconfirmed_lead_action_claim(
        "I am unable to save your contact details automatically."
    )
    assert not _contains_unconfirmed_lead_action_claim(
        "Thank you Ali Khan, an agent will reach out shortly."
    )
    assert not _contains_unconfirmed_lead_action_claim("Agent forward response")


# =====================================================================
# 3. Runtime Orchestrator Safeguard Tests
# =====================================================================


class _MockLeadToolArgs(BaseModel):
    name: Optional[str] = None
    email: Optional[str] = None


class _FailingCreateLeadTool(BaseTool):
    name = "create_lead"
    description = "Mock failing lead creation"
    args_schema = _MockLeadToolArgs

    async def execute(self, args: _MockLeadToolArgs, context: ToolExecutionContext) -> ToolResult:
        return ToolResult(
            success=False,
            error="At least one valid phone number or email address is required.",
        )


class _SucceedingCreateLeadTool(BaseTool):
    name = "create_lead"
    description = "Mock succeeding lead creation"
    args_schema = _MockLeadToolArgs

    def __init__(self, created_lead_id: str) -> None:
        self._created_lead_id = created_lead_id

    async def execute(self, args: _MockLeadToolArgs, context: ToolExecutionContext) -> ToolResult:
        return ToolResult(
            success=True,
            data={"lead_id": self._created_lead_id},
            formatted_text=json.dumps({"lead_id": self._created_lead_id, "created": True}),
            metadata={"lead_id": self._created_lead_id, "created": True},
        )


def _build_orchestrator(mock_llm: MockLLMProvider, tool_registry: ToolRegistry | None = None) -> AIOrchestrator:
    mock_ks = MagicMock(search_knowledge=AsyncMock(return_value=[]))
    mock_br = MagicMock(get_by_id=AsyncMock(return_value=None))
    return AIOrchestrator(
        llm_provider=mock_llm,
        context_builder=ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br),
        tool_registry=tool_registry,
    )


@pytest.mark.asyncio
async def test_chat_agent_disabled_lead_guards_false_forwarding_claim():
    """Reproduces the Zain Book Shop scenario: lead_enabled=False must not return a false forwarding claim."""
    b_id = uuid.uuid4()
    conv_id = uuid.uuid4()
    mock_db = MagicMock()

    hallucinated_reply = (
        "I'll forward your email address and your request for the complete "
        "1st-year Computer Science book set to the Zain Book Shop team."
    )
    orchestrator = _build_orchestrator(
        mock_llm=MockLLMProvider(responses=[hallucinated_reply]),
        tool_registry=create_tool_registry(),
    )

    output = await orchestrator.handle_turn(
        db=mock_db,
        turn_input=AgentTurnInput(
            business_id=b_id,
            conversation_id=conv_id,
            channel=ChannelType.WEB,
            message="My name is Ahmed, ahmed@example.com. Please contact me about the CS book set.",
        ),
        agent_config=AgentConfig(business_id=b_id, chat_enabled=True, lead_enabled=False),
    )

    assert output.intent == IntentType.LEAD
    assert output.agent == AgentType.CHAT
    assert output.metadata["lead_action_confirmed"] is False
    assert output.metadata["lead_claim_guarded"] is True
    assert "i'll forward" not in output.response.lower()
    assert output.response == UNCONFIRMED_LEAD_DISABLED_RESPONSES[LanguageCode.EN]


@pytest.mark.asyncio
async def test_chat_agent_disabled_lead_preserves_honest_limitation_response():
    """When ChatAgent already explains the limitation honestly, the orchestrator keeps its reply intact."""
    b_id = uuid.uuid4()
    conv_id = uuid.uuid4()
    mock_db = MagicMock()

    honest_reply = (
        "I cannot forward your email or save follow-up requests automatically here. "
        "Please reach out to Zain Book Shop directly."
    )
    orchestrator = _build_orchestrator(
        mock_llm=MockLLMProvider(responses=[honest_reply]),
        tool_registry=create_tool_registry(),
    )

    output = await orchestrator.handle_turn(
        db=mock_db,
        turn_input=AgentTurnInput(
            business_id=b_id,
            conversation_id=conv_id,
            channel=ChannelType.WEB,
            message="Forward my email to the team",
        ),
        agent_config=AgentConfig(business_id=b_id, chat_enabled=True, lead_enabled=False),
    )

    assert output.agent == AgentType.CHAT
    assert output.metadata["lead_action_confirmed"] is False
    assert output.metadata["lead_claim_guarded"] is False
    assert output.response == honest_reply


@pytest.mark.asyncio
async def test_lead_agent_failed_create_lead_guards_false_claim():
    """If create_lead returns success=False, the assistant cannot claim the inquiry was saved/forwarded."""
    b_id = uuid.uuid4()
    conv_id = uuid.uuid4()
    mock_db = MagicMock()

    registry = ToolRegistry()
    registry.register(_FailingCreateLeadTool())

    tool_call = ToolCall(
        id="call_fail_lead_1",
        function=ToolCallFunction(name="create_lead", arguments='{"name": "Ahmed"}'),
    )
    mock_llm = MockLLMProvider(
        responses=[
            LLMResponse(content="", tool_calls=[tool_call], finish_reason="tool_calls"),
            "I have saved your contact details and our team will reach out shortly.",
        ]
    )
    orchestrator = _build_orchestrator(mock_llm=mock_llm, tool_registry=registry)

    output = await orchestrator.handle_turn(
        db=mock_db,
        turn_input=AgentTurnInput(
            business_id=b_id,
            conversation_id=conv_id,
            channel=ChannelType.WEB,
            message="Please contact me, I'm Ahmed",
        ),
        agent_config=AgentConfig(business_id=b_id, chat_enabled=True, lead_enabled=True),
    )

    assert output.agent == AgentType.LEAD
    assert output.metadata["lead_action_confirmed"] is False
    assert output.metadata["lead_claim_guarded"] is True
    assert output.response == UNCONFIRMED_LEAD_FAILED_RESPONSES[LanguageCode.EN]


@pytest.mark.asyncio
async def test_lead_agent_without_tool_call_guards_false_forwarding_claim():
    """If LeadAgent skips create_lead entirely, claiming the email was forwarded is still blocked."""
    b_id = uuid.uuid4()
    conv_id = uuid.uuid4()
    mock_db = MagicMock()

    orchestrator = _build_orchestrator(
        mock_llm=MockLLMProvider(
            responses=["Your email has been forwarded to our team and our team will reach out soon."]
        ),
        tool_registry=create_tool_registry(),
    )

    output = await orchestrator.handle_turn(
        db=mock_db,
        turn_input=AgentTurnInput(
            business_id=b_id,
            conversation_id=conv_id,
            channel=ChannelType.WEB,
            message="Forward my email to your team",
        ),
        agent_config=AgentConfig(business_id=b_id, chat_enabled=True, lead_enabled=True),
    )

    assert output.agent == AgentType.LEAD
    assert output.metadata["lead_action_confirmed"] is False
    assert output.metadata["lead_claim_guarded"] is True
    assert output.response == UNCONFIRMED_LEAD_FAILED_RESPONSES[LanguageCode.EN]


@pytest.mark.asyncio
async def test_lead_agent_successful_create_lead_allows_confirmation_claim():
    """When create_lead returns success=True with lead_id, genuine confirmation passes through untouched."""
    b_id = uuid.uuid4()
    conv_id = uuid.uuid4()
    created_lead_id = str(uuid.uuid4())
    mock_db = MagicMock()

    registry = ToolRegistry()
    registry.register(_SucceedingCreateLeadTool(created_lead_id))

    tool_call = ToolCall(
        id="call_ok_lead_1",
        function=ToolCallFunction(
            name="create_lead",
            arguments='{"name": "Ahmed", "email": "ahmed@example.com"}',
        ),
    )
    confirmed_reply = (
        "Thank you Ahmed! I have saved your inquiry and our team will reach out shortly."
    )
    mock_llm = MockLLMProvider(
        responses=[
            LLMResponse(content="", tool_calls=[tool_call], finish_reason="tool_calls"),
            confirmed_reply,
        ]
    )
    orchestrator = _build_orchestrator(mock_llm=mock_llm, tool_registry=registry)

    output = await orchestrator.handle_turn(
        db=mock_db,
        turn_input=AgentTurnInput(
            business_id=b_id,
            conversation_id=conv_id,
            channel=ChannelType.WEB,
            message="My name is Ahmed, ahmed@example.com. Please contact me about the CS books.",
        ),
        agent_config=AgentConfig(business_id=b_id, chat_enabled=True, lead_enabled=True),
    )

    assert output.agent == AgentType.LEAD
    assert output.metadata["lead_action_confirmed"] is True
    assert output.metadata["lead_claim_guarded"] is False
    assert output.response == confirmed_reply


@pytest.mark.asyncio
async def test_disabled_lead_guard_localizes_for_roman_urdu_and_urdu():
    """Unconfirmed claim replacement localizes cleanly into Urdu and Roman Urdu."""
    b_id = uuid.uuid4()
    conv_id = uuid.uuid4()
    mock_db = MagicMock()

    orchestrator = _build_orchestrator(
        mock_llm=MockLLMProvider(
            responses=[
                "I will forward your phone number to our team right away.",
                "I've saved your details and notified the shop.",
            ]
        ),
        tool_registry=create_tool_registry(),
    )

    roman_urdu_out = await orchestrator.handle_turn(
        db=mock_db,
        turn_input=AgentTurnInput(
            business_id=b_id,
            conversation_id=conv_id,
            channel=ChannelType.WEB,
            message="Mujhe call karein please",
            language=LanguageCode.MIXED,
        ),
        agent_config=AgentConfig(business_id=b_id, chat_enabled=True, lead_enabled=False),
    )
    assert roman_urdu_out.metadata["lead_claim_guarded"] is True
    assert roman_urdu_out.response == UNCONFIRMED_LEAD_DISABLED_RESPONSES[LanguageCode.MIXED]

    urdu_out = await orchestrator.handle_turn(
        db=mock_db,
        turn_input=AgentTurnInput(
            business_id=b_id,
            conversation_id=conv_id,
            channel=ChannelType.WEB,
            message="براہ کرم مجھ سے رابطہ کریں",
            language=LanguageCode.UR,
        ),
        agent_config=AgentConfig(business_id=b_id, chat_enabled=True, lead_enabled=False),
    )
    assert urdu_out.metadata["lead_claim_guarded"] is True
    assert urdu_out.response == UNCONFIRMED_LEAD_DISABLED_RESPONSES[LanguageCode.UR]
