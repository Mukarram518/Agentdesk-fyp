"""Tests for AgentDesk Phase 8.3 — LeadService, Lead Tools, LeadAgent & Orchestrator Integration.

Covers all Phase 8.3 requirements using isolated `agentdesk_test`:
1. LeadService creation & deterministic scoring persistence.
2. LeadService updates & signal merging without duplicate point stacking.
3. Existing lead reuse for the same conversation.
4. Prevention of duplicate leads.
5. Tenant isolation for lead reads/updates.
6. Cross-tenant conversation ownership validation.
7. Disabled lead-agent behavior (routing fallback to CHAT + service/tool guard).
8. Trusted business_id & conversation_id enforcement (LLM overrides rejected).
9. Lead tool registration and strict AgentType.LEAD allowlist isolation.
10. LeadAgent follow-up behavior on insufficient info & `<existing_lead_context>` prompt injection.
11. End-to-end tool execution through AIOrchestrator (create_lead -> update_lead -> PostgreSQL).
12. Regression check that CHAT/VOICE agents never receive lead tools.
"""

import json
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.database import async_session_factory, enforce_test_database_isolation
from app.models.agent_config import AgentConfig as AgentConfigModel
from app.models.business import Business
from app.models.lead import Lead
from app.orchestrator.context import ContextBuilder
from app.orchestrator.schemas import AgentConfig, AgentTurnInput, AgentType, ChannelType
from app.orchestrator.service import AIOrchestrator
from app.providers.llm import LLMResponse, MockLLMProvider, ToolCall, ToolCallFunction
from app.repositories.conversation_repository import conversation_repository
from app.repositories.lead_repository import CrossTenantConversationError, DuplicateLeadError
from app.services.lead_scoring import LeadQualificationSignals
from app.services.lead_service import (
    LeadAgentDisabledError,
    LeadInsufficientInformationError,
    LeadNotFoundError,
    LeadValidationError,
    lead_service,
)
from app.tools import (
    AGENT_TOOL_ALLOWLISTS,
    CreateLeadArgs,
    CreateLeadTool,
    ToolExecutionContext,
    UpdateLeadArgs,
    create_tool_registry,
)


async def _create_business(db, name: str = "Phase 8.3 Biz") -> Business:
    biz = Business(
        name=name,
        slug=f"p83-biz-{uuid.uuid4().hex[:10]}",
        is_active=True,
    )
    db.add(biz)
    await db.commit()
    await db.refresh(biz)
    return biz


async def _delete_businesses(db, *business_ids: uuid.UUID) -> None:
    await db.rollback()
    for bid in business_ids:
        biz = await db.get(Business, bid)
        if biz is not None:
            await db.delete(biz)
    await db.commit()


# ---------------------------------------------------------------------------
# 1-6. LeadService Creation, Updates, Reuse, Duplicate Protection & Isolation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_lead_service_create_update_and_score_recalculation():
    """Verify LeadService creates leads, merges signals idempotently, and recalculates score."""
    enforce_test_database_isolation(get_settings().async_database_url)

    async with async_session_factory() as db:
        biz = await _create_business(db, "LeadService CRUD Biz")
        biz_id = biz.id
        try:
            conv = await conversation_repository.create_conversation(
                db=db, business_id=biz_id, channel="whatsapp"
            )
            conv_id = conv.id
            await db.commit()

            # Insufficient info raises LeadInsufficientInformationError and persists nothing
            with pytest.raises(LeadInsufficientInformationError):
                await lead_service.create_lead(
                    db=db,
                    business_id=biz_id,
                    conversation_id=conv_id,
                    name="Usman",
                    signals=LeadQualificationSignals(asked_pricing_or_quote=True),
                    source_channel="whatsapp",
                )

            assert (
                await lead_service.get_conversation_lead(
                    db=db, business_id=biz_id, conversation_id=conv_id
                )
                is None
            )

            # Create initial WARM lead: contact (+3) + need (+2) = 5 -> WARM
            created_res = await lead_service.create_lead(
                db=db,
                business_id=biz_id,
                conversation_id=conv_id,
                contact="+923001234567",
                need="Need dental braces consultation info",
                signals=LeadQualificationSignals(
                    has_contact=True,
                    has_need=True,
                ),
                source_channel="whatsapp",
            )
            assert created_res.created is True
            assert created_res.reused_existing is False
            assert created_res.lead.score == "warm"
            assert created_res.lead.status == "new"
            assert created_res.lead.source_channel == "whatsapp"
            assert created_res.qualification.total_points == 5

            # Update same lead adding name (+1) + explicit_buy_intent (+3) -> 9 -> HOT
            # Also repeat asked_pricing_or_quote twice across updates -> counts once (+1)
            upd_1 = await lead_service.update_lead(
                db=db,
                business_id=biz_id,
                conversation_id=conv_id,
                name="Usman Tariq",
                signals=LeadQualificationSignals(
                    explicit_buy_intent=True,
                    asked_pricing_or_quote=True,
                ),
            )
            assert upd_1.created is False
            assert upd_1.lead.id == created_res.lead.id
            assert upd_1.lead.name == "Usman Tariq"
            assert upd_1.lead.score == "hot"
            assert upd_1.qualification.total_points == 10  # 3+2+3+1+1

            # Second update repeating the exact same signals does NOT stack extra points
            upd_2 = await lead_service.update_lead(
                db=db,
                business_id=biz_id,
                lead_id=created_res.lead.id,
                conversation_id=conv_id,
                signals=LeadQualificationSignals(
                    explicit_buy_intent=True,
                    asked_pricing_or_quote=True,
                ),
            )
            assert upd_2.qualification.total_points == 10
            assert upd_2.lead.score == "hot"

            # Malformed contact update is rejected cleanly without corrupting stored valid contact
            with pytest.raises(LeadValidationError):
                await lead_service.update_lead(
                    db=db,
                    business_id=biz_id,
                    conversation_id=conv_id,
                    contact="invalid-phone",
                )
        finally:
            await _delete_businesses(db, biz_id)


@pytest.mark.asyncio
async def test_lead_service_reuses_existing_lead_and_prevents_duplicates():
    """Verify repeated create_lead for the same conversation reuses the lead or raises DuplicateLeadError."""
    enforce_test_database_isolation(get_settings().async_database_url)

    async with async_session_factory() as db:
        biz = await _create_business(db, "Reuse Biz")
        biz_id = biz.id
        try:
            conv = await conversation_repository.create_conversation(
                db=db, business_id=biz_id
            )
            conv_id = conv.id
            await db.commit()

            first = await lead_service.create_lead(
                db=db,
                business_id=biz_id,
                conversation_id=conv_id,
                contact="ali@example.com",
                need="Clinic appointment inquiry",
                signals=LeadQualificationSignals(has_contact=True, has_need=True),
            )
            assert first.created is True
            assert first.lead.score == "warm"

            # Calling create_lead again with reuse_existing=True merges & upgrades to HOT without creating a duplicate
            reused = await lead_service.create_lead(
                db=db,
                business_id=biz_id,
                conversation_id=conv_id,
                name="Ali Khan",
                signals=LeadQualificationSignals(urgency_or_timeline=True),
                reuse_existing=True,
            )
            assert reused.created is False
            assert reused.reused_existing is True
            assert reused.lead.id == first.lead.id
            assert reused.lead.name == "Ali Khan"
            assert reused.lead.score == "hot"

            # Strictly non-reusing call raises DuplicateLeadError
            with pytest.raises(DuplicateLeadError):
                await lead_service.create_lead(
                    db=db,
                    business_id=biz_id,
                    conversation_id=conv_id,
                    contact="ali@example.com",
                    need="Clinic appointment inquiry",
                    reuse_existing=False,
                )

            # Confirm exact row count in PostgreSQL is 1
            count = await db.scalar(
                select(func.count(Lead.id)).where(
                    Lead.business_id == biz_id,
                    Lead.conversation_id == conv_id,
                )
            )
            assert count == 1
        finally:
            await _delete_businesses(db, biz_id)


@pytest.mark.asyncio
async def test_lead_service_tenant_isolation_and_conversation_ownership():
    """Verify Business A cannot attach leads to Business B conversations or update Business B leads."""
    enforce_test_database_isolation(get_settings().async_database_url)

    async with async_session_factory() as db:
        biz_a = await _create_business(db, "Tenant A")
        biz_a_id = biz_a.id
        biz_b = await _create_business(db, "Tenant B")
        biz_b_id = biz_b.id
        try:
            conv_a = await conversation_repository.create_conversation(
                db=db, business_id=biz_a_id
            )
            conv_a_id = conv_a.id
            conv_b = await conversation_repository.create_conversation(
                db=db, business_id=biz_b_id
            )
            conv_b_id = conv_b.id
            await db.commit()

            lead_b = await lead_service.create_lead(
                db=db,
                business_id=biz_b_id,
                conversation_id=conv_b_id,
                name="Owner B Customer",
                contact="+923211112233",
                need="Package order",
                signals=LeadQualificationSignals(explicit_buy_intent=True),
            )

            # Business A cannot create a lead attached to Business B's conversation
            with pytest.raises(CrossTenantConversationError):
                await lead_service.create_lead(
                    db=db,
                    business_id=biz_a_id,
                    conversation_id=conv_b_id,
                    name="Cross Tenant",
                    contact="attacker@example.com",
                    need="Hijack conversation",
                )

            # Business A cannot read or update Business B's lead
            assert (
                await lead_service.get_conversation_lead(
                    db=db, business_id=biz_a_id, conversation_id=conv_b_id
                )
                is None
            )
            with pytest.raises(LeadNotFoundError):
                await lead_service.update_lead(
                    db=db,
                    business_id=biz_a_id,
                    lead_id=lead_b.lead.id,
                    name="Hijacked",
                )

            # Even passing Business A's valid conversation_id + Business B's lead_id fails
            with pytest.raises(LeadNotFoundError):
                await lead_service.update_lead(
                    db=db,
                    business_id=biz_a_id,
                    lead_id=lead_b.lead.id,
                    conversation_id=conv_a_id,
                    name="Hijacked",
                )
        finally:
            await _delete_businesses(db, biz_a_id, biz_b_id)


@pytest.mark.asyncio
async def test_disabled_lead_agent_blocks_lead_service_and_tools():
    """Verify disabled lead_enabled=False blocks both LeadService and CreateLeadTool."""
    enforce_test_database_isolation(get_settings().async_database_url)

    async with async_session_factory() as db:
        biz = await _create_business(db, "Disabled Lead Biz")
        biz_id = biz.id
        try:
            cfg = AgentConfigModel(business_id=biz_id, lead_enabled=False)
            db.add(cfg)
            conv = await conversation_repository.create_conversation(
                db=db, business_id=biz_id
            )
            conv_id = conv.id
            await db.commit()

            with pytest.raises(LeadAgentDisabledError):
                await lead_service.create_lead(
                    db=db,
                    business_id=biz_id,
                    conversation_id=conv_id,
                    contact="test@example.com",
                    need="Custom web app",
                )

            tool = CreateLeadTool()
            ctx = ToolExecutionContext(
                db=db,
                business_id=biz_id,
                agent_type=AgentType.LEAD,
                channel=ChannelType.WEB,
                conversation_id=conv_id,
            )
            tool_res = await tool.execute(
                CreateLeadArgs(
                    contact="test@example.com",
                    need="Custom web app",
                    explicit_buy_intent=True,
                ),
                ctx,
            )
            assert tool_res.success is False
            assert tool_res.error_code == "LEAD_AGENT_DISABLED"
        finally:
            await _delete_businesses(db, biz_id)


# ---------------------------------------------------------------------------
# 7-9. Tool Schemas, Registry Allowlists, and Trusted Context Enforcement
# ---------------------------------------------------------------------------


def test_lead_tool_schemas_forbid_tenant_score_status_and_extra_fields():
    """CreateLeadArgs and UpdateLeadArgs strictly forbid untrusted control overrides."""
    for forbidden in ("business_id", "conversation_id", "score", "classification", "status", "source_channel"):
        with pytest.raises(ValidationError):
            CreateLeadArgs(contact="a@b.com", **{forbidden: "x"})
        with pytest.raises(ValidationError):
            UpdateLeadArgs(name="Ali", **{forbidden: "x"})

    with pytest.raises(ValidationError):
        CreateLeadArgs(explicit_buy_intent="yes")  # non-bool rejected


@pytest.mark.asyncio
async def test_tool_registry_allowlists_and_unauthorized_channel_blocks():
    """Verify lead tools are registered only for AgentType.LEAD and blocked for CHAT/VOICE."""
    registry = create_tool_registry()
    assert {t.name for t in registry.list_tools()} == {
        "search_knowledge",
        "create_lead",
        "update_lead",
        "check_appointment_availability",
        "create_appointment",
        "reschedule_appointment",
        "cancel_appointment",
    }
    assert AGENT_TOOL_ALLOWLISTS[AgentType.LEAD] == frozenset(
        {"search_knowledge", "create_lead", "update_lead"}
    )
    assert AGENT_TOOL_ALLOWLISTS[AgentType.CHAT] == frozenset({"search_knowledge"})
    assert AGENT_TOOL_ALLOWLISTS[AgentType.VOICE] == frozenset({"search_knowledge"})
    assert AGENT_TOOL_ALLOWLISTS[AgentType.BOOKING] == frozenset(
        {
            "search_knowledge",
            "check_appointment_availability",
            "create_appointment",
            "reschedule_appointment",
            "cancel_appointment",
        }
    )

    mock_db = MagicMock()
    for forbidden_agent in (AgentType.CHAT, AgentType.VOICE, AgentType.BOOKING):
        ctx = ToolExecutionContext(
            db=mock_db,
            business_id=uuid.uuid4(),
            agent_type=forbidden_agent,
            channel=ChannelType.WEB,
            conversation_id=uuid.uuid4(),
        )
        res = await registry.execute_tool(
            name="create_lead",
            raw_arguments={"contact": "user@example.com", "need": "Buying inquiry"},
            context=ctx,
        )
        assert res.success is False
        assert res.error_code == "TOOL_UNAUTHORIZED"

    # LLM trying to pass business_id or score via ToolRegistry fails validation
    lead_ctx = ToolExecutionContext(
        db=mock_db,
        business_id=uuid.uuid4(),
        agent_type=AgentType.LEAD,
        channel=ChannelType.WEB,
        conversation_id=uuid.uuid4(),
    )
    res_inject = await registry.execute_tool(
        name="create_lead",
        raw_arguments={
            "contact": "user@example.com",
            "need": "Buying inquiry",
            "business_id": str(uuid.uuid4()),
            "score": "hot",
        },
        context=lead_ctx,
    )
    assert res_inject.success is False
    assert res_inject.error_code == "TOOL_VALIDATION_ERROR"
    assert "Extra fields are not permitted" in (res_inject.error or "")


# ---------------------------------------------------------------------------
# 10-12. End-to-End Orchestrator Integration, Follow-Ups & CHAT Regression
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_orchestrator_lead_agent_follow_up_and_tool_execution_lifecycle():
    """Verify full AIOrchestrator turn flow:
    - Insufficient info returns follow-up without saving a lead.
    - Qualifying turn calls create_lead using trusted business_id + conversation_id.
    - Follow-up turn injects <existing_lead_context> and calls update_lead without duplicating.
    """
    enforce_test_database_isolation(get_settings().async_database_url)

    async with async_session_factory() as db:
        biz = await _create_business(db, "Orchestrator Lead Biz")
        biz_id = biz.id
        try:
            conv = await conversation_repository.create_conversation(
                db=db, business_id=biz_id, channel="web"
            )
            conv_id = conv.id
            await db.commit()

            mock_ks = MagicMock(search_knowledge=AsyncMock(return_value=[]))
            context_builder = ContextBuilder(knowledge_service=mock_ks)
            registry = create_tool_registry()

            # Turn 1: Pricing question without contact -> LeadAgent gives polite follow-up, no tool call
            llm_turn1 = MockLLMProvider(
                responses=[
                    "Our monthly dental automation plan starts at PKR 15,000. Could you share your name and phone number or email so we can assist you further?",
                ]
            )
            orch1 = AIOrchestrator(
                llm_provider=llm_turn1,
                context_builder=context_builder,
                tool_registry=registry,
            )
            out1 = await orch1.handle_turn(
                db=db,
                turn_input=AgentTurnInput(
                    business_id=biz_id,
                    conversation_id=conv_id,
                    channel=ChannelType.WEB,
                    message="How much does your monthly dental package cost?",
                ),
            )
            assert out1.agent == AgentType.LEAD
            assert out1.tool_calls == []
            assert "name" in out1.response.lower()
            assert (
                await lead_service.get_conversation_lead(
                    db=db, business_id=biz_id, conversation_id=conv_id
                )
                is None
            )

            # Inspect tools passed to LLM in turn 1: includes create_lead & update_lead
            sent_tools_1 = {
                t.function.name for t in (llm_turn1.calls[0]["tools"] or [])
            }
            assert sent_tools_1 == {"search_knowledge", "create_lead", "update_lead"}

            # Turn 2: Customer provides phone & requirement -> LLM invokes create_lead
            call_create = ToolCall(
                id="call_lead_create_1",
                function=ToolCallFunction(
                    name="create_lead",
                    arguments=json.dumps(
                        {
                            "name": "Hina",
                            "contact": "+923001234567",
                            "need": "Dental clinic WhatsApp package",
                            "explicit_buy_intent": True,
                        }
                    ),
                ),
            )
            llm_turn2 = MockLLMProvider(
                responses=[
                    LLMResponse(content=None, tool_calls=[call_create], finish_reason="tool_calls"),
                    "Thank you Hina! I have saved your inquiry and our team will reach out shortly.",
                ]
            )
            orch2 = AIOrchestrator(
                llm_provider=llm_turn2,
                context_builder=context_builder,
                tool_registry=registry,
            )
            out2 = await orch2.handle_turn(
                db=db,
                turn_input=AgentTurnInput(
                    business_id=biz_id,
                    conversation_id=conv_id,
                    channel=ChannelType.WEB,
                    message="My name is Hina, +923001234567. I want to buy the dental clinic WhatsApp package.",
                ),
            )
            assert out2.agent == AgentType.LEAD
            assert len(out2.tool_calls) == 1
            saved_lead = await lead_service.get_conversation_lead(
                db=db, business_id=biz_id, conversation_id=conv_id
            )
            assert saved_lead is not None
            assert saved_lead.business_id == biz_id
            assert saved_lead.conversation_id == conv_id
            assert saved_lead.name == "Hina"
            assert saved_lead.score == "hot"

            # Turn 3: Follow-up buying message -> prompt includes <existing_lead_context>
            # and LLM calls update_lead (lead count stays 1)
            call_update = ToolCall(
                id="call_lead_update_1",
                function=ToolCallFunction(
                    name="update_lead",
                    arguments=json.dumps(
                        {
                            "need": "Dental clinic WhatsApp package for 3 branches",
                            "urgency_or_timeline": True,
                            "requested_callback": True,
                        }
                    ),
                ),
            )
            llm_turn3 = MockLLMProvider(
                responses=[
                    LLMResponse(content=None, tool_calls=[call_update], finish_reason="tool_calls"),
                    "Updated! Our team will call you today regarding the 3-branch setup.",
                ]
            )
            orch3 = AIOrchestrator(
                llm_provider=llm_turn3,
                context_builder=context_builder,
                tool_registry=registry,
            )
            out3 = await orch3.handle_turn(
                db=db,
                turn_input=AgentTurnInput(
                    business_id=biz_id,
                    conversation_id=conv_id,
                    channel=ChannelType.WEB,
                    message="Can your team call me today? We have 3 clinic branches and want pricing.",
                ),
            )
            assert out3.agent == AgentType.LEAD
            system_prompt_turn3 = llm_turn3.calls[0]["messages"][0].content
            assert "<existing_lead_context>" in system_prompt_turn3
            assert "Hina" in system_prompt_turn3
            assert "Known Contact: Provided (redacted)" in system_prompt_turn3
            assert "+923001234567" not in system_prompt_turn3

            total_leads = await db.scalar(
                select(func.count(Lead.id)).where(
                    Lead.business_id == biz_id,
                    Lead.conversation_id == conv_id,
                )
            )
            assert total_leads == 1
            refreshed_lead = await lead_service.get_conversation_lead(
                db=db, business_id=biz_id, conversation_id=conv_id
            )
            assert refreshed_lead is not None
            assert "3 branches" in (refreshed_lead.need or "")
            assert "requested_callback" in refreshed_lead.buying_signals
        finally:
            await _delete_businesses(db, biz_id)


@pytest.mark.asyncio
async def test_disabled_lead_agent_routes_to_chat_without_lead_tools():
    """Verify CHAT fallback and web-chat tool isolation when lead_enabled=False."""
    b_id = uuid.uuid4()
    conv_id = uuid.uuid4()
    mock_db = MagicMock()
    mock_ks = MagicMock(search_knowledge=AsyncMock(return_value=[]))
    mock_br = MagicMock(get_by_id=AsyncMock(return_value=None))

    mock_llm = MockLLMProvider(responses=["Here are our service details."])
    orchestrator = AIOrchestrator(
        llm_provider=mock_llm,
        context_builder=ContextBuilder(knowledge_service=mock_ks, business_repo=mock_br),
        tool_registry=create_tool_registry(),
    )

    output = await orchestrator.handle_turn(
        db=mock_db,
        turn_input=AgentTurnInput(
            business_id=b_id,
            conversation_id=conv_id,
            channel=ChannelType.WEB,
            message="What is the price of your starter package?",
        ),
        agent_config=AgentConfig(business_id=b_id, chat_enabled=True, lead_enabled=False),
    )

    assert output.agent == AgentType.CHAT
    passed_tools = {t.function.name for t in (mock_llm.calls[0]["tools"] or [])}
    assert passed_tools == {"search_knowledge"}
    assert "create_lead" not in passed_tools
    assert "update_lead" not in passed_tools
