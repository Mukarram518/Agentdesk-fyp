"""Focused unit & security tests for Phase 9 Step 3 booking tools and HMAC confirmation binding."""

import asyncio
from datetime import date, datetime, timedelta, timezone
import json
from unittest.mock import AsyncMock, MagicMock
import uuid
from zoneinfo import ZoneInfo

from pydantic import SecretStr
import pytest
import pytest_asyncio
from redis.exceptions import ConnectionError as RedisConnectionError

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.core.redis import get_redis_client
from app.models import Appointment, Business, MessageRole
from app.models.business import WEEKDAY_KEYS, default_operating_hours
from app.orchestrator.prompts import format_booking_context
from app.orchestrator.schemas import AgentType, ChannelType
from app.repositories.conversation_repository import conversation_repository
from app.repositories.message_repository import message_repository
from app.services.appointment_service import appointment_service
from app.services.booking_confirmation import (
    BOOKING_PROPOSAL_KEY_PREFIX,
    BookingConfirmationUnavailableError,
    BookingProposalStore,
    PendingProposalSpec,
    verify_customer_booking_confirmation,
)
from app.tools.base import ToolExecutionContext
from app.tools.registry import AGENT_TOOL_ALLOWLISTS, create_tool_registry

settings = get_settings()
TEST_BOOKING_HMAC_SECRET = "test_booking_confirmation_hmac_secret_min_32_chars_0123456789"


@pytest_asyncio.fixture(autouse=True)
async def setup_booking_confirmation_test_env(monkeypatch):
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


def _next_weekday(target_weekday: int, days_min: int = 3, tz_name: str = "Asia/Karachi") -> date:
    d = (datetime.now(ZoneInfo(tz_name)) + timedelta(days=days_min)).date()
    while d.weekday() != target_weekday:
        d += timedelta(days=1)
    return d


def _open_all_days() -> dict:
    hours = default_operating_hours()
    for day in WEEKDAY_KEYS:
        hours[day] = {"is_open": True, "intervals": [{"open": "09:00", "close": "19:00"}]}
    return hours


def _local_dt(target_date: date, hour: int, minute: int = 0) -> datetime:
    return datetime(
        target_date.year,
        target_date.month,
        target_date.day,
        hour,
        minute,
        tzinfo=ZoneInfo("Asia/Karachi"),
    )


async def _create_biz_and_conv():
    async with async_session_factory() as db:
        biz = Business(
            name="Booking Confirm Security Biz",
            slug=f"book-sec-{uuid.uuid4().hex[:8]}",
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
# 1. Registry, Permissions & Strict Argument Validation
# ---------------------------------------------------------------------------


def test_booking_tools_registered_and_strictly_allowlisted():
    registry = create_tool_registry()
    tool_names = {t.name for t in registry.list_tools()}
    assert {
        "check_appointment_availability",
        "create_appointment",
        "reschedule_appointment",
        "cancel_appointment",
    }.issubset(tool_names)

    assert AGENT_TOOL_ALLOWLISTS[AgentType.BOOKING] == frozenset(
        {
            "search_knowledge",
            "check_appointment_availability",
            "create_appointment",
            "reschedule_appointment",
            "cancel_appointment",
        }
    )

    for forbidden in (AgentType.CHAT, AgentType.LEAD, AgentType.VOICE):
        for tool_name in (
            "check_appointment_availability",
            "create_appointment",
            "reschedule_appointment",
            "cancel_appointment",
        ):
            assert tool_name not in AGENT_TOOL_ALLOWLISTS[forbidden]


@pytest.mark.asyncio
async def test_other_agents_cannot_execute_booking_tools():
    registry = create_tool_registry()
    mock_db = MagicMock()
    for agent_type in (AgentType.CHAT, AgentType.LEAD, AgentType.VOICE):
        ctx = ToolExecutionContext(
            db=mock_db,
            business_id=uuid.uuid4(),
            agent_type=agent_type,
            channel=ChannelType.WEB,
            conversation_id=uuid.uuid4(),
            latest_user_message="Yes, confirm it",
            turn_nonce=uuid.uuid4().hex,
        )
        res = await registry.execute_tool(
            name="create_appointment",
            raw_arguments={
                "customer_name": "Ali Khan",
                "customer_phone": "+923001234567",
                "scheduled_at": "2030-01-01T10:00:00+05:00",
                "customer_confirmed": True,
            },
            context=ctx,
        )
        assert res.success is False
        assert res.error_code == "TOOL_UNAUTHORIZED"


@pytest.mark.asyncio
async def test_booking_tools_reject_injected_fields_naive_datetimes_and_non_bool():
    registry = create_tool_registry()
    mock_db = MagicMock()
    ctx = ToolExecutionContext(
        db=mock_db,
        business_id=uuid.uuid4(),
        agent_type=AgentType.BOOKING,
        channel=ChannelType.WEB,
        conversation_id=uuid.uuid4(),
        latest_user_message="Yes, confirm it",
        turn_nonce=uuid.uuid4().hex,
    )

    for injected_key, injected_val in (
        ("business_id", str(uuid.uuid4())),
        ("conversation_id", str(uuid.uuid4())),
        ("status", "confirmed"),
        ("google_event_id", "evt_123"),
    ):
        res = await registry.execute_tool(
            name="create_appointment",
            raw_arguments={
                "customer_name": "Ali Khan",
                "customer_phone": "+923001234567",
                "scheduled_at": "2030-01-01T10:00:00+05:00",
                "customer_confirmed": True,
                injected_key: injected_val,
            },
            context=ctx,
        )
        assert res.success is False
        assert res.error_code == "TOOL_VALIDATION_ERROR"

    naive_res = await registry.execute_tool(
        name="create_appointment",
        raw_arguments={
            "customer_name": "Ali Khan",
            "customer_phone": "+923001234567",
            "scheduled_at": "2030-01-01T10:00:00",
            "customer_confirmed": True,
        },
        context=ctx,
    )
    assert naive_res.success is False
    assert naive_res.error_code == "TOOL_VALIDATION_ERROR"

    str_confirm_res = await registry.execute_tool(
        name="create_appointment",
        raw_arguments={
            "customer_name": "Ali Khan",
            "customer_phone": "+923001234567",
            "scheduled_at": "2030-01-01T10:00:00+05:00",
            "customer_confirmed": "true",
        },
        context=ctx,
    )
    assert str_confirm_res.success is False
    assert str_confirm_res.error_code == "TOOL_VALIDATION_ERROR"

    no_conv_ctx = ToolExecutionContext(
        db=mock_db,
        business_id=uuid.uuid4(),
        agent_type=AgentType.BOOKING,
        channel=ChannelType.WEB,
        conversation_id=None,
        latest_user_message="Yes, confirm",
        turn_nonce=uuid.uuid4().hex,
    )
    no_conv_res = await registry.execute_tool(
        name="create_appointment",
        raw_arguments={
            "customer_name": "Ali Khan",
            "customer_phone": "+923001234567",
            "scheduled_at": "2030-01-01T10:00:00+05:00",
            "customer_confirmed": True,
        },
        context=no_conv_ctx,
    )
    assert no_conv_res.success is False
    assert no_conv_res.error_code == "CONVERSATION_REQUIRED"


# ---------------------------------------------------------------------------
# 2. HMAC Binding, Tampering, Replay, Expiry, Outage & DB Snapshot Security
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_hmac_binding_rejects_mismatched_slot_duration_service_contact_name_and_replay():
    biz, conv = await _create_biz_and_conv()
    friday = _next_weekday(4)
    saturday = friday + timedelta(days=1)
    friday_3pm = _local_dt(friday, 15, 0)
    saturday_5pm = _local_dt(saturday, 17, 0)

    try:
        registry = create_tool_registry()

        # Verify Redis record contains HMAC signature and zero secret / zero raw phone or email PII
        async with async_session_factory() as db:
            turn1_ctx = ToolExecutionContext(
                db=db,
                business_id=biz.id,
                agent_type=AgentType.BOOKING,
                channel=ChannelType.WEB,
                conversation_id=conv.id,
                latest_user_message="Please check Friday 3 PM for Ali Khan",
                turn_nonce="turn_1",
            )
            stage_res = await registry.execute_tool(
                name="create_appointment",
                raw_arguments={
                    "customer_name": "Ali Khan",
                    "customer_phone": "+923001234567",
                    "scheduled_at": friday_3pm.isoformat(),
                    "duration_minutes": 30,
                    "service": "Consultation",
                    "customer_confirmed": False,
                },
                context=turn1_ctx,
            )
            assert stage_res.success is False
            assert stage_res.error_code == "CUSTOMER_CONFIRMATION_REQUIRED"
            assert stage_res.metadata["proposal_staged"] is True

            # Same-turn double call blocked even if LLM sets customer_confirmed=True
            same_turn_res = await registry.execute_tool(
                name="create_appointment",
                raw_arguments={
                    "customer_name": "Ali Khan",
                    "customer_phone": "+923001234567",
                    "scheduled_at": friday_3pm.isoformat(),
                    "duration_minutes": 30,
                    "service": "Consultation",
                    "customer_confirmed": True,
                },
                context=turn1_ctx,
            )
            assert same_turn_res.success is False
            assert same_turn_res.error_code == "CUSTOMER_CONFIRMATION_REQUIRED"

        redis = get_redis_client()
        raw_redis = await redis.get(f"{BOOKING_PROPOSAL_KEY_PREFIX}:{biz.id}:{conv.id}")
        assert raw_redis is not None
        assert TEST_BOOKING_HMAC_SECRET not in raw_redis
        assert "+923001234567" not in raw_redis
        assert "Ali Khan" not in raw_redis
        parsed_redis = json.loads(raw_redis)
        assert set(parsed_redis.keys()) == {
            "v",
            "proposal_id",
            "action",
            "created_turn_nonce",
            "hmac",
        }
        assert len(parsed_redis["hmac"]) == 64

        # Cross-conversation & cross-tenant attempts cannot consume Friday 3 PM proposal
        async with async_session_factory() as db:
            other_conv = await conversation_repository.create_conversation(db, business_id=biz.id)
            await db.commit()
            cross_conv_res = await registry.execute_tool(
                name="create_appointment",
                raw_arguments={
                    "customer_name": "Ali Khan",
                    "customer_phone": "+923001234567",
                    "scheduled_at": friday_3pm.isoformat(),
                    "duration_minutes": 30,
                    "service": "Consultation",
                    "customer_confirmed": True,
                },
                context=ToolExecutionContext(
                    db=db,
                    business_id=biz.id,
                    agent_type=AgentType.BOOKING,
                    channel=ChannelType.WEB,
                    conversation_id=other_conv.id,
                    latest_user_message="Yes",
                    turn_nonce="turn_2_other",
                ),
            )
            assert cross_conv_res.success is False
            assert cross_conv_res.error_code == "CUSTOMER_CONFIRMATION_REQUIRED"

        # Tampering with ANY bound detail in Turn 2 (Saturday 5 PM, duration, service, contact, name) rejects and invalidates
        tamper_cases = [
            {"scheduled_at": saturday_5pm.isoformat()},
            {"duration_minutes": 60},
            {"service": "Root Canal"},
            {"customer_phone": "+923009998877"},
            {"customer_name": "Imposter User"},
        ]
        for idx, overrides in enumerate(tamper_cases):
            # Re-stage Friday 3 PM before each tamper probe
            async with async_session_factory() as db:
                await registry.execute_tool(
                    name="create_appointment",
                    raw_arguments={
                        "customer_name": "Ali Khan",
                        "customer_phone": "+923001234567",
                        "scheduled_at": friday_3pm.isoformat(),
                        "duration_minutes": 30,
                        "service": "Consultation",
                        "customer_confirmed": False,
                    },
                    context=ToolExecutionContext(
                        db=db,
                        business_id=biz.id,
                        agent_type=AgentType.BOOKING,
                        channel=ChannelType.WEB,
                        conversation_id=conv.id,
                        latest_user_message="Propose Friday 3 PM",
                        turn_nonce=f"stage_before_tamper_{idx}",
                    ),
                )
                tampered_args = {
                    "customer_name": "Ali Khan",
                    "customer_phone": "+923001234567",
                    "scheduled_at": friday_3pm.isoformat(),
                    "duration_minutes": 30,
                    "service": "Consultation",
                    "customer_confirmed": True,
                    **overrides,
                }
                tamper_res = await registry.execute_tool(
                    name="create_appointment",
                    raw_arguments=tampered_args,
                    context=ToolExecutionContext(
                        db=db,
                        business_id=biz.id,
                        agent_type=AgentType.BOOKING,
                        channel=ChannelType.WEB,
                        conversation_id=conv.id,
                        latest_user_message="Yes",
                        turn_nonce=f"tamper_turn_{idx}",
                    ),
                )
                assert tamper_res.success is False
                assert tamper_res.error_code == "CONFIRMATION_PROPOSAL_MISMATCH"

        # Re-stage Friday 3 PM, confirm properly in Turn 2 -> succeeds, and Turn 3 replay fails
        async with async_session_factory() as db:
            await registry.execute_tool(
                name="create_appointment",
                raw_arguments={
                    "customer_name": "Ali Khan",
                    "customer_phone": "+923001234567",
                    "scheduled_at": friday_3pm.isoformat(),
                    "duration_minutes": 30,
                    "service": "Consultation",
                    "customer_confirmed": False,
                },
                context=ToolExecutionContext(
                    db=db,
                    business_id=biz.id,
                    agent_type=AgentType.BOOKING,
                    channel=ChannelType.WEB,
                    conversation_id=conv.id,
                    latest_user_message="Propose Friday 3 PM",
                    turn_nonce="stage_final",
                ),
            )
            ok_res = await registry.execute_tool(
                name="create_appointment",
                raw_arguments={
                    "customer_name": "Ali Khan",
                    "customer_phone": "+923001234567",
                    "scheduled_at": friday_3pm.isoformat(),
                    "duration_minutes": 30,
                    "service": "Consultation",
                    "customer_confirmed": True,
                },
                context=ToolExecutionContext(
                    db=db,
                    business_id=biz.id,
                    agent_type=AgentType.BOOKING,
                    channel=ChannelType.WEB,
                    conversation_id=conv.id,
                    latest_user_message="Yes",
                    turn_nonce="confirm_final",
                ),
            )
            assert ok_res.success is True
            assert ok_res.data["status"] == "confirmed"

            # Redis key was consumed atomically
            assert await redis.get(f"{BOOKING_PROPOSAL_KEY_PREFIX}:{biz.id}:{conv.id}") is None

            # Replay attempt on Turn 3 fails closed at tool level (slot is already booked) and store level
            replay_res = await registry.execute_tool(
                name="create_appointment",
                raw_arguments={
                    "customer_name": "Ali Khan",
                    "customer_phone": "+923001234567",
                    "scheduled_at": friday_3pm.isoformat(),
                    "duration_minutes": 30,
                    "service": "Consultation",
                    "customer_confirmed": True,
                },
                context=ToolExecutionContext(
                    db=db,
                    business_id=biz.id,
                    agent_type=AgentType.BOOKING,
                    channel=ChannelType.WEB,
                    conversation_id=conv.id,
                    latest_user_message="Yes",
                    turn_nonce="replay_turn_3",
                ),
            )
            assert replay_res.success is False
            assert replay_res.error_code == "SLOT_CONFLICT"
            assert await redis.get(f"{BOOKING_PROPOSAL_KEY_PREFIX}:{biz.id}:{conv.id}") is None

            # Store-level replay check: consumed proposal cannot authorize again even for same spec
            replay_resolution = await BookingProposalStore().verify_and_consume_or_stage(
                db=db,
                spec=PendingProposalSpec(
                    business_id=biz.id,
                    conversation_id=conv.id,
                    action="create",
                    timezone=biz.timezone,
                    customer_name="Ali Khan",
                    customer_phone="+923001234567",
                    customer_email=None,
                    scheduled_at_utc=friday_3pm.astimezone(timezone.utc),
                    duration_minutes=30,
                    service="Consultation",
                ),
                current_turn_nonce="replay_turn_3",
                latest_user_message="Yes",
                llm_confirmed_flag=True,
            )
            assert replay_resolution.authorized is False
            assert replay_resolution.status == "staged"
    finally:
        await _cleanup_biz(biz.id)


@pytest.mark.asyncio
async def test_changed_existing_appointment_and_consumed_db_failure_behavior(monkeypatch):
    biz, conv = await _create_biz_and_conv()
    friday = _next_weekday(4)
    slot_10 = _local_dt(friday, 10, 0)
    slot_14 = _local_dt(friday, 14, 0)
    slot_16 = _local_dt(friday, 16, 0)

    try:
        registry = create_tool_registry()
        async with async_session_factory() as db:
            appt = await appointment_service.create_customer_appointment(
                db,
                business_id=biz.id,
                conversation_id=conv.id,
                customer_name="Sana Tariq",
                customer_email="sana@example.com",
                scheduled_at=slot_10,
                service="Initial Consult",
            )
            await db.commit()

            # Stage reschedule proposal (10:00 -> 14:00)
            stage_res = await registry.execute_tool(
                name="reschedule_appointment",
                raw_arguments={
                    "appointment_id": str(appt.id),
                    "new_scheduled_at": slot_14.isoformat(),
                    "customer_email": "sana@example.com",
                    "customer_confirmed": False,
                },
                context=ToolExecutionContext(
                    db=db,
                    business_id=biz.id,
                    agent_type=AgentType.BOOKING,
                    channel=ChannelType.WEB,
                    conversation_id=conv.id,
                    latest_user_message="Can I reschedule?",
                    turn_nonce="resched_stage_1",
                ),
            )
            assert stage_res.error_code == "CUSTOMER_CONFIRMATION_REQUIRED"

            # Owner modifies the existing appointment behind the scenes before Turn 2 confirmation!
            appt.service = "Changed By Owner"
            await db.commit()
            await db.refresh(appt)

            changed_res = await registry.execute_tool(
                name="reschedule_appointment",
                raw_arguments={
                    "appointment_id": str(appt.id),
                    "new_scheduled_at": slot_14.isoformat(),
                    "customer_email": "sana@example.com",
                    "customer_confirmed": True,
                },
                context=ToolExecutionContext(
                    db=db,
                    business_id=biz.id,
                    agent_type=AgentType.BOOKING,
                    channel=ChannelType.WEB,
                    conversation_id=conv.id,
                    latest_user_message="Yes confirm",
                    turn_nonce="resched_confirm_after_change",
                ),
            )
            assert changed_res.success is False
            assert changed_res.error_code == "CONFIRMATION_PROPOSAL_MISMATCH"

            # Now test DB failure AFTER proposal consumption: proposal MUST NOT be restored!
            # Stage a fresh create proposal for 16:00
            await registry.execute_tool(
                name="create_appointment",
                raw_arguments={
                    "customer_name": "Race User",
                    "customer_phone": "+923001112233",
                    "scheduled_at": slot_16.isoformat(),
                    "customer_confirmed": False,
                },
                context=ToolExecutionContext(
                    db=db,
                    business_id=biz.id,
                    agent_type=AgentType.BOOKING,
                    channel=ChannelType.WEB,
                    conversation_id=conv.id,
                    latest_user_message="Propose 4 PM",
                    turn_nonce="stage_before_db_fail",
                ),
            )

            # Force DB mutation to raise AppointmentConflictError on create_customer_appointment
            # while preconditions still passed (simulating concurrent race after proposal consumption)
            from app.services.appointment_service import AppointmentConflictError

            monkeypatch.setattr(
                appointment_service,
                "create_customer_appointment",
                AsyncMock(side_effect=AppointmentConflictError()),
            )

            fail_res = await registry.execute_tool(
                name="create_appointment",
                raw_arguments={
                    "customer_name": "Race User",
                    "customer_phone": "+923001112233",
                    "scheduled_at": slot_16.isoformat(),
                    "customer_confirmed": True,
                },
                context=ToolExecutionContext(
                    db=db,
                    business_id=biz.id,
                    agent_type=AgentType.BOOKING,
                    channel=ChannelType.WEB,
                    conversation_id=conv.id,
                    latest_user_message="Yes confirm 4 PM",
                    turn_nonce="confirm_during_db_fail",
                ),
            )
            assert fail_res.success is False
            assert fail_res.error_code == "SLOT_CONFLICT"

            # Verify proposal was consumed and NOT restored in Redis
            redis = get_redis_client()
            assert await redis.get(f"{BOOKING_PROPOSAL_KEY_PREFIX}:{biz.id}:{conv.id}") is None
    finally:
        await _cleanup_biz(biz.id)


@pytest.mark.asyncio
async def test_redis_outage_weak_secret_and_expiry_fail_closed(monkeypatch):
    biz, conv = await _create_biz_and_conv()
    friday = _next_weekday(4)
    friday_3pm = _local_dt(friday, 15, 0)

    try:
        spec = PendingProposalSpec(
            business_id=biz.id,
            conversation_id=conv.id,
            action="create",
            timezone="Asia/Karachi",
            customer_name="Ali Khan",
            customer_phone="+923001234567",
            scheduled_at_utc=friday_3pm.astimezone(timezone.utc),
            duration_minutes=30,
        )

        # 1. Weak or missing HMAC secret fails closed
        monkeypatch.setattr(settings, "BOOKING_CONFIRMATION_HMAC_SECRET", SecretStr("short"))
        store = BookingProposalStore()
        with pytest.raises(BookingConfirmationUnavailableError):
            await store.stage_proposal(spec=spec, created_turn_nonce="t1")

        # 2. Redis outage fails closed
        monkeypatch.setattr(
            settings, "BOOKING_CONFIRMATION_HMAC_SECRET", SecretStr(TEST_BOOKING_HMAC_SECRET)
        )
        broken_redis = MagicMock()
        broken_redis.get = AsyncMock(side_effect=RedisConnectionError("Redis down"))
        broken_store = BookingProposalStore(redis_client=broken_redis)
        with pytest.raises(BookingConfirmationUnavailableError):
            await broken_store.verify_and_consume_or_stage(
                db=MagicMock(),
                spec=spec,
                current_turn_nonce="t2",
                latest_user_message="Yes",
                llm_confirmed_flag=True,
            )

        # 3. Expired proposal (missing/expired in Redis) re-stages rather than confirming
        ttl_res = await store.verify_and_consume_or_stage(
            db=MagicMock(),
            spec=spec,
            current_turn_nonce="t2",
            latest_user_message="Yes",
            llm_confirmed_flag=True,
        )
        assert ttl_res.authorized is False
        assert ttl_res.status == "staged"
    finally:
        await _cleanup_biz(biz.id)


# ---------------------------------------------------------------------------
# 3. Persisted Customer Text & Conflicting Details Verification
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_confirmation_verification_requires_actual_customer_message_and_rejects_conflicts():
    biz, conv = await _create_biz_and_conv()
    friday = _next_weekday(4)
    friday_3pm_utc = _local_dt(friday, 15, 0).astimezone(timezone.utc)

    try:
        async with async_session_factory() as db:
            user_q = await message_repository.create_message(
                db,
                conversation_id=conv.id,
                business_id=biz.id,
                role=MessageRole.USER.value,
                content="Is Friday 3 PM available?",
            )
            await message_repository.create_message(
                db,
                conversation_id=conv.id,
                business_id=biz.id,
                role=MessageRole.ASSISTANT.value,
                content="Yes, 3 PM is confirmed for you!",
                reply_to_id=user_q.id,
            )
            await db.commit()

            # Assistant message never confirms; question rejected
            q_res = await verify_customer_booking_confirmation(
                db=db,
                business_id=biz.id,
                conversation_id=conv.id,
                action="create",
                latest_user_message=None,
                llm_confirmed_flag=True,
                tz_name="Asia/Karachi",
                target_dt_utc=friday_3pm_utc,
                target_duration=30,
            )
            assert q_res.verified is False

            # Conflicting time/weekday/duration in customer reply rejected
            for conflict_text in (
                "Yes, confirm 4 PM",
                "Yes, Saturday works",
                "Yes, book 60 minutes",
            ):
                conflict_res = await verify_customer_booking_confirmation(
                    db=db,
                    business_id=biz.id,
                    conversation_id=conv.id,
                    action="create",
                    latest_user_message=conflict_text,
                    llm_confirmed_flag=True,
                    tz_name="Asia/Karachi",
                    target_dt_utc=friday_3pm_utc,
                    target_duration=30,
                )
                assert conflict_res.verified is False
                assert conflict_res.is_conflicting_detail is True

            # Matching explicit confirmation in EN, UR, and MIXED passes
            for ok_text in (
                "Yes, please confirm",
                "جی ہاں، تصدیق کر دیں",
                "Haan confirm kar dein",
            ):
                ok_res = await verify_customer_booking_confirmation(
                    db=db,
                    business_id=biz.id,
                    conversation_id=conv.id,
                    action="create",
                    latest_user_message=ok_text,
                    llm_confirmed_flag=True,
                    tz_name="Asia/Karachi",
                    target_dt_utc=friday_3pm_utc,
                    target_duration=30,
                )
                assert ok_res.verified is True
    finally:
        await _cleanup_biz(biz.id)


# ---------------------------------------------------------------------------
# 4. Booking Context PII Redaction Check
# ---------------------------------------------------------------------------


def test_format_booking_context_excludes_customer_phone_and_email():
    hours = default_operating_hours()
    hours[WEEKDAY_KEYS[0]] = {"is_open": True, "intervals": [{"open": "09:00", "close": "17:00"}]}
    biz = Business(
        name="Context Redact Biz",
        slug="context-redact",
        is_active=True,
        timezone="Asia/Karachi",
        operating_hours=hours,
        default_appointment_duration_minutes=45,
    )
    appt = Appointment(
        id=uuid.uuid4(),
        business_id=uuid.uuid4(),
        customer_name="Secret Customer",
        customer_phone="+923009998877",
        customer_email="secret.customer@example.com",
        scheduled_at=datetime(2030, 1, 7, 5, 0, tzinfo=timezone.utc),
        duration_minutes=45,
        service="Tax Consultation",
        status="confirmed",
    )

    xml_block = format_booking_context(
        business=biz,
        existing_appointments=[appt],
        now_utc=datetime(2030, 1, 6, 4, 0, tzinfo=timezone.utc),
    )

    assert "<booking_context>" in xml_block
    assert "Asia/Karachi" in xml_block
    assert "45 minutes" in xml_block
    assert str(appt.id) in xml_block
    assert "status=confirmed" in xml_block
    assert "Tax Consultation" in xml_block
    assert "+923009998877" not in xml_block
    assert "secret.customer@example.com" not in xml_block


@pytest.mark.asyncio
async def test_redis_proposal_minimization_and_safe_error_logging(caplog):
    """Redis proposal keys must hold only non-PII verification envelopes, never PII or summaries."""
    biz_id = uuid.uuid4()
    conv_id = uuid.uuid4()
    appt_id = uuid.uuid4()
    redis = get_redis_client()
    key = f"{BOOKING_PROPOSAL_KEY_PREFIX}:{biz_id}:{conv_id}"

    proposed_utc = datetime(2030, 2, 14, 10, 0, tzinfo=timezone.utc)
    existing_utc = datetime(2030, 2, 13, 9, 0, tzinfo=timezone.utc)
    updated_utc = datetime(2030, 2, 10, 8, 0, tzinfo=timezone.utc)

    store = BookingProposalStore()
    permitted_keys = {"v", "proposal_id", "action", "created_turn_nonce", "hmac"}
    sensitive_or_detail_tokens = [
        "Ayesha Siddiqui",
        "+923009988776",
        "ayesha.private@example.com",
        "Private Dermatology Consult",
        "Initial Skin Exam",
        str(appt_id),
        "2030-02-14",
        "2030-02-13",
        "2030-02-10",
        "Asia/Karachi",
        "Please reply",
        "summary_en",
        "summary_ur",
        "summary_mixed",
        TEST_BOOKING_HMAC_SECRET,
    ]

    try:
        for action, spec in [
            (
                "create",
                PendingProposalSpec(
                    business_id=biz_id,
                    conversation_id=conv_id,
                    action="create",
                    timezone="Asia/Karachi",
                    customer_name="Ayesha Siddiqui",
                    customer_phone="+923009988776",
                    customer_email="ayesha.private@example.com",
                    scheduled_at_utc=proposed_utc,
                    duration_minutes=45,
                    service="Private Dermatology Consult",
                ),
            ),
            (
                "reschedule",
                PendingProposalSpec(
                    business_id=biz_id,
                    conversation_id=conv_id,
                    action="reschedule",
                    timezone="Asia/Karachi",
                    customer_name="Ayesha Siddiqui",
                    customer_phone="+923009988776",
                    customer_email="ayesha.private@example.com",
                    scheduled_at_utc=proposed_utc,
                    duration_minutes=45,
                    appointment_id=appt_id,
                    existing_scheduled_at_utc=existing_utc,
                    existing_duration_minutes=30,
                    existing_service="Initial Skin Exam",
                    existing_status="confirmed",
                    existing_updated_at_utc=updated_utc,
                ),
            ),
            (
                "cancel",
                PendingProposalSpec(
                    business_id=biz_id,
                    conversation_id=conv_id,
                    action="cancel",
                    timezone="Asia/Karachi",
                    customer_name="Ayesha Siddiqui",
                    customer_phone="+923009988776",
                    customer_email="ayesha.private@example.com",
                    appointment_id=appt_id,
                    existing_scheduled_at_utc=existing_utc,
                    existing_duration_minutes=30,
                    existing_service="Initial Skin Exam",
                    existing_status="confirmed",
                    existing_updated_at_utc=updated_utc,
                ),
            ),
        ]:
            staged_info = await store.stage_proposal(
                spec=spec,
                created_turn_nonce=f"nonce_{action}",
            )
            # In-memory server-authored summaries are still generated from current-turn spec
            assert staged_info.summary_en
            assert staged_info.summary_ur
            assert staged_info.summary_mixed

            raw_redis = await redis.get(key)
            assert raw_redis is not None
            parsed_redis = json.loads(raw_redis)
            assert set(parsed_redis.keys()) == permitted_keys
            assert parsed_redis["v"] == 1
            assert parsed_redis["action"] == action
            assert parsed_redis["created_turn_nonce"] == f"nonce_{action}"
            assert parsed_redis["proposal_id"] == staged_info.proposal_id
            assert len(parsed_redis["hmac"]) == 64

            for forbidden in sensitive_or_detail_tokens:
                assert forbidden not in raw_redis

        # Redis failure logging must record safe exception type without raw payloads or customer PII
        leaky_error = RedisConnectionError(
            "sensitive-transport-detail: +923009988776 Ayesha Siddiqui Private Dermatology Consult"
        )
        broken_redis = AsyncMock()
        broken_redis.set = AsyncMock(side_effect=leaky_error)
        broken_redis.get = AsyncMock(side_effect=leaky_error)
        broken_redis.delete = AsyncMock(side_effect=leaky_error)
        broken_redis.eval = AsyncMock(side_effect=leaky_error)
        broken_store = BookingProposalStore(redis_client=broken_redis)

        caplog.clear()
        with caplog.at_level("WARNING", logger="agentdesk"):
            with pytest.raises(BookingConfirmationUnavailableError):
                await broken_store.stage_proposal(
                    spec=PendingProposalSpec(
                        business_id=biz_id,
                        conversation_id=conv_id,
                        action="create",
                        timezone="Asia/Karachi",
                        customer_name="Ayesha Siddiqui",
                        customer_phone="+923009988776",
                        scheduled_at_utc=proposed_utc,
                        duration_minutes=45,
                        service="Private Dermatology Consult",
                    ),
                    created_turn_nonce="nonce_fail",
                )
            with pytest.raises(BookingConfirmationUnavailableError):
                await broken_store.verify_and_consume_or_stage(
                    db=MagicMock(),
                    spec=PendingProposalSpec(
                        business_id=biz_id,
                        conversation_id=conv_id,
                        action="create",
                        timezone="Asia/Karachi",
                        customer_name="Ayesha Siddiqui",
                        customer_phone="+923009988776",
                        scheduled_at_utc=proposed_utc,
                        duration_minutes=45,
                        service="Private Dermatology Consult",
                    ),
                    current_turn_nonce="nonce_fail",
                    latest_user_message="Yes",
                    llm_confirmed_flag=True,
                )
            with pytest.raises(BookingConfirmationUnavailableError):
                await broken_store.invalidate_proposal(
                    business_id=biz_id,
                    conversation_id=conv_id,
                )

        assert "ConnectionError" in caplog.text
        for forbidden in sensitive_or_detail_tokens:
            assert forbidden not in caplog.text
    finally:
        await redis.delete(key)


@pytest.mark.asyncio
async def test_redis_proposal_ttl_tamper_corruption_and_isolation(monkeypatch):
    """Covers real Redis TTL expiration, HMAC tampering, malformed JSON, cross-action, and cross-business isolation."""
    biz1, conv1 = await _create_biz_and_conv()
    biz2, conv2 = await _create_biz_and_conv()
    friday = _next_weekday(4)
    friday_3pm = _local_dt(friday, 15, 0)
    friday_4pm = _local_dt(friday, 16, 0)
    redis = get_redis_client()
    key1 = f"{BOOKING_PROPOSAL_KEY_PREFIX}:{biz1.id}:{conv1.id}"

    try:
        registry = create_tool_registry()

        # 1. Verify configured TTL is applied on Redis key (900s default)
        async with async_session_factory() as db:
            stage_res = await registry.execute_tool(
                name="create_appointment",
                raw_arguments={
                    "customer_name": "Ali Khan",
                    "customer_phone": "+923001234567",
                    "scheduled_at": friday_3pm.isoformat(),
                    "duration_minutes": 30,
                    "service": "Consultation",
                    "customer_confirmed": False,
                },
                context=ToolExecutionContext(
                    db=db,
                    business_id=biz1.id,
                    agent_type=AgentType.BOOKING,
                    channel=ChannelType.WEB,
                    conversation_id=conv1.id,
                    latest_user_message="Book Friday 3 PM",
                    turn_nonce="ttl_default_stage",
                ),
            )
            assert stage_res.error_code == "CUSTOMER_CONFIRMATION_REQUIRED"

        ttl_default = await redis.ttl(key1)
        assert 0 < ttl_default <= 900

        # 2. Tampered HMAC in Redis is rejected & invalidated
        raw_valid = await redis.get(key1)
        assert raw_valid is not None
        tampered_obj = json.loads(raw_valid)
        tampered_obj["hmac"] = ("0" if tampered_obj["hmac"][0] != "0" else "1") + tampered_obj["hmac"][1:]
        await redis.set(key1, json.dumps(tampered_obj), ex=60)

        async with async_session_factory() as db:
            tampered_res = await registry.execute_tool(
                name="create_appointment",
                raw_arguments={
                    "customer_name": "Ali Khan",
                    "customer_phone": "+923001234567",
                    "scheduled_at": friday_3pm.isoformat(),
                    "duration_minutes": 30,
                    "service": "Consultation",
                    "customer_confirmed": True,
                },
                context=ToolExecutionContext(
                    db=db,
                    business_id=biz1.id,
                    agent_type=AgentType.BOOKING,
                    channel=ChannelType.WEB,
                    conversation_id=conv1.id,
                    latest_user_message="Yes",
                    turn_nonce="after_hmac_tamper",
                ),
            )
            assert tampered_res.success is False
            assert tampered_res.error_code == "CONFIRMATION_PROPOSAL_MISMATCH"

        # 3. Corrupted JSON in Redis is invalidated & re-staged rather than authorizing
        await redis.set(key1, "{corrupted-json", ex=60)
        async with async_session_factory() as db:
            corrupt_res = await registry.execute_tool(
                name="create_appointment",
                raw_arguments={
                    "customer_name": "Ali Khan",
                    "customer_phone": "+923001234567",
                    "scheduled_at": friday_3pm.isoformat(),
                    "duration_minutes": 30,
                    "service": "Consultation",
                    "customer_confirmed": True,
                },
                context=ToolExecutionContext(
                    db=db,
                    business_id=biz1.id,
                    agent_type=AgentType.BOOKING,
                    channel=ChannelType.WEB,
                    conversation_id=conv1.id,
                    latest_user_message="Yes",
                    turn_nonce="after_json_corrupt",
                ),
            )
            assert corrupt_res.success is False
            assert corrupt_res.error_code == "CONFIRMATION_PROPOSAL_MISMATCH"

        # 4. Cross-business isolation: biz2 cannot use biz1's conversation_id or consume biz1's proposal via conv2
        async with async_session_factory() as db:
            cross_biz_conv_res = await registry.execute_tool(
                name="create_appointment",
                raw_arguments={
                    "customer_name": "Ali Khan",
                    "customer_phone": "+923001234567",
                    "scheduled_at": friday_3pm.isoformat(),
                    "duration_minutes": 30,
                    "service": "Consultation",
                    "customer_confirmed": True,
                },
                context=ToolExecutionContext(
                    db=db,
                    business_id=biz2.id,
                    agent_type=AgentType.BOOKING,
                    channel=ChannelType.WEB,
                    conversation_id=conv1.id,
                    latest_user_message="Yes",
                    turn_nonce="cross_biz_conv1",
                ),
            )
            assert cross_biz_conv_res.success is False
            assert cross_biz_conv_res.error_code == "OWNERSHIP_VERIFICATION_FAILED"

            cross_biz_own_conv = await registry.execute_tool(
                name="create_appointment",
                raw_arguments={
                    "customer_name": "Ali Khan",
                    "customer_phone": "+923001234567",
                    "scheduled_at": friday_3pm.isoformat(),
                    "duration_minutes": 30,
                    "service": "Consultation",
                    "customer_confirmed": True,
                },
                context=ToolExecutionContext(
                    db=db,
                    business_id=biz2.id,
                    agent_type=AgentType.BOOKING,
                    channel=ChannelType.WEB,
                    conversation_id=conv2.id,
                    latest_user_message="Yes",
                    turn_nonce="cross_biz_conv2",
                ),
            )
            assert cross_biz_own_conv.success is False
            assert cross_biz_own_conv.error_code == "CUSTOMER_CONFIRMATION_REQUIRED"

        # 5. Cross-action swap rejected: stage reschedule, then attempt cancel in Turn 2 -> mismatch
        async with async_session_factory() as db:
            appt = await appointment_service.create_customer_appointment(
                db,
                business_id=biz1.id,
                conversation_id=conv1.id,
                customer_name="Cross Action User",
                customer_phone="+923005556677",
                scheduled_at=friday_3pm,
            )
            await db.commit()

            await registry.execute_tool(
                name="reschedule_appointment",
                raw_arguments={
                    "appointment_id": str(appt.id),
                    "new_scheduled_at": friday_4pm.isoformat(),
                    "customer_phone": "+923005556677",
                    "customer_confirmed": False,
                },
                context=ToolExecutionContext(
                    db=db,
                    business_id=biz1.id,
                    agent_type=AgentType.BOOKING,
                    channel=ChannelType.WEB,
                    conversation_id=conv1.id,
                    latest_user_message="Reschedule to 4 PM",
                    turn_nonce="stage_resched_cross_action",
                ),
            )

            cross_action_cancel = await registry.execute_tool(
                name="cancel_appointment",
                raw_arguments={
                    "appointment_id": str(appt.id),
                    "customer_phone": "+923005556677",
                    "customer_confirmed": True,
                },
                context=ToolExecutionContext(
                    db=db,
                    business_id=biz1.id,
                    agent_type=AgentType.BOOKING,
                    channel=ChannelType.WEB,
                    conversation_id=conv1.id,
                    latest_user_message="Yes, cancel it",
                    turn_nonce="attempt_cancel_after_resched_stage",
                ),
            )
            assert cross_action_cancel.success is False
            assert cross_action_cancel.error_code == "CONFIRMATION_PROPOSAL_MISMATCH"

        # 6. Real Redis TTL expiry prevents confirmation and forces fresh staging
        await redis.delete(key1)
        monkeypatch.setattr(settings, "BOOKING_PROPOSAL_TTL_SECONDS", 1)
        async with async_session_factory() as db:
            short_stage = await registry.execute_tool(
                name="create_appointment",
                raw_arguments={
                    "customer_name": "TTL User",
                    "customer_phone": "+923008887766",
                    "scheduled_at": friday_4pm.isoformat(),
                    "duration_minutes": 30,
                    "service": "Consultation",
                    "customer_confirmed": False,
                },
                context=ToolExecutionContext(
                    db=db,
                    business_id=biz1.id,
                    agent_type=AgentType.BOOKING,
                    channel=ChannelType.WEB,
                    conversation_id=conv1.id,
                    latest_user_message="Book Friday 4 PM",
                    turn_nonce="short_ttl_stage",
                ),
            )
            assert short_stage.error_code == "CUSTOMER_CONFIRMATION_REQUIRED"

        assert 0 < await redis.ttl(key1) <= 1
        await asyncio.sleep(1.2)
        assert await redis.get(key1) is None

        async with async_session_factory() as db:
            expired_confirm = await registry.execute_tool(
                name="create_appointment",
                raw_arguments={
                    "customer_name": "TTL User",
                    "customer_phone": "+923008887766",
                    "scheduled_at": friday_4pm.isoformat(),
                    "duration_minutes": 30,
                    "service": "Consultation",
                    "customer_confirmed": True,
                },
                context=ToolExecutionContext(
                    db=db,
                    business_id=biz1.id,
                    agent_type=AgentType.BOOKING,
                    channel=ChannelType.WEB,
                    conversation_id=conv1.id,
                    latest_user_message="Yes confirm",
                    turn_nonce="after_ttl_expired",
                ),
            )
            assert expired_confirm.success is False
            assert expired_confirm.error_code == "CUSTOMER_CONFIRMATION_REQUIRED"
    finally:
        await redis.delete(key1)
        await redis.delete(f"{BOOKING_PROPOSAL_KEY_PREFIX}:{biz2.id}:{conv2.id}")
        await _cleanup_biz(biz1.id)
        await _cleanup_biz(biz2.id)


@pytest.mark.asyncio
async def test_authoritative_calendar_weekdays_tomorrow_and_karachi_timezone_boundaries():
    """Verifies authoritative dates, weekdays, tomorrow, and Asia/Karachi UTC-boundary conversions."""
    # 2026-12-04 20:15 UTC == 2026-12-05 01:15 Asia/Karachi (Saturday Dec 5 PKT, even though UTC is Friday Dec 4)
    karachi_midnight_boundary_utc = datetime(2026, 12, 4, 20, 15, tzinfo=timezone.utc)

    hours = default_operating_hours()
    hours["saturday"] = {"is_open": False, "intervals": []}
    hours["sunday"] = {"is_open": False, "intervals": []}
    hours["monday"] = {"is_open": True, "intervals": [{"open": "09:00", "close": "17:00"}]}

    biz_mock = MagicMock()
    biz_mock.timezone = "Asia/Karachi"
    biz_mock.default_appointment_duration_minutes = 30
    biz_mock.operating_hours = hours

    karachi_ctx = format_booking_context(
        business=biz_mock,
        existing_appointments=[],
        now_utc=karachi_midnight_boundary_utc,
    )
    assert "Today Local Date: Saturday, 2026-12-05" in karachi_ctx
    assert "Tomorrow Local Date: Sunday, 2026-12-06" in karachi_ctx
    assert "2026-12-05: Saturday (Today) — Closed" in karachi_ctx
    assert "2026-12-06: Sunday (Tomorrow) — Closed" in karachi_ctx
    assert "2026-12-07: Monday — Open 09:00-17:00" in karachi_ctx

    # Verify timezone difference at 2026-12-05 02:00 UTC (Friday Dec 4 21:00 EST vs Saturday Dec 5 07:00 PKT)
    ny_boundary_utc = datetime(2026, 12, 5, 2, 0, tzinfo=timezone.utc)
    biz_mock.timezone = "America/New_York"
    ny_ctx = format_booking_context(
        business=biz_mock,
        existing_appointments=[],
        now_utc=ny_boundary_utc,
    )
    assert "Today Local Date: Friday, 2026-12-04" in ny_ctx
    assert "Tomorrow Local Date: Saturday, 2026-12-05" in ny_ctx

    # Real DB + tool output checks for Asia/Karachi weekday & UTC-boundary persistence
    now_pkt = datetime.now(ZoneInfo("Asia/Karachi"))
    days_until_next_saturday = ((5 - now_pkt.weekday()) % 7) or 7
    target_saturday = (now_pkt + timedelta(days=days_until_next_saturday)).date()
    target_monday = target_saturday + timedelta(days=2)
    target_sat_str = target_saturday.isoformat()
    target_mon_str = target_monday.isoformat()

    biz, conv = await _create_biz_and_conv()
    try:
        async with async_session_factory() as db:
            # Make upcoming Monday open early (00:30-18:00 PKT) so we can book 01:00 AM PKT (20:00 UTC previous calendar day)
            early_hours = default_operating_hours()
            for day_key in WEEKDAY_KEYS:
                early_hours[day_key] = {
                    "is_open": True,
                    "intervals": [{"open": "00:30", "close": "18:00"}],
                }
            db_biz = await db.get(Business, biz.id)
            assert db_biz is not None
            db_biz.operating_hours = early_hours
            await db.commit()

            registry = create_tool_registry()
            ctx_check = ToolExecutionContext(
                db=db,
                business_id=biz.id,
                agent_type=AgentType.BOOKING,
                channel=ChannelType.WEB,
                conversation_id=conv.id,
                latest_user_message=f"Check {target_sat_str} and {target_mon_str}",
                turn_nonce="check_wd_nonce",
            )
            sat_res = await registry.execute_tool(
                name="check_appointment_availability",
                raw_arguments={"date": target_sat_str},
                context=ctx_check,
            )
            assert sat_res.success is True
            assert sat_res.data["weekday"] == "Saturday"
            assert sat_res.data["formatted_date"] == f"Saturday, {target_sat_str}"
            assert f"Saturday, {target_sat_str}" in (sat_res.formatted_text or "")

            mon_res = await registry.execute_tool(
                name="check_appointment_availability",
                raw_arguments={"date": target_mon_str},
                context=ctx_check,
            )
            assert mon_res.success is True
            assert mon_res.data["weekday"] == "Monday"
            assert mon_res.data["formatted_date"] == f"Monday, {target_mon_str}"
            assert f"Monday, {target_mon_str}" in (mon_res.formatted_text or "")

            # Book upcoming Monday 01:00 AM Asia/Karachi (= 20:00 UTC Sunday!)
            early_mon_iso = f"{target_mon_str}T01:00:00+05:00"
            stage_ctx = ToolExecutionContext(
                db=db,
                business_id=biz.id,
                agent_type=AgentType.BOOKING,
                channel=ChannelType.WEB,
                conversation_id=conv.id,
                latest_user_message=f"Book Monday {target_mon_str} at 1 AM",
                turn_nonce="stage_early_mon",
            )
            await registry.execute_tool(
                name="create_appointment",
                raw_arguments={
                    "customer_name": "Zain Ali",
                    "customer_phone": "+923001234567",
                    "scheduled_at": early_mon_iso,
                    "duration_minutes": 30,
                    "customer_confirmed": False,
                },
                context=stage_ctx,
            )
            confirm_ctx = ToolExecutionContext(
                db=db,
                business_id=biz.id,
                agent_type=AgentType.BOOKING,
                channel=ChannelType.WEB,
                conversation_id=conv.id,
                latest_user_message="Yes confirm",
                turn_nonce="confirm_early_mon",
            )
            confirm_res = await registry.execute_tool(
                name="create_appointment",
                raw_arguments={
                    "customer_name": "Zain Ali",
                    "customer_phone": "+923001234567",
                    "scheduled_at": early_mon_iso,
                    "duration_minutes": 30,
                    "customer_confirmed": True,
                },
                context=confirm_ctx,
            )
            assert confirm_res.success is True
            assert confirm_res.data["weekday"] == "Monday"
            assert confirm_res.data["scheduled_at_local"].startswith(f"{target_mon_str}T01:00:00+05:00")
            assert f"Monday, {target_mon_str} at 01:00 AM (Asia/Karachi)" in (confirm_res.formatted_text or "")
    finally:
        await _cleanup_biz(biz.id)
