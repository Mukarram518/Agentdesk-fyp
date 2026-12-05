"""Integration & concurrency tests for Phase 10 Step 5: Appointment <-> Google Calendar synchronization."""

import asyncio
import base64
from datetime import date, datetime, timedelta, timezone
import logging
import os
from typing import List, Optional, Tuple
import uuid
from zoneinfo import ZoneInfo

import httpx
from httpx import AsyncClient
from pydantic import SecretStr
import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.models import (
    AgentConfig,
    Appointment,
    AppointmentStatus,
    Business,
    Conversation,
    MessageRole,
    User,
)
from app.models.business import WEEKDAY_KEYS, default_operating_hours
from app.orchestrator.schemas import AgentType, ChannelType
from app.providers.calendar import (
    CalendarBusyInterval,
    CalendarInfo,
    GoogleCalendarProvider,
    MockCalendarProvider,
)
from app.repositories import business_repository
from app.repositories.conversation_repository import conversation_repository
from app.repositories.message_repository import message_repository
from app.schemas.appointment import AppointmentCreate, AppointmentUpdate
from app.services.appointment_service import (
    AppointmentCalendarSyncError,
    AppointmentConflictError,
    AppointmentService,
    AppointmentTransitionError,
)
from app.services.booking_confirmation import BOOKING_PROPOSAL_KEY_PREFIX, BookingProposalStore
from app.core.redis import get_redis_client
from app.tools.base import ToolExecutionContext
from app.tools.booking_tools import (
    CancelAppointmentTool,
    CheckAppointmentAvailabilityTool,
    CreateAppointmentTool,
    RescheduleAppointmentTool,
)

settings = get_settings()

TEST_HMAC_SECRET = "phase10_step5_booking_hmac_secret_min_32_chars_0123456789"


def _new_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")


def _open_schedule(*, open_str: str = "09:00", close_str: str = "13:00") -> dict:
    hours = default_operating_hours()
    for day in WEEKDAY_KEYS:
        hours[day] = {"is_open": True, "intervals": [{"open": open_str, "close": close_str}]}
    return hours


def _future_local_date(days_ahead: int = 4, tz_name: str = "Asia/Karachi") -> date:
    return (datetime.now(ZoneInfo(tz_name)) + timedelta(days=days_ahead)).date()


def _local_dt(target_date: date, hour: int, minute: int = 0, tz_name: str = "Asia/Karachi") -> datetime:
    return datetime(
        target_date.year,
        target_date.month,
        target_date.day,
        hour,
        minute,
        tzinfo=ZoneInfo(tz_name),
    )


@pytest.fixture(autouse=True)
async def _setup_hmac_and_cleanup_redis(monkeypatch):
    monkeypatch.setattr(settings, "BOOKING_CONFIRMATION_HMAC_SECRET", SecretStr(TEST_HMAC_SECRET))
    monkeypatch.setattr(settings, "BOOKING_PROPOSAL_TTL_SECONDS", 900)
    yield
    try:
        client = get_redis_client()
        keys = await client.keys(f"{BOOKING_PROPOSAL_KEY_PREFIX}:*")
        if keys:
            await client.delete(*keys)
    except Exception:
        pass


async def _create_business_with_optional_calendar(
    *,
    name: str = "Sync Clinic",
    connected: bool = True,
    calendar_id: Optional[str] = "clinic-cal@group.calendar.google.com",
    encryption_key: Optional[str] = None,
) -> Business:
    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db,
            name=name,
            slug=f"sync-biz-{uuid.uuid4().hex[:8]}",
        )
        biz.timezone = "Asia/Karachi"
        biz.operating_hours = _open_schedule()
        biz.default_appointment_duration_minutes = 30
        if connected:
            await business_repository.save_google_calendar_integration(
                db,
                business_id=biz.id,
                google_calendar_id=calendar_id,
                google_calendar_account_email="calendar.owner@gmail.com",
                refresh_token="1//0gSyncTestRefreshSecret",
                encryption_key=encryption_key,
            )
        await db.commit()
        await db.refresh(biz)
        return biz


async def _create_conversation(business_id: uuid.UUID) -> Conversation:
    async with async_session_factory() as db:
        conv = await conversation_repository.create_conversation(
            db,
            business_id=business_id,
            channel=ChannelType.WEB.value,
        )
        await db.commit()
        await db.refresh(conv)
        return conv


async def _add_customer_message(
    business_id: uuid.UUID,
    conversation_id: uuid.UUID,
    content: str,
) -> None:
    async with async_session_factory() as db:
        await message_repository.create_message(
            db,
            business_id=business_id,
            conversation_id=conversation_id,
            role=MessageRole.USER.value,
            content=content,
        )
        await db.commit()


async def _cleanup(*business_ids: uuid.UUID, user_ids: Optional[List[uuid.UUID]] = None) -> None:
    async with async_session_factory() as db:
        for bid in business_ids:
            biz = await db.get(Business, bid)
            if biz is not None:
                await db.delete(biz)
        for uid in user_ids or []:
            usr = await db.get(User, uid)
            if usr is not None:
                await db.delete(usr)
        await db.commit()


class SpyCalendarProvider(MockCalendarProvider):
    """MockCalendarProvider recording every call for strict verification."""

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.calls: List[Tuple[str, str]] = []

    async def get_availability(self, credentials, request):
        self.calls.append(("get_availability", request.calendar_id))
        return await super().get_availability(credentials, request)

    async def create_event(self, credentials, request):
        self.calls.append(("create_event", request.calendar_id))
        return await super().create_event(credentials, request)

    async def update_event(self, credentials, request):
        self.calls.append(("update_event", f"{request.calendar_id}:{request.event_id}"))
        return await super().update_event(credentials, request)

    async def cancel_event(self, credentials, request):
        self.calls.append(("cancel_event", f"{request.calendar_id}:{request.event_id}"))
        return await super().cancel_event(credentials, request)


class TestDisconnectedCompatibility:
    @pytest.mark.asyncio
    async def test_disconnected_and_unselected_calendar_preserve_phase9_local_only(self, monkeypatch):
        key = _new_key()
        monkeypatch.setattr(settings, "ENCRYPTION_KEY", SecretStr(key))

        # Provider configured to fail loudly if invoked at all
        failing_provider = SpyCalendarProvider(failure_mode="unavailable")
        service = AppointmentService(calendar_provider=failing_provider)

        biz_disconnected = await _create_business_with_optional_calendar(connected=False)
        biz_unselected = await _create_business_with_optional_calendar(
            connected=True,
            calendar_id=None,
            encryption_key=key,
        )

        target_day = _future_local_date(4)
        slot_dt = _local_dt(target_day, 10, 0)
        resched_dt = _local_dt(target_day, 11, 0)

        try:
            for biz in (biz_disconnected, biz_unselected):
                async with async_session_factory() as db:
                    avail = await service.get_availability(
                        db,
                        business_id=biz.id,
                        target_date=target_day,
                    )
                    assert len(avail.slots) == 8

                    created = await service.create_appointment(
                        db,
                        business_id=biz.id,
                        payload=AppointmentCreate(
                            customer_name="Sana Tariq",
                            customer_phone="+923001234567",
                            scheduled_at=slot_dt,
                            duration_minutes=30,
                            service="Dental Consult",
                        ),
                    )
                    assert created.google_event_id is None

                    updated = await service.update_appointment(
                        db,
                        business_id=biz.id,
                        appointment_id=created.id,
                        payload=AppointmentUpdate(scheduled_at=resched_dt),
                    )
                    assert updated.status == AppointmentStatus.RESCHEDULED.value
                    assert updated.google_event_id is None

                    cancelled = await service.cancel_appointment(
                        db,
                        business_id=biz.id,
                        appointment_id=created.id,
                    )
                    assert cancelled.status == AppointmentStatus.CANCELLED.value

            assert failing_provider.calls == []
        finally:
            await _cleanup(biz_disconnected.id, biz_unselected.id)


class TestConnectedAvailabilityAndBookingLifecycle:
    @pytest.mark.asyncio
    async def test_combined_availability_selected_calendar_and_fail_closed(self, monkeypatch):
        key = _new_key()
        monkeypatch.setattr(settings, "ENCRYPTION_KEY", SecretStr(key))

        target_day = _future_local_date(4)
        selected_cal = "clinic-room-2@group.calendar.google.com"
        google_busy_slot = CalendarBusyInterval(
            start_at=_local_dt(target_day, 10, 0),
            end_at=_local_dt(target_day, 10, 30),
        )
        local_slot = _local_dt(target_day, 11, 0)

        provider = SpyCalendarProvider(
            calendars=[CalendarInfo(id=selected_cal, summary="Room 2", access_role="owner")],
            busy_intervals=[google_busy_slot],
        )
        service = AppointmentService(calendar_provider=provider)
        biz = await _create_business_with_optional_calendar(
            connected=True,
            calendar_id=selected_cal,
            encryption_key=key,
        )

        try:
            async with async_session_factory() as db:
                # Create a local appointment at 11:00 (provider creates mock event)
                await service.create_appointment(
                    db,
                    business_id=biz.id,
                    payload=AppointmentCreate(
                        customer_name="Bilal Ahmed",
                        customer_phone="+923005556677",
                        scheduled_at=local_slot,
                        duration_minutes=30,
                    ),
                )

                avail = await service.get_availability(
                    db,
                    business_id=biz.id,
                    target_date=target_day,
                )
                slot_starts = {s.start_at.astimezone(ZoneInfo("Asia/Karachi")).hour + s.start_at.astimezone(ZoneInfo("Asia/Karachi")).minute / 60 for s in avail.slots}
                # 09:00-13:00 in 30m increments = 8 slots minus 10:00 (Google busy) and 11:00 (local+Google) = 6 slots
                assert 10.0 not in slot_starts
                assert 11.0 not in slot_starts
                assert len(avail.slots) == 6
                assert ("get_availability", selected_cal) in provider.calls

                # Attempting to book the Google-busy 10:00 slot must fail with conflict
                with pytest.raises(AppointmentConflictError):
                    await service.create_appointment(
                        db,
                        business_id=biz.id,
                        payload=AppointmentCreate(
                            customer_name="Conflict User",
                            customer_phone="+923009998877",
                            scheduled_at=_local_dt(target_day, 10, 0),
                            duration_minutes=30,
                        ),
                    )

                # Fail closed on Google timeout / auth revocation / permission denied
                for mode, expected_status in (("timeout", 504), ("auth", 503), ("permission", 503)):
                    provider.failure_mode = mode
                    with pytest.raises(AppointmentCalendarSyncError) as exc_info:
                        await service.get_availability(
                            db,
                            business_id=biz.id,
                            target_date=target_day,
                        )
                    assert exc_info.value.status_code == expected_status
        finally:
            await _cleanup(biz.id)

    @pytest.mark.asyncio
    async def test_two_turn_booking_proposal_no_external_event_then_confirm_reschedule_cancel(self, monkeypatch):
        key = _new_key()
        monkeypatch.setattr(settings, "ENCRYPTION_KEY", SecretStr(key))

        target_day = _future_local_date(5)
        slot_start = _local_dt(target_day, 9, 30)
        resched_start = _local_dt(target_day, 10, 30)
        selected_cal = "consultations@group.calendar.google.com"

        provider = SpyCalendarProvider(
            busy_intervals=[
                CalendarBusyInterval(
                    start_at=_local_dt(target_day, 12, 0),
                    end_at=_local_dt(target_day, 12, 30),
                )
            ]
        )
        service = AppointmentService(calendar_provider=provider)
        store = BookingProposalStore()

        avail_tool = CheckAppointmentAvailabilityTool(service=service)
        create_tool = CreateAppointmentTool(service=service, proposal_store=store)
        resched_tool = RescheduleAppointmentTool(service=service, proposal_store=store)
        cancel_tool = CancelAppointmentTool(service=service, proposal_store=store)

        biz = await _create_business_with_optional_calendar(
            connected=True,
            calendar_id=selected_cal,
            encryption_key=key,
        )
        conv = await _create_conversation(biz.id)

        try:
            async with async_session_factory() as db:
                # Availability check tool fails closed when Google fails and hides 12:00 busy slot
                avail_res = await avail_tool.execute(
                    {"date": target_day.isoformat()},
                    ToolExecutionContext(
                        db=db,
                        business_id=biz.id,
                        agent_type=AgentType.BOOKING,
                        channel=ChannelType.WEB,
                        conversation_id=conv.id,
                    ),
                )
                assert avail_res.success is True
                returned_starts = [s["start_at"] for s in avail_res.data["slots"]]
                assert _local_dt(target_day, 12, 0).isoformat() not in returned_starts

                # Turn 1: Proposal MUST check availability but create ZERO Google events
                await _add_customer_message(biz.id, conv.id, "Book me for 9:30 AM")
                turn1 = await create_tool.execute(
                    {
                        "customer_name": "Hina Malik",
                        "customer_phone": "+923211234567",
                        "scheduled_at": slot_start.isoformat(),
                        "duration_minutes": 30,
                        "service": "Skin Consult",
                        "customer_confirmed": False,
                    },
                    ToolExecutionContext(
                        db=db,
                        business_id=biz.id,
                        agent_type=AgentType.BOOKING,
                        channel=ChannelType.WEB,
                        conversation_id=conv.id,
                        turn_nonce="turn-1",
                        latest_user_message="Book me for 9:30 AM",
                    ),
                )
                assert turn1.success is False
                assert turn1.error_code == "CUSTOMER_CONFIRMATION_REQUIRED"
                assert not any(call[0] == "create_event" for call in provider.calls)

                # Turn 2: Explicit customer confirmation creates exactly ONE Google event and persists google_event_id
                await _add_customer_message(biz.id, conv.id, "Yes, confirm this appointment")
                turn2 = await create_tool.execute(
                    {
                        "customer_name": "Hina Malik",
                        "customer_phone": "+923211234567",
                        "scheduled_at": slot_start.isoformat(),
                        "duration_minutes": 30,
                        "service": "Skin Consult",
                        "customer_confirmed": True,
                    },
                    ToolExecutionContext(
                        db=db,
                        business_id=biz.id,
                        agent_type=AgentType.BOOKING,
                        channel=ChannelType.WEB,
                        conversation_id=conv.id,
                        turn_nonce="turn-2",
                        latest_user_message="Yes, confirm this appointment",
                    ),
                )
                assert turn2.success is True, turn2.error
                appt_id = uuid.UUID(turn2.data["appointment_id"])
                assert [c[0] for c in provider.calls].count("create_event") == 1
                assert ("create_event", selected_cal) in provider.calls

                appt_row = (
                    await db.execute(select(Appointment).where(Appointment.id == appt_id))
                ).scalar_one()
                assert appt_row.google_event_id is not None
                assert appt_row.google_event_id.startswith("mock-evt-")
                saved_event_id = appt_row.google_event_id

                # Test reschedule to an overlapping time extending this event (9:30 -> 9:30 for 60 min):
                # self-overlap subtraction should allow extending duration when external slot is free!
                await _add_customer_message(biz.id, conv.id, "Move it to 10:30 AM")
                resched_t1 = await resched_tool.execute(
                    {
                        "appointment_id": str(appt_id),
                        "new_scheduled_at": resched_start.isoformat(),
                        "customer_phone": "+923211234567",
                        "customer_confirmed": False,
                    },
                    ToolExecutionContext(
                        db=db,
                        business_id=biz.id,
                        agent_type=AgentType.BOOKING,
                        channel=ChannelType.WEB,
                        conversation_id=conv.id,
                        turn_nonce="turn-3",
                        latest_user_message="Move it to 10:30 AM",
                    ),
                )
                assert resched_t1.error_code == "CUSTOMER_CONFIRMATION_REQUIRED"
                assert not any(call[0] == "update_event" for call in provider.calls)

                await _add_customer_message(biz.id, conv.id, "Yes, move it to 10:30")
                resched_t2 = await resched_tool.execute(
                    {
                        "appointment_id": str(appt_id),
                        "new_scheduled_at": resched_start.isoformat(),
                        "customer_phone": "+923211234567",
                        "customer_confirmed": True,
                    },
                    ToolExecutionContext(
                        db=db,
                        business_id=biz.id,
                        agent_type=AgentType.BOOKING,
                        channel=ChannelType.WEB,
                        conversation_id=conv.id,
                        turn_nonce="turn-4",
                        latest_user_message="Yes, move it to 10:30",
                    ),
                )
                assert resched_t2.success is True, resched_t2.error
                assert ("update_event", f"{selected_cal}:{saved_event_id}") in provider.calls

                # Google tool unavailable during cancel -> fails closed cleanly without leaking secrets
                provider.failure_mode = "timeout"
                await _add_customer_message(biz.id, conv.id, "Cancel my appointment")
                cancel_t1 = await cancel_tool.execute(
                    {
                        "appointment_id": str(appt_id),
                        "customer_phone": "+923211234567",
                        "customer_confirmed": False,
                    },
                    ToolExecutionContext(
                        db=db,
                        business_id=biz.id,
                        agent_type=AgentType.BOOKING,
                        channel=ChannelType.WEB,
                        conversation_id=conv.id,
                        turn_nonce="turn-5",
                        latest_user_message="Cancel my appointment",
                    ),
                )
                assert cancel_t1.error_code == "CUSTOMER_CONFIRMATION_REQUIRED"

                await _add_customer_message(biz.id, conv.id, "Yes cancel it")
                cancel_fail = await cancel_tool.execute(
                    {
                        "appointment_id": str(appt_id),
                        "customer_phone": "+923211234567",
                        "customer_confirmed": True,
                    },
                    ToolExecutionContext(
                        db=db,
                        business_id=biz.id,
                        agent_type=AgentType.BOOKING,
                        channel=ChannelType.WEB,
                        conversation_id=conv.id,
                        turn_nonce="turn-6",
                        latest_user_message="Yes cancel it",
                    ),
                )
                assert cancel_fail.success is False
                assert cancel_fail.error_code == "CALENDAR_SYNC_UNAVAILABLE"

                # Local appointment remains rescheduled (NOT cancelled) when Google cancel fails
                await db.refresh(appt_row)
                assert appt_row.status == AppointmentStatus.RESCHEDULED.value

                # Retry directly via service once Google recovers
                provider.failure_mode = None
                cancelled = await service.cancel_appointment(
                    db,
                    business_id=biz.id,
                    appointment_id=appt_id,
                )
                assert cancelled.status == AppointmentStatus.CANCELLED.value
                assert ("cancel_event", f"{selected_cal}:{saved_event_id}") in provider.calls
        finally:
            await _cleanup(biz.id)


class TestCompensationConcurrencyAndEdgeCases:
    @pytest.mark.asyncio
    async def test_local_db_failure_after_create_triggers_compensating_google_delete(self, monkeypatch):
        key = _new_key()
        monkeypatch.setattr(settings, "ENCRYPTION_KEY", SecretStr(key))

        provider = SpyCalendarProvider()
        service = AppointmentService(calendar_provider=provider)
        biz = await _create_business_with_optional_calendar(
            connected=True,
            calendar_id="primary",
            encryption_key=key,
        )

        slot_dt = _local_dt(_future_local_date(4), 10, 0)

        async def broken_repo_create(*args, **kwargs):
            raise OperationalError("INSERT", {}, Exception("simulated db disk full"))

        monkeypatch.setattr(service.appointment_repo, "create_appointment", broken_repo_create)

        try:
            async with async_session_factory() as db:
                with pytest.raises(OperationalError):
                    await service.create_appointment(
                        db,
                        business_id=biz.id,
                        payload=AppointmentCreate(
                            customer_name="Compensation Check",
                            customer_phone="+923001112233",
                            scheduled_at=slot_dt,
                            duration_minutes=30,
                        ),
                    )

                # External create happened AND compensating cancel cleaned up the orphaned event
                assert [c[0] for c in provider.calls] == [
                    "get_availability",
                    "create_event",
                    "cancel_event",
                ]
                assert all(ev.status == "cancelled" for ev in provider._events.values())

                # No local appointment committed
                rows = (
                    await db.execute(select(Appointment).where(Appointment.business_id == biz.id))
                ).scalars().all()
                assert rows == []
        finally:
            await _cleanup(biz.id)

    @pytest.mark.asyncio
    async def test_reschedule_partial_failure_external_and_local_compensation(self, monkeypatch):
        key = _new_key()
        monkeypatch.setattr(settings, "ENCRYPTION_KEY", SecretStr(key))

        provider = SpyCalendarProvider()
        service = AppointmentService(calendar_provider=provider)
        biz = await _create_business_with_optional_calendar(
            connected=True,
            calendar_id="primary",
            encryption_key=key,
        )

        day = _future_local_date(4)
        initial_dt = _local_dt(day, 9, 30)
        resched_dt = _local_dt(day, 11, 0)

        try:
            async with async_session_factory() as db:
                appt = await service.create_appointment(
                    db,
                    business_id=biz.id,
                    payload=AppointmentCreate(
                        customer_name="Tariq Mahmood",
                        customer_phone="+923004445566",
                        scheduled_at=initial_dt,
                        duration_minutes=30,
                        service="Checkup",
                    ),
                )
                event_id = appt.google_event_id
                assert event_id is not None

                # Case A: External Google failure during update_event -> local DB stays untouched
                provider.failure_mode = "unavailable"
                with pytest.raises(AppointmentCalendarSyncError):
                    await service.update_appointment(
                        db,
                        business_id=biz.id,
                        appointment_id=appt.id,
                        payload=AppointmentUpdate(scheduled_at=resched_dt),
                    )
                await db.refresh(appt)
                assert appt.scheduled_at.astimezone(timezone.utc) == initial_dt.astimezone(timezone.utc)
                assert appt.status == AppointmentStatus.CONFIRMED.value

                # Case B: External update_event succeeds, then local DB update fails -> Google restored to initial_dt
                provider.failure_mode = None
                orig_repo_update = service.appointment_repo.update_appointment

                async def fail_update(*args, **kwargs):
                    raise OperationalError("UPDATE", {}, Exception("simulated commit failure"))

                monkeypatch.setattr(service.appointment_repo, "update_appointment", fail_update)
                with pytest.raises(OperationalError):
                    await service.update_appointment(
                        db,
                        business_id=biz.id,
                        appointment_id=appt.id,
                        payload=AppointmentUpdate(scheduled_at=resched_dt),
                    )
                monkeypatch.setattr(service.appointment_repo, "update_appointment", orig_repo_update)

                # Google event was compensated back to initial_dt
                stored_google_event = provider._events[(biz.id, "primary", event_id)]
                assert stored_google_event.start_at.astimezone(timezone.utc) == initial_dt.astimezone(timezone.utc)

                # Local DB still at initial_dt
                await db.refresh(appt)
                assert appt.scheduled_at.astimezone(timezone.utc) == initial_dt.astimezone(timezone.utc)
        finally:
            await _cleanup(biz.id)

    @pytest.mark.asyncio
    async def test_concurrent_bookings_single_winner_and_loser_compensates_google_event(self, monkeypatch):
        key = _new_key()
        monkeypatch.setattr(settings, "ENCRYPTION_KEY", SecretStr(key))

        # Disable mock conflict guard so both concurrent tasks race past preflight into DB advisory lock
        provider = SpyCalendarProvider(detect_conflicts=False)
        service = AppointmentService(calendar_provider=provider)
        biz = await _create_business_with_optional_calendar(
            connected=True,
            calendar_id="primary",
            encryption_key=key,
        )

        slot_dt = _local_dt(_future_local_date(4), 10, 0)

        async def _attempt_create(idx: int):
            async with async_session_factory() as db:
                return await service.create_appointment(
                    db,
                    business_id=biz.id,
                    payload=AppointmentCreate(
                        customer_name=f"Concurrent User {idx}",
                        customer_phone=f"+92300111220{idx}",
                        scheduled_at=slot_dt,
                        duration_minutes=30,
                    ),
                )

        try:
            results = await asyncio.gather(
                _attempt_create(1),
                _attempt_create(2),
                return_exceptions=True,
            )
            successes = [r for r in results if isinstance(r, Appointment)]
            conflicts = [r for r in results if isinstance(r, AppointmentConflictError)]
            assert len(successes) == 1, f"Unexpected results: {results}"
            assert len(conflicts) == 1, f"Unexpected results: {results}"

            winner = successes[0]
            assert winner.google_event_id is not None
            live_google_events = [
                ev for ev in provider._events.values() if ev.status == "confirmed"
            ]
            assert len(live_google_events) == 1
            assert live_google_events[0].event_id == winner.google_event_id
        finally:
            await _cleanup(biz.id)

    @pytest.mark.asyncio
    async def test_idempotent_410_cancel_and_completed_appointment_never_deletes_google_event(self, monkeypatch):
        key = _new_key()
        monkeypatch.setattr(settings, "ENCRYPTION_KEY", SecretStr(key))
        monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "cid")
        monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "csecret")

        delete_calls = []

        def google_handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == "https://oauth2.googleapis.com/token":
                return httpx.Response(200, json={"access_token": "ya29.MockAccess"})
            if request.url.path == "/calendar/v3/freeBusy":
                return httpx.Response(200, json={"calendars": {"primary": {"busy": []}}})
            if request.method == "POST" and request.url.path == "/calendar/v3/calendars/primary/events":
                return httpx.Response(
                    200,
                    json={
                        "id": f"gcal-evt-{len(delete_calls) + 1}",
                        "status": "confirmed",
                        "start": {"dateTime": "2026-12-20T10:00:00+05:00"},
                        "end": {"dateTime": "2026-12-20T10:30:00+05:00"},
                    },
                )
            if request.method == "DELETE":
                delete_calls.append(request.url.path)
                # Simulate event already removed manually on Google Calendar -> HTTP 410 Gone
                return httpx.Response(410, json={"error": {"message": "Resource has been deleted"}})
            return httpx.Response(404)

        google_provider = GoogleCalendarProvider(
            client_id="cid",
            client_secret="csecret",
            encryption_key=key,
            transport=httpx.MockTransport(google_handler),
        )
        service = AppointmentService(calendar_provider=google_provider)
        biz = await _create_business_with_optional_calendar(
            connected=True,
            calendar_id="primary",
            encryption_key=key,
        )

        day = _future_local_date(4)
        slot_one = _local_dt(day, 9, 0)
        slot_two = _local_dt(day, 10, 0)

        try:
            async with async_session_factory() as db:
                # 1. Cancel handles Google 410 Gone idempotently
                appt1 = await service.create_appointment(
                    db,
                    business_id=biz.id,
                    payload=AppointmentCreate(
                        customer_name="Gone Event Customer",
                        customer_phone="+923001119991",
                        scheduled_at=slot_one,
                        duration_minutes=30,
                    ),
                )
                cancelled1 = await service.cancel_appointment(
                    db,
                    business_id=biz.id,
                    appointment_id=appt1.id,
                )
                assert cancelled1.status == AppointmentStatus.CANCELLED.value
                assert len(delete_calls) == 1

                # 2. Completing an appointment must NEVER delete its Google event, and blocks subsequent cancel
                appt2 = await service.create_appointment(
                    db,
                    business_id=biz.id,
                    payload=AppointmentCreate(
                        customer_name="Completed Customer",
                        customer_phone="+923001119992",
                        scheduled_at=slot_two,
                        duration_minutes=30,
                    ),
                )
                completed = await service.update_appointment(
                    db,
                    business_id=biz.id,
                    appointment_id=appt2.id,
                    payload=AppointmentUpdate(status=AppointmentStatus.COMPLETED),
                )
                assert completed.status == AppointmentStatus.COMPLETED.value
                assert len(delete_calls) == 1  # No extra DELETE called

                with pytest.raises(AppointmentTransitionError):
                    await service.cancel_appointment(
                        db,
                        business_id=biz.id,
                        appointment_id=appt2.id,
                    )
                assert len(delete_calls) == 1
        finally:
            await _cleanup(biz.id)

    @pytest.mark.asyncio
    async def test_tenant_isolation_between_connected_and_disconnected_businesses(self, monkeypatch, caplog):
        key = _new_key()
        monkeypatch.setattr(settings, "ENCRYPTION_KEY", SecretStr(key))

        day = _future_local_date(4)
        busy_for_a = CalendarBusyInterval(
            start_at=_local_dt(day, 10, 0),
            end_at=_local_dt(day, 10, 30),
        )
        provider_a = SpyCalendarProvider(busy_intervals=[busy_for_a])
        service = AppointmentService(calendar_provider=provider_a)

        biz_a = await _create_business_with_optional_calendar(
            name="Tenant A Connected",
            connected=True,
            calendar_id="cal-a@group.calendar.google.com",
            encryption_key=key,
        )
        biz_b = await _create_business_with_optional_calendar(
            name="Tenant B Disconnected",
            connected=False,
        )

        try:
            with caplog.at_level(logging.DEBUG, logger="agentdesk"):
                async with async_session_factory() as db:
                    # Tenant A sees Google busy slot blocked at 10:00
                    with pytest.raises(AppointmentConflictError):
                        await service.create_appointment(
                            db,
                            business_id=biz_a.id,
                            payload=AppointmentCreate(
                                customer_name="Tenant A User",
                                customer_phone="+923007771111",
                                scheduled_at=_local_dt(day, 10, 0),
                                duration_minutes=30,
                            ),
                        )

                    # Tenant B is completely unaffected by Tenant A's Google Calendar and books 10:00 locally
                    b_appt = await service.create_appointment(
                        db,
                        business_id=biz_b.id,
                        payload=AppointmentCreate(
                            customer_name="Tenant B User",
                            customer_phone="+923007772222",
                            scheduled_at=_local_dt(day, 10, 0),
                            duration_minutes=30,
                        ),
                    )
                    assert b_appt.google_event_id is None

            assert "1//0gSyncTestRefreshSecret" not in caplog.text
        finally:
            await _cleanup(biz_a.id, biz_b.id)
