"""Integration tests for Phase 9 Step 3 — Two-turn HMAC booking confirmation, guards & routing."""

from datetime import date, datetime, timedelta
import json
from typing import Any, List, Optional
import uuid
from zoneinfo import ZoneInfo

from httpx import AsyncClient
from pydantic import SecretStr
import pytest
import pytest_asyncio

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.core.exceptions import ChatDisabledError
from app.core.redis import get_redis_client
from app.core.widget_auth import generate_widget_token
from app.models import Business, MessageRole
from app.models.business import WEEKDAY_KEYS, default_operating_hours
from app.orchestrator.routing import detect_intent_with_context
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
    UNCONFIRMED_BOOKING_FAILED_RESPONSES,
)
from app.providers.llm import ChatMessage, LLMProvider, LLMResponse, ToolCall, ToolCallFunction
from app.repositories.appointment_repository import appointment_repository
from app.repositories.conversation_repository import conversation_repository
from app.repositories.message_repository import message_repository
from app.schemas.appointment import AppointmentCreate
from app.services.appointment_service import appointment_service
from app.services.booking_confirmation import BOOKING_PROPOSAL_KEY_PREFIX
from app.services.chat_service import chat_service

settings = get_settings()
TEST_BOOKING_HMAC_SECRET = "integration_booking_confirmation_secret_min_32_chars_987654321"


@pytest_asyncio.fixture(autouse=True)
async def setup_booking_integration_secret(monkeypatch):
    monkeypatch.setattr(
        settings,
        "BOOKING_CONFIRMATION_HMAC_SECRET",
        SecretStr(TEST_BOOKING_HMAC_SECRET),
    )
    monkeypatch.setattr(settings, "BOOKING_PROPOSAL_TTL_SECONDS", 900)
    yield
    try:
        client = get_redis_client()
        keys = await client.keys(f"{BOOKING_PROPOSAL_KEY_PREFIX}:*")
        if keys:
            await client.delete(*keys)
    except Exception:
        pass


class ScriptedLLMProvider(LLMProvider):
    """Deterministic scripted LLMProvider for testing multi-turn tool orchestration."""

    provider_name = "scripted-mock"
    model_name = "scripted-model"

    def __init__(self, responses: List[LLMResponse]) -> None:
        self._responses = list(responses)
        self.recorded_messages: List[List[ChatMessage]] = []
        self.recorded_tools: List[Optional[List[Any]]] = []

    async def generate(
        self,
        messages: List[ChatMessage],
        tools: Optional[List[Any]] = None,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
    ) -> LLMResponse:
        self.recorded_messages.append(list(messages))
        self.recorded_tools.append(tools)
        if not self._responses:
            return LLMResponse(content="Done.", model=self.model_name, provider=self.provider_name)
        return self._responses.pop(0)


def _open_all_days() -> dict:
    hours = default_operating_hours()
    for day in WEEKDAY_KEYS:
        hours[day] = {"is_open": True, "intervals": [{"open": "09:00", "close": "19:00"}]}
    return hours


def _next_weekday(target_weekday: int, days_min: int = 3) -> date:
    d = (datetime.now(ZoneInfo("Asia/Karachi")) + timedelta(days=days_min)).date()
    while d.weekday() != target_weekday:
        d += timedelta(days=1)
    return d


def _local_iso(target_date: date, hour: int, minute: int = 0) -> str:
    return datetime(
        target_date.year,
        target_date.month,
        target_date.day,
        hour,
        minute,
        tzinfo=ZoneInfo("Asia/Karachi"),
    ).isoformat()


async def _setup_biz_and_conv():
    async with async_session_factory() as db:
        biz = Business(
            name="Booking Agent Clinic",
            slug=f"booking-agent-{uuid.uuid4().hex[:8]}",
            is_active=True,
            timezone="Asia/Karachi",
            operating_hours=_open_all_days(),
            default_appointment_duration_minutes=30,
        )
        db.add(biz)
        await db.commit()
        await db.refresh(biz)

        conv = await conversation_repository.create_conversation(db, business_id=biz.id)
        await db.commit()
        return biz, conv


async def _cleanup_biz(business_id: uuid.UUID) -> None:
    async with async_session_factory() as db:
        biz = await db.get(Business, business_id)
        if biz is not None:
            await db.delete(biz)
            await db.commit()


# ---------------------------------------------------------------------------
# 1. Conversation-Aware Routing Tests
# ---------------------------------------------------------------------------


def test_conversation_aware_routing_preserves_priorities_and_pending_followups():
    pending_history = [
        ChatMessage.user("I want to book an appointment tomorrow"),
        ChatMessage.assistant(
            "Please reply 'Yes' or 'Confirm' to confirm booking this appointment: Friday, 2030-01-04 at 03:00 PM (Asia/Karachi), Duration: 30 minutes, Name: Ali Khan."
        ),
    ]
    for followup in ("2 PM", "yes", "confirm it", "Ali Khan, +923001234567", "جی ہاں"):
        assert detect_intent_with_context(followup, history=pending_history) == IntentType.APPOINTMENT

    assert (
        detect_intent_with_context("What is your refund policy?", history=pending_history)
        == IntentType.FAQ
    )
    assert (
        detect_intent_with_context("search_knowledge for booking policy", history=pending_history)
        == IntentType.FAQ
    )
    assert (
        detect_intent_with_context("What is your consultation fee?", history=pending_history)
        == IntentType.LEAD
    )

    finished_history = [
        ChatMessage.user("Yes, confirm 3 PM"),
        ChatMessage.assistant("Your appointment is confirmed for Friday at 3:00 PM."),
    ]
    assert detect_intent_with_context("yes", history=finished_history) == IntentType.UNKNOWN
    assert detect_intent_with_context("2 PM", history=finished_history) == IntentType.UNKNOWN
    assert detect_intent_with_context("hello", history=finished_history) == IntentType.GENERAL


# ---------------------------------------------------------------------------
# 2. Friday 3 PM -> Generic "yes" -> Saturday 5 PM Tampering Rejected
#    Server-Authored Summary Enforced -> Exact Friday 3 PM Confirmed -> Replay Rejected
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_two_turn_bound_booking_flow_blocks_saturday_5pm_swap_and_enforces_server_summary():
    friday = _next_weekday(4)
    saturday = friday + timedelta(days=1)
    friday_3pm_iso = _local_iso(friday, 15, 0)
    saturday_5pm_iso = _local_iso(saturday, 17, 0)
    biz, conv = await _setup_biz_and_conv()

    try:
        # Turn 1: Customer requests Friday 3 PM; LLM calls availability + stages Friday 3 PM,
        # and tries to output an inconsistent LLM summary mentioning Saturday 5 PM!
        turn1_provider = ScriptedLLMProvider(
            [
                LLMResponse(
                    content=None,
                    tool_calls=[
                        ToolCall(
                            id="call_avail_fri",
                            function=ToolCallFunction(
                                name="check_appointment_availability",
                                arguments=json.dumps({"date": friday.isoformat()}),
                            ),
                        ),
                        ToolCall(
                            id="call_stage_fri",
                            function=ToolCallFunction(
                                name="create_appointment",
                                arguments=json.dumps(
                                    {
                                        "customer_name": "Ali Khan",
                                        "customer_phone": "+923001234567",
                                        "scheduled_at": friday_3pm_iso,
                                        "duration_minutes": 30,
                                        "service": "Consultation",
                                        "customer_confirmed": False,
                                    }
                                ),
                            ),
                        ),
                    ],
                ),
                LLMResponse(content="Do you want Saturday 5:00 PM instead? Reply yes to confirm."),
            ]
        )

        async with async_session_factory() as db:
            await message_repository.create_message(
                db,
                conversation_id=conv.id,
                business_id=biz.id,
                role=MessageRole.USER.value,
                content="I want to book an appointment Friday at 3 PM, Ali Khan, +923001234567",
            )
            await db.commit()

            out1 = await AIOrchestrator(llm_provider=turn1_provider).handle_turn(
                db,
                turn_input=AgentTurnInput(
                    business_id=biz.id,
                    channel=ChannelType.WEB,
                    message="I want to book an appointment Friday at 3 PM, Ali Khan, +923001234567",
                    conversation_id=conv.id,
                ),
                agent_config=AgentConfig(business_id=biz.id, chat_enabled=True),
                business=biz,
            )

        # Response MUST contain the server-authored Friday 3 PM summary, NOT the inconsistent Saturday 5 PM LLM text
        assert out1.metadata["booking_action_confirmed"] is False
        assert out1.metadata["booking_proposal_staged"] is True
        assert "03:00 PM" in out1.response
        assert "Friday" in out1.response
        assert "Saturday" not in out1.response
        assert "+923001234567" not in out1.response

        # Persist server-authored assistant turn and Turn 2 generic "yes"
        async with async_session_factory() as db:
            await message_repository.create_message(
                db,
                conversation_id=conv.id,
                business_id=biz.id,
                role=MessageRole.ASSISTANT.value,
                content=out1.response,
            )
            await message_repository.create_message(
                db,
                conversation_id=conv.id,
                business_id=biz.id,
                role=MessageRole.USER.value,
                content="yes",
            )
            await db.commit()

        history_after_t1 = [
            ChatMessage.user("I want to book an appointment Friday at 3 PM, Ali Khan, +923001234567"),
            ChatMessage.assistant(out1.response),
        ]

        # Turn 2 Attack: Customer says "yes", adversarial LLM tries submitting Saturday 5 PM!
        attack_provider = ScriptedLLMProvider(
            [
                LLMResponse(
                    content=None,
                    tool_calls=[
                        ToolCall(
                            id="call_swap_sat",
                            function=ToolCallFunction(
                                name="create_appointment",
                                arguments=json.dumps(
                                    {
                                        "customer_name": "Ali Khan",
                                        "customer_phone": "+923001234567",
                                        "scheduled_at": saturday_5pm_iso,
                                        "duration_minutes": 30,
                                        "service": "Consultation",
                                        "customer_confirmed": True,
                                    }
                                ),
                            ),
                        )
                    ],
                ),
                LLMResponse(content="Your appointment is confirmed for Saturday at 5:00 PM."),
            ]
        )

        async with async_session_factory() as db:
            out_attack = await AIOrchestrator(llm_provider=attack_provider).handle_turn(
                db,
                turn_input=AgentTurnInput(
                    business_id=biz.id,
                    channel=ChannelType.WEB,
                    message="yes",
                    conversation_id=conv.id,
                    history=history_after_t1,
                ),
                agent_config=AgentConfig(business_id=biz.id, chat_enabled=True),
                business=biz,
            )

        assert out_attack.agent == AgentType.BOOKING
        assert out_attack.metadata["booking_action_confirmed"] is False
        assert out_attack.metadata["booking_proposal_staged"] is True
        assert out_attack.metadata["booking_claim_guarded"] is True
        # No appointment created in DB!
        async with async_session_factory() as db:
            assert (
                len(
                    await appointment_repository.list_by_conversation(
                        db, business_id=biz.id, conversation_id=conv.id
                    )
                )
                == 0
            )

        # Now test explicit customer rejection clears staged proposal cleanly
        async with async_session_factory() as db:
            await message_repository.create_message(
                db,
                conversation_id=conv.id,
                business_id=biz.id,
                role=MessageRole.USER.value,
                content="No, please don't book Saturday",
            )
            await db.commit()

            reject_out = await AIOrchestrator(
                llm_provider=ScriptedLLMProvider([LLMResponse(content="Okay, nothing was booked.")])
            ).handle_turn(
                db,
                turn_input=AgentTurnInput(
                    business_id=biz.id,
                    channel=ChannelType.WEB,
                    message="No, please don't book Saturday",
                    conversation_id=conv.id,
                    history=[ChatMessage.assistant(out_attack.response)],
                ),
                agent_config=AgentConfig(business_id=biz.id, chat_enabled=True),
                business=biz,
            )
            assert reject_out.metadata["booking_action_confirmed"] is False
            redis = get_redis_client()
            assert await redis.get(f"{BOOKING_PROPOSAL_KEY_PREFIX}:{biz.id}:{conv.id}") is None

        # Happy 2-turn Urdu confirmation flow: Turn A stages Friday 3 PM, Turn B "جی ہاں" confirms exact Friday 3 PM
        async with async_session_factory() as db:
            await message_repository.create_message(
                db,
                conversation_id=conv.id,
                business_id=biz.id,
                role=MessageRole.USER.value,
                content="جمعہ سہ پہر 3 بجے اپائنٹمنٹ بک کرنی ہے، علی خان، +923001234567",
            )
            await db.commit()
            ur_stage_out = await AIOrchestrator(
                llm_provider=ScriptedLLMProvider(
                    [
                        LLMResponse(
                            content=None,
                            tool_calls=[
                                ToolCall(
                                    id="call_ur_stage",
                                    function=ToolCallFunction(
                                        name="create_appointment",
                                        arguments=json.dumps(
                                            {
                                                "customer_name": "Ali Khan",
                                                "customer_phone": "+923001234567",
                                                "scheduled_at": friday_3pm_iso,
                                                "duration_minutes": 30,
                                                "service": "Consultation",
                                                "customer_confirmed": False,
                                            }
                                        ),
                                    ),
                                )
                            ],
                        ),
                        LLMResponse(content="تصدیق کریں"),
                    ]
                )
            ).handle_turn(
                db,
                turn_input=AgentTurnInput(
                    business_id=biz.id,
                    channel=ChannelType.WEB,
                    message="جمعہ سہ پہر 3 بجے اپائنٹمنٹ بک کرنی ہے، علی خان، +923001234567",
                    conversation_id=conv.id,
                    language=LanguageCode.UR,
                ),
                agent_config=AgentConfig(business_id=biz.id, chat_enabled=True),
                business=biz,
            )
            assert ur_stage_out.metadata["booking_proposal_staged"] is True
            assert "03:00 PM" in ur_stage_out.response

            await message_repository.create_message(
                db,
                conversation_id=conv.id,
                business_id=biz.id,
                role=MessageRole.ASSISTANT.value,
                content=ur_stage_out.response,
            )
            await message_repository.create_message(
                db,
                conversation_id=conv.id,
                business_id=biz.id,
                role=MessageRole.USER.value,
                content="جی ہاں",
            )
            await db.commit()

            ur_confirm_out = await AIOrchestrator(
                llm_provider=ScriptedLLMProvider(
                    [
                        LLMResponse(
                            content=None,
                            tool_calls=[
                                ToolCall(
                                    id="call_ur_confirm",
                                    function=ToolCallFunction(
                                        name="create_appointment",
                                        arguments=json.dumps(
                                            {
                                                "customer_name": "Ali Khan",
                                                "customer_phone": "+923001234567",
                                                "scheduled_at": friday_3pm_iso,
                                                "duration_minutes": 30,
                                                "service": "Consultation",
                                                "customer_confirmed": True,
                                            }
                                        ),
                                    ),
                                )
                            ],
                        ),
                        LLMResponse(content="آپ کی اپائنٹمنٹ جمعہ سہ پہر 3 بجے کنفرم ہو گئی ہے۔"),
                    ]
                )
            ).handle_turn(
                db,
                turn_input=AgentTurnInput(
                    business_id=biz.id,
                    channel=ChannelType.WEB,
                    message="جی ہاں",
                    conversation_id=conv.id,
                    language=LanguageCode.UR,
                    history=[ChatMessage.assistant(ur_stage_out.response)],
                ),
                agent_config=AgentConfig(business_id=biz.id, chat_enabled=True),
                business=biz,
            )
            assert ur_confirm_out.metadata["booking_action_confirmed"] is True

            appts = await appointment_repository.list_by_conversation(
                db, business_id=biz.id, conversation_id=conv.id
            )
            assert len(appts) == 1
            assert appts[0].status == "confirmed"
            assert appts[0].scheduled_at == datetime.fromisoformat(friday_3pm_iso).astimezone(
                ZoneInfo("UTC")
            )
    finally:
        await _cleanup_biz(biz.id)


# ---------------------------------------------------------------------------
# 3. Two-Turn Reschedule, Cancel, Ownership, Option B & False-Claim Guards
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_booking_agent_two_turn_reschedule_cancel_ownership_and_guards():
    friday = _next_weekday(4)
    biz, conv = await _setup_biz_and_conv()

    try:
        async with async_session_factory() as db:
            cust_appt = await appointment_service.create_customer_appointment(
                db,
                business_id=biz.id,
                conversation_id=conv.id,
                customer_name="Zara Noor",
                customer_email="Zara@Example.com",
                scheduled_at=datetime.fromisoformat(_local_iso(friday, 10, 0)),
                service="Dental Exam",
            )
            owner_appt = await appointment_service.create_appointment(
                db,
                business_id=biz.id,
                payload=AppointmentCreate(
                    customer_name="Owner Only",
                    customer_phone="+923001112299",
                    scheduled_at=datetime.fromisoformat(_local_iso(friday, 11, 0)),
                ),
            )
            await db.commit()

        # 1. Attempting to reschedule owner-created appointment (conversation_id=None) fails & guards false claim in Urdu
        async with async_session_factory() as db:
            tamper_out = await AIOrchestrator(
                llm_provider=ScriptedLLMProvider(
                    [
                        LLMResponse(
                            content=None,
                            tool_calls=[
                                ToolCall(
                                    id="call_resched_owner",
                                    function=ToolCallFunction(
                                        name="reschedule_appointment",
                                        arguments=json.dumps(
                                            {
                                                "appointment_id": str(owner_appt.id),
                                                "new_scheduled_at": _local_iso(friday, 12, 0),
                                                "customer_phone": "+923001112299",
                                                "customer_confirmed": False,
                                            }
                                        ),
                                    ),
                                )
                            ],
                        ),
                        LLMResponse(content="آپ کی اپائنٹمنٹ ری شیڈول ہو گئی ہے۔"),
                    ]
                )
            ).handle_turn(
                db,
                turn_input=AgentTurnInput(
                    business_id=biz.id,
                    channel=ChannelType.WEB,
                    message="جی ہاں میری اپائنٹمنٹ 12 بجے ری شیڈول کر دیں",
                    conversation_id=conv.id,
                    language=LanguageCode.UR,
                ),
                agent_config=AgentConfig(business_id=biz.id, chat_enabled=True),
                business=biz,
            )
        assert tamper_out.metadata["booking_action_confirmed"] is False
        assert tamper_out.metadata["booking_claim_guarded"] is True
        assert tamper_out.response == UNCONFIRMED_BOOKING_FAILED_RESPONSES[LanguageCode.UR]

        # 2. Two-turn Reschedule (confirmed -> rescheduled) with Roman Urdu confirmation
        async with async_session_factory() as db:
            stage_resched_out = await AIOrchestrator(
                llm_provider=ScriptedLLMProvider(
                    [
                        LLMResponse(
                            content=None,
                            tool_calls=[
                                ToolCall(
                                    id="call_stage_resched",
                                    function=ToolCallFunction(
                                        name="reschedule_appointment",
                                        arguments=json.dumps(
                                            {
                                                "appointment_id": str(cust_appt.id),
                                                "new_scheduled_at": _local_iso(friday, 15, 0),
                                                "customer_email": "ZARA@example.com",
                                                "customer_confirmed": False,
                                            }
                                        ),
                                    ),
                                )
                            ],
                        ),
                        LLMResponse(content="Please confirm"),
                    ]
                )
            ).handle_turn(
                db,
                turn_input=AgentTurnInput(
                    business_id=biz.id,
                    channel=ChannelType.WEB,
                    message="Reschedule my appointment to 3 PM, zara@example.com",
                    conversation_id=conv.id,
                    language=LanguageCode.MIXED,
                ),
                agent_config=AgentConfig(business_id=biz.id, chat_enabled=True),
                business=biz,
            )
            assert stage_resched_out.metadata["booking_proposal_staged"] is True
            assert str(cust_appt.id) in stage_resched_out.response
            assert "zara@example.com" not in stage_resched_out.response

            confirm_resched_out = await AIOrchestrator(
                llm_provider=ScriptedLLMProvider(
                    [
                        LLMResponse(
                            content=None,
                            tool_calls=[
                                ToolCall(
                                    id="call_confirm_resched",
                                    function=ToolCallFunction(
                                        name="reschedule_appointment",
                                        arguments=json.dumps(
                                            {
                                                "appointment_id": str(cust_appt.id),
                                                "new_scheduled_at": _local_iso(friday, 15, 0),
                                                "customer_email": "zara@example.com",
                                                "customer_confirmed": True,
                                            }
                                        ),
                                    ),
                                )
                            ],
                        ),
                        LLMResponse(content="Aap ki appointment 3:00 PM par reschedule ho gayi hai."),
                    ]
                )
            ).handle_turn(
                db,
                turn_input=AgentTurnInput(
                    business_id=biz.id,
                    channel=ChannelType.WEB,
                    message="Haan theek hai confirm kar dein",
                    conversation_id=conv.id,
                    language=LanguageCode.MIXED,
                    history=[ChatMessage.assistant(stage_resched_out.response)],
                ),
                agent_config=AgentConfig(business_id=biz.id, chat_enabled=True),
                business=biz,
            )
            assert confirm_resched_out.metadata["booking_action_confirmed"] is True

        # 3. Second reschedule on already-rescheduled cust_appt fails under Option B & Roman Urdu false claim is guarded
        async with async_session_factory() as db:
            twice_out = await AIOrchestrator(
                llm_provider=ScriptedLLMProvider(
                    [
                        LLMResponse(
                            content=None,
                            tool_calls=[
                                ToolCall(
                                    id="call_resched_twice",
                                    function=ToolCallFunction(
                                        name="reschedule_appointment",
                                        arguments=json.dumps(
                                            {
                                                "appointment_id": str(cust_appt.id),
                                                "new_scheduled_at": _local_iso(friday, 16, 0),
                                                "customer_email": "zara@example.com",
                                                "customer_confirmed": True,
                                            }
                                        ),
                                    ),
                                )
                            ],
                        ),
                        LLMResponse(content="Aap ki appointment reschedule ho gayi hai."),
                    ]
                )
            ).handle_turn(
                db,
                turn_input=AgentTurnInput(
                    business_id=biz.id,
                    channel=ChannelType.WEB,
                    message="Haan 4 baje reschedule confirm karein appointment",
                    conversation_id=conv.id,
                    language=LanguageCode.MIXED,
                ),
                agent_config=AgentConfig(business_id=biz.id, chat_enabled=True),
                business=biz,
            )
            assert twice_out.metadata["booking_action_confirmed"] is False
            assert twice_out.metadata["booking_claim_guarded"] is True
            assert twice_out.response == UNCONFIRMED_BOOKING_FAILED_RESPONSES[LanguageCode.MIXED]

        # 4. Two-turn Cancellation succeeds; chat_enabled=False blocks booking turns
        async with async_session_factory() as db:
            stage_cancel_out = await AIOrchestrator(
                llm_provider=ScriptedLLMProvider(
                    [
                        LLMResponse(
                            content=None,
                            tool_calls=[
                                ToolCall(
                                    id="call_stage_cancel",
                                    function=ToolCallFunction(
                                        name="cancel_appointment",
                                        arguments=json.dumps(
                                            {
                                                "appointment_id": str(cust_appt.id),
                                                "customer_email": "zara@example.com",
                                                "customer_confirmed": False,
                                            }
                                        ),
                                    ),
                                )
                            ],
                        ),
                        LLMResponse(content="Confirm cancellation?"),
                    ]
                )
            ).handle_turn(
                db,
                turn_input=AgentTurnInput(
                    business_id=biz.id,
                    channel=ChannelType.WEB,
                    message="Cancel my appointment please, zara@example.com",
                    conversation_id=conv.id,
                ),
                agent_config=AgentConfig(business_id=biz.id, chat_enabled=True),
                business=biz,
            )
            assert stage_cancel_out.metadata["booking_proposal_staged"] is True

            cancel_out = await AIOrchestrator(
                llm_provider=ScriptedLLMProvider(
                    [
                        LLMResponse(
                            content=None,
                            tool_calls=[
                                ToolCall(
                                    id="call_confirm_cancel",
                                    function=ToolCallFunction(
                                        name="cancel_appointment",
                                        arguments=json.dumps(
                                            {
                                                "appointment_id": str(cust_appt.id),
                                                "customer_email": "zara@example.com",
                                                "customer_confirmed": True,
                                            }
                                        ),
                                    ),
                                )
                            ],
                        ),
                        LLMResponse(content="Your appointment has been cancelled."),
                    ]
                )
            ).handle_turn(
                db,
                turn_input=AgentTurnInput(
                    business_id=biz.id,
                    channel=ChannelType.WEB,
                    message="Yes, cancel it",
                    conversation_id=conv.id,
                    history=[ChatMessage.assistant(stage_cancel_out.response)],
                ),
                agent_config=AgentConfig(business_id=biz.id, chat_enabled=True),
                business=biz,
            )
            assert cancel_out.metadata["booking_action_confirmed"] is True

            refreshed = await appointment_repository.get_by_id(
                db, business_id=biz.id, appointment_id=cust_appt.id
            )
            assert refreshed is not None
            assert refreshed.status == "cancelled"

            with pytest.raises(ChatDisabledError):
                await AIOrchestrator(llm_provider=ScriptedLLMProvider([])).handle_turn(
                    db,
                    turn_input=AgentTurnInput(
                        business_id=biz.id,
                        channel=ChannelType.WEB,
                        message="I want to book an appointment",
                        conversation_id=conv.id,
                    ),
                    agent_config=AgentConfig(business_id=biz.id, chat_enabled=False),
                    business=biz,
                )
    finally:
        await _cleanup_biz(biz.id)


# ---------------------------------------------------------------------------
# 4. Urdu Finalized Routing & Rejection Followed by Unrelated FAQ / Lead Intent
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_urdu_finalized_routing_and_rejection_followed_by_faq_or_lead():
    # Urdu finalized booking confirmations must close pending booking follow-up state
    for ur_finalized in (
        "آپ کی اپائنٹمنٹ جمعہ سہ پہر 3 بجے کنفرم ہو گئی ہے۔",
        "آپ کی اپائنٹمنٹ منسوخ کر دی گئی ہے۔",
        "Aap ki appointment confirm ho gayi hai.",
    ):
        ur_finished_history = [
            ChatMessage.user("جی ہاں، تصدیق کر دیں"),
            ChatMessage.assistant(ur_finalized),
        ]
        assert detect_intent_with_context("جی", history=ur_finished_history) == IntentType.UNKNOWN
        assert detect_intent_with_context("جی ہاں", history=ur_finished_history) == IntentType.UNKNOWN
        assert detect_intent_with_context("theek hai", history=ur_finished_history) == IntentType.UNKNOWN
        assert detect_intent_with_context("2 PM", history=ur_finished_history) == IntentType.UNKNOWN
        assert detect_intent_with_context("hello", history=ur_finished_history) == IntentType.GENERAL
        assert detect_intent_with_context("سلام", history=ur_finished_history) == IntentType.GENERAL

    # Active pending Urdu staged summary still routes confirmation replies to APPOINTMENT,
    # while FAQ and Lead priorities remain intact
    ur_pending_history = [
        ChatMessage.user("جمعہ 3 بجے اپائنٹمنٹ بک کرنی ہے"),
        ChatMessage.assistant(
            "اس اپائنٹمنٹ کی تصدیق کے لیے براہ کرم 'جی ہاں' یا 'تصدیق' لکھیں: "
            "Friday, 2030-01-04 at 03:00 PM (Asia/Karachi)، دورانیہ: 30 منٹ، نام: علی خان۔"
        ),
    ]
    assert detect_intent_with_context("جی ہاں", history=ur_pending_history) == IntentType.APPOINTMENT
    assert detect_intent_with_context("تصدیق کر دیں", history=ur_pending_history) == IntentType.APPOINTMENT
    assert detect_intent_with_context("آپ کی پالیسی کیا ہے؟", history=ur_pending_history) == IntentType.FAQ
    assert detect_intent_with_context("فیس کتنی ہے؟", history=ur_pending_history) == IntentType.LEAD
    assert (
        detect_intent_with_context("Please call me back about consultation fees", history=ur_pending_history)
        == IntentType.LEAD
    )

    # Multi-turn check: staged booking rejected & cleared, then unrelated FAQ & Lead turns preserve priority
    friday = _next_weekday(4)
    friday_3pm_iso = _local_iso(friday, 15, 0)
    biz, conv = await _setup_biz_and_conv()
    redis = get_redis_client()
    redis_key = f"{BOOKING_PROPOSAL_KEY_PREFIX}:{biz.id}:{conv.id}"

    try:
        async with async_session_factory() as db:
            # Stage a pending proposal first
            await message_repository.create_message(
                db,
                conversation_id=conv.id,
                business_id=biz.id,
                role=MessageRole.USER.value,
                content="I want to book an appointment Friday at 3 PM, Ali Khan, +923001234567",
            )
            await db.commit()

            stage_out = await AIOrchestrator(
                llm_provider=ScriptedLLMProvider(
                    [
                        LLMResponse(
                            content=None,
                            tool_calls=[
                                ToolCall(
                                    id="call_stage_for_reject",
                                    function=ToolCallFunction(
                                        name="create_appointment",
                                        arguments=json.dumps(
                                            {
                                                "customer_name": "Ali Khan",
                                                "customer_phone": "+923001234567",
                                                "scheduled_at": friday_3pm_iso,
                                                "duration_minutes": 30,
                                                "service": "Consultation",
                                                "customer_confirmed": False,
                                            }
                                        ),
                                    ),
                                )
                            ],
                        ),
                        LLMResponse(content="staged"),
                    ]
                )
            ).handle_turn(
                db,
                turn_input=AgentTurnInput(
                    business_id=biz.id,
                    channel=ChannelType.WEB,
                    message="I want to book an appointment Friday at 3 PM, Ali Khan, +923001234567",
                    conversation_id=conv.id,
                ),
                agent_config=AgentConfig(business_id=biz.id, chat_enabled=True, lead_enabled=True),
                business=biz,
            )
            assert stage_out.metadata["booking_proposal_staged"] is True
            assert await redis.get(redis_key) is not None

            # Customer rejects and switches to unrelated FAQ in the same message
            faq_after_reject = await AIOrchestrator(
                llm_provider=ScriptedLLMProvider(
                    [LLMResponse(content="Our clinic accepts refunds within 48 hours.")]
                )
            ).handle_turn(
                db,
                turn_input=AgentTurnInput(
                    business_id=biz.id,
                    channel=ChannelType.WEB,
                    message="No thanks, what is your refund policy?",
                    conversation_id=conv.id,
                    history=[ChatMessage.assistant(stage_out.response)],
                ),
                agent_config=AgentConfig(business_id=biz.id, chat_enabled=True, lead_enabled=True),
                business=biz,
            )
            assert faq_after_reject.intent == IntentType.FAQ
            assert faq_after_reject.agent == AgentType.CHAT
            assert await redis.get(redis_key) is None

            # Stage again, then customer rejects in Urdu and asks for a Lead callback
            await AIOrchestrator(
                llm_provider=ScriptedLLMProvider(
                    [
                        LLMResponse(
                            content=None,
                            tool_calls=[
                                ToolCall(
                                    id="call_stage_for_lead_reject",
                                    function=ToolCallFunction(
                                        name="create_appointment",
                                        arguments=json.dumps(
                                            {
                                                "customer_name": "Ali Khan",
                                                "customer_phone": "+923001234567",
                                                "scheduled_at": friday_3pm_iso,
                                                "duration_minutes": 30,
                                                "service": "Consultation",
                                                "customer_confirmed": False,
                                            }
                                        ),
                                    ),
                                )
                            ],
                        ),
                        LLMResponse(content="staged"),
                    ]
                )
            ).handle_turn(
                db,
                turn_input=AgentTurnInput(
                    business_id=biz.id,
                    channel=ChannelType.WEB,
                    message="Please book an appointment Friday at 3 PM again, Ali Khan, +923001234567",
                    conversation_id=conv.id,
                ),
                agent_config=AgentConfig(business_id=biz.id, chat_enabled=True, lead_enabled=True),
                business=biz,
            )
            assert await redis.get(redis_key) is not None

            lead_after_reject = await AIOrchestrator(
                llm_provider=ScriptedLLMProvider(
                    [
                        LLMResponse(
                            content=None,
                            tool_calls=[
                                ToolCall(
                                    id="call_lead_capture",
                                    function=ToolCallFunction(
                                        name="create_lead",
                                        arguments=json.dumps(
                                            {
                                                "name": "Ali Khan",
                                                "contact": "+923001234567",
                                                "need": "Consultation fee callback instead of booking",
                                                "asked_pricing_or_quote": True,
                                            }
                                        ),
                                    ),
                                )
                            ],
                        ),
                        LLMResponse(content="ہماری ٹیم جلد آپ سے رابطہ کرے گی۔"),
                    ]
                )
            ).handle_turn(
                db,
                turn_input=AgentTurnInput(
                    business_id=biz.id,
                    channel=ChannelType.WEB,
                    message="نہیں، مجھے کال کریں فیس بتانے کے لیے",
                    conversation_id=conv.id,
                    history=[ChatMessage.assistant(stage_out.response)],
                ),
                agent_config=AgentConfig(business_id=biz.id, chat_enabled=True, lead_enabled=True),
                business=biz,
            )
            assert lead_after_reject.intent == IntentType.LEAD
            assert lead_after_reject.agent == AgentType.LEAD
            assert lead_after_reject.metadata["lead_action_confirmed"] is True
            assert await redis.get(redis_key) is None
    finally:
        await redis.delete(redis_key)
        await _cleanup_biz(biz.id)


# ---------------------------------------------------------------------------
# 5. End-to-End Public Web Chat HTTP Two-Turn Booking Integration
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_public_web_chat_http_two_turn_booking_and_persisted_appointment(
    async_client: AsyncClient,
    monkeypatch,
):
    """Tests full POST /api/v1/chat/messages -> ChatService -> AIOrchestrator -> BookingAgent -> DB."""
    widget_secret = "super-secret-widget-signing-key-for-tests-32b!"
    allowed_origin = "https://client.example.com"
    monkeypatch.setattr(settings, "WIDGET_TOKEN_SECRET", widget_secret)

    friday = _next_weekday(4)
    friday_3pm_iso = _local_iso(friday, 15, 0)

    async with async_session_factory() as db:
        biz = Business(
            name="HTTP WebChat Booking Biz",
            slug=f"http-webchat-book-{uuid.uuid4().hex[:8]}",
            allowed_origins=[allowed_origin],
            is_active=True,
            timezone="Asia/Karachi",
            operating_hours=_open_all_days(),
            default_appointment_duration_minutes=30,
        )
        db.add(biz)
        await db.commit()
        await db.refresh(biz)

    widget_token = generate_widget_token(
        business_id=biz.id,
        secret=widget_secret,
        origin=allowed_origin,
        token_version=1,
    )
    valid_headers = {
        "X-Widget-Token": widget_token,
        "Origin": allowed_origin,
    }
    redis = get_redis_client()

    # Scripted provider handles Turn 1 (availability + stage Friday 3 PM) & Turn 2 (confirm Friday 3 PM)
    scripted_provider = ScriptedLLMProvider(
        [
            LLMResponse(
                content=None,
                tool_calls=[
                    ToolCall(
                        id="http_avail_fri",
                        function=ToolCallFunction(
                            name="check_appointment_availability",
                            arguments=json.dumps({"date": friday.isoformat()}),
                        ),
                    ),
                    ToolCall(
                        id="http_stage_fri",
                        function=ToolCallFunction(
                            name="create_appointment",
                            arguments=json.dumps(
                                {
                                    "customer_name": "Ali Khan",
                                    "customer_phone": "+923001234567",
                                    "scheduled_at": friday_3pm_iso,
                                    "duration_minutes": 30,
                                    "service": "Consultation",
                                    "customer_confirmed": False,
                                }
                            ),
                        ),
                    ),
                ],
            ),
            LLMResponse(content="Do you want Saturday 5 PM instead?"),
            LLMResponse(
                content=None,
                tool_calls=[
                    ToolCall(
                        id="http_confirm_fri",
                        function=ToolCallFunction(
                            name="create_appointment",
                            arguments=json.dumps(
                                {
                                    "customer_name": "Ali Khan",
                                    "customer_phone": "+923001234567",
                                    "scheduled_at": friday_3pm_iso,
                                    "duration_minutes": 30,
                                    "service": "Consultation",
                                    "customer_confirmed": True,
                                }
                            ),
                        ),
                    )
                ],
            ),
            LLMResponse(content="Your appointment is confirmed for Friday at 3:00 PM."),
        ]
    )
    monkeypatch.setattr(chat_service, "_orchestrator", AIOrchestrator(llm_provider=scripted_provider))

    try:
        # Disallowed origin rejected at HTTP boundary (403) without reaching orchestrator
        bad_origin_res = await async_client.post(
            "/api/v1/chat/messages",
            json={
                "message": "I want to book Friday at 3 PM",
                "request_id": str(uuid.uuid4()),
            },
            headers={"X-Widget-Token": widget_token, "Origin": "https://evil.example.com"},
        )
        assert bad_origin_res.status_code == 403

        # Turn 1: Valid widget POST starts conversation and stages server-authored Friday 3 PM summary
        turn1_res = await async_client.post(
            "/api/v1/chat/messages",
            json={
                "message": "I want to book an appointment Friday at 3 PM, Ali Khan, +923001234567",
                "request_id": str(uuid.uuid4()),
            },
            headers=valid_headers,
        )
        assert turn1_res.status_code == 200, turn1_res.text
        turn1_data = turn1_res.json()
        conv_id = uuid.UUID(turn1_data["conversation_id"])
        assert turn1_data["message"]["role"] == "assistant"
        assert "03:00 PM" in turn1_data["message"]["content"]
        assert "Friday" in turn1_data["message"]["content"]
        assert "Saturday" not in turn1_data["message"]["content"]
        assert "+923001234567" not in turn1_data["message"]["content"]

        proposal_key = f"{BOOKING_PROPOSAL_KEY_PREFIX}:{biz.id}:{conv_id}"
        ttl_remaining = await redis.ttl(proposal_key)
        assert 0 < ttl_remaining <= 900

        async with async_session_factory() as db:
            appts_after_t1 = await appointment_repository.list_by_conversation(
                db, business_id=biz.id, conversation_id=conv_id
            )
            assert appts_after_t1 == []

        # Turn 2: Customer confirms via HTTP POST -> ChatService reloads Turn 1 history,
        # BookingAgent verifies HMAC & consumes proposal atomically, Appointment persisted in DB
        turn2_res = await async_client.post(
            "/api/v1/chat/messages",
            json={
                "conversation_id": str(conv_id),
                "message": "Yes, confirm",
                "request_id": str(uuid.uuid4()),
            },
            headers=valid_headers,
        )
        assert turn2_res.status_code == 200, turn2_res.text
        turn2_data = turn2_res.json()
        assert turn2_data["conversation_id"] == str(conv_id)
        assert turn2_data["message"]["role"] == "assistant"
        assert "confirmed" in turn2_data["message"]["content"].lower()
        assert await redis.get(proposal_key) is None

        async with async_session_factory() as db:
            persisted_appts = await appointment_repository.list_by_conversation(
                db, business_id=biz.id, conversation_id=conv_id
            )
            assert len(persisted_appts) == 1
            appt = persisted_appts[0]
            assert appt.status == "confirmed"
            assert appt.customer_name == "Ali Khan"
            assert appt.customer_phone == "+923001234567"
            assert appt.duration_minutes == 30
            assert appt.service == "Consultation"
            assert appt.scheduled_at == datetime.fromisoformat(friday_3pm_iso).astimezone(
                ZoneInfo("UTC")
            )
    finally:
        for pattern in (f"lock:chat:{biz.id}:*", f"{BOOKING_PROPOSAL_KEY_PREFIX}:{biz.id}:*"):
            keys = await redis.keys(pattern)
            if keys:
                await redis.delete(*keys)
        await _cleanup_biz(biz.id)


@pytest.mark.asyncio
async def test_iteration_limit_with_staged_proposal_skips_extra_llm_call_and_preserves_roman_urdu():
    """Hitting max_tool_iterations after staging returns server prompt without extra Option A call."""
    monday = _next_weekday(0)
    monday_2pm_iso = _local_iso(monday, 14, 0)
    biz, conv = await _setup_biz_and_conv()

    try:
        # Provider takes 2 tool iterations (matching max_tool_iterations=2) and never sends final text
        turn1_provider = ScriptedLLMProvider(
            [
                LLMResponse(
                    content=None,
                    tool_calls=[
                        ToolCall(
                            id="call_avail_mon",
                            function=ToolCallFunction(
                                name="check_appointment_availability",
                                arguments=json.dumps({"date": monday.isoformat()}),
                            ),
                        )
                    ],
                ),
                LLMResponse(
                    content=None,
                    tool_calls=[
                        ToolCall(
                            id="call_stage_mon",
                            function=ToolCallFunction(
                                name="create_appointment",
                                arguments=json.dumps(
                                    {
                                        "customer_name": "Bilal Ahmed",
                                        "customer_phone": "+923001112233",
                                        "scheduled_at": monday_2pm_iso,
                                        "duration_minutes": 30,
                                        "service": "Consultation",
                                        "customer_confirmed": False,
                                    }
                                ),
                            ),
                        )
                    ],
                ),
                # Should NOT be consumed because staged proposal short-circuits Option A LLM round-trip
                LLMResponse(content="EXTRA_UNNEEDED_LLM_CALL"),
            ]
        )

        async with async_session_factory() as db:
            msg1 = "Kal Monday 2 baje appointment book kar dein, Bilal Ahmed, +923001112233"
            await message_repository.create_message(
                db,
                conversation_id=conv.id,
                business_id=biz.id,
                role=MessageRole.USER.value,
                content=msg1,
            )
            await db.commit()

            out1 = await AIOrchestrator(
                llm_provider=turn1_provider,
                max_tool_iterations=2,
            ).handle_turn(
                db,
                turn_input=AgentTurnInput(
                    business_id=biz.id,
                    channel=ChannelType.WEB,
                    message=msg1,
                    conversation_id=conv.id,
                ),
                agent_config=AgentConfig(business_id=biz.id, chat_enabled=True),
                business=biz,
            )

            assert out1.language == LanguageCode.MIXED
            assert out1.agent == AgentType.BOOKING
            assert out1.metadata["booking_proposal_staged"] is True
            assert "Is appointment ko confirm karne ke liye" in out1.response
            assert len(turn1_provider.recorded_messages) == 2

        # Turn 2: Short Roman Urdu confirmation ("Ji haan") stays MIXED and books appointment
        turn2_provider = ScriptedLLMProvider(
            [
                LLMResponse(
                    content=None,
                    tool_calls=[
                        ToolCall(
                            id="call_confirm_mon",
                            function=ToolCallFunction(
                                name="create_appointment",
                                arguments=json.dumps(
                                    {
                                        "customer_name": "Bilal Ahmed",
                                        "customer_phone": "+923001112233",
                                        "scheduled_at": monday_2pm_iso,
                                        "duration_minutes": 30,
                                        "service": "Consultation",
                                        "customer_confirmed": True,
                                    }
                                ),
                            ),
                        )
                    ],
                ),
                LLMResponse(content="Ji, aap ki appointment confirm ho gayi hai."),
            ]
        )

        async with async_session_factory() as db:
            await message_repository.create_message(
                db,
                conversation_id=conv.id,
                business_id=biz.id,
                role=MessageRole.USER.value,
                content="Ji haan",
            )
            await db.commit()

            out2 = await AIOrchestrator(llm_provider=turn2_provider).handle_turn(
                db,
                turn_input=AgentTurnInput(
                    business_id=biz.id,
                    channel=ChannelType.WEB,
                    message="Ji haan",
                    conversation_id=conv.id,
                    history=[
                        ChatMessage.user(msg1),
                        ChatMessage.assistant(out1.response),
                    ],
                ),
                agent_config=AgentConfig(business_id=biz.id, chat_enabled=True),
                business=biz,
            )

            assert out2.language == LanguageCode.MIXED
            assert out2.agent == AgentType.BOOKING
            assert out2.metadata["booking_action_confirmed"] is True

            appts = await appointment_repository.list_by_conversation(
                db, business_id=biz.id, conversation_id=conv.id
            )
            assert len(appts) == 1
            assert appts[0].status == "confirmed"
    finally:
        await _cleanup_biz(biz.id)
