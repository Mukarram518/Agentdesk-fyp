"""Focused tests for Phase 9 — AppointmentRepository & AppointmentService."""

import asyncio
from datetime import date, datetime, timedelta, timezone
import uuid
from zoneinfo import ZoneInfo

import pytest

from app.models import (
    Appointment,
    AppointmentStatus,
    Business,
)
from app.models.business import WEEKDAY_KEYS, default_operating_hours
from app.repositories.conversation_repository import conversation_repository
from app.schemas.appointment import (
    AppointmentCreate,
    AppointmentFilterParams,
    AppointmentUpdate,
)
from app.core.database import async_session_factory
from app.services.appointment_service import (
    AppointmentConflictError,
    AppointmentNotFoundError,
    AppointmentOutsideOperatingHoursError,
    AppointmentOwnershipError,
    AppointmentPastTimeError,
    AppointmentTransitionError,
    AppointmentValidationError,
    appointment_service,
)


def _open_schedule(*, open_str: str = "09:00", close_str: str = "12:00") -> dict:
    hours = default_operating_hours()
    for day in WEEKDAY_KEYS:
        hours[day] = {"is_open": True, "intervals": [{"open": open_str, "close": close_str}]}
    return hours


def _future_local_date(days_ahead: int = 3, tz_name: str = "Asia/Karachi") -> date:
    return (datetime.now(ZoneInfo(tz_name)) + timedelta(days=days_ahead)).date()


def _local_dt(target_date: date, hour: int, minute: int = 0, tz_name: str = "Asia/Karachi") -> datetime:
    return datetime(target_date.year, target_date.month, target_date.day, hour, minute, tzinfo=ZoneInfo(tz_name))


async def _create_business(
    db,
    *,
    tz: str = "Asia/Karachi",
    operating_hours: dict | None = None,
    duration: int = 30,
) -> Business:
    biz = Business(
        name=f"Service Test Biz {uuid.uuid4().hex[:6]}",
        slug=f"svc-biz-{uuid.uuid4().hex[:10]}",
        is_active=True,
        timezone=tz,
        operating_hours=operating_hours if operating_hours is not None else _open_schedule(),
        default_appointment_duration_minutes=duration,
    )
    db.add(biz)
    await db.commit()
    await db.refresh(biz)
    return biz


async def _cleanup_businesses(*business_ids: uuid.UUID) -> None:
    async with async_session_factory() as db:
        for bid in business_ids:
            biz = await db.get(Business, bid)
            if biz is not None:
                await db.delete(biz)
        await db.commit()


# ---------------------------------------------------------------------------
# 1. Schema Validation
# ---------------------------------------------------------------------------


def test_appointment_schemas_enforce_strict_validation():
    future_iso = _local_dt(_future_local_date(), 10, 0)

    # Requires contact + valid name + forbids extra fields + rejects naive timestamps
    with pytest.raises(ValueError):
        AppointmentCreate(customer_name="Ali Khan", scheduled_at=future_iso)

    with pytest.raises(ValueError):
        AppointmentCreate(
            customer_name="Ali Khan",
            customer_phone="+923001234567",
            scheduled_at=future_iso.replace(tzinfo=None),
        )

    with pytest.raises(ValueError):
        AppointmentCreate(
            customer_name="Ali Khan",
            customer_phone="+923001234567",
            scheduled_at=future_iso,
            business_id=str(uuid.uuid4()),
        )

    with pytest.raises(ValueError):
        AppointmentCreate(
            customer_name="Ali Khan",
            customer_phone="+923001234567",
            scheduled_at=future_iso,
            status="cancelled",
        )

    with pytest.raises(ValueError):
        AppointmentCreate(
            customer_name="Ali Khan",
            customer_phone="+923001234567",
            scheduled_at=future_iso,
            duration_minutes=True,  # bool rejected
        )

    # No invented maximum duration cap
    long_appt = AppointmentCreate(
        customer_name="Ali Khan",
        customer_email="ALI@Example.COM",
        scheduled_at=future_iso,
        duration_minutes=600,
    )
    assert long_appt.customer_email == "ali@example.com"
    assert long_appt.duration_minutes == 600

    with pytest.raises(ValueError):
        AppointmentUpdate()  # empty body rejected


# ---------------------------------------------------------------------------
# 2. Availability, Operating Hours, Past Times & Non-Blocking Statuses
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_availability_respects_timezone_duration_and_blocking_statuses():
    target_date = _future_local_date(4, "Asia/Karachi")
    # 09:00..11:00 in Asia/Karachi = 4 slots of 30m (09:00, 09:30, 10:00, 10:30)
    hours = default_operating_hours()
    weekday = WEEKDAY_KEYS[target_date.weekday()]
    hours[weekday] = {"is_open": True, "intervals": [{"open": "09:00", "close": "11:00"}]}

    async with async_session_factory() as db:
        biz = await _create_business(db, tz="Asia/Karachi", operating_hours=hours, duration=30)

    try:
        # Check closed day returns empty is_open=False
        closed_date = target_date + timedelta(days=1)
        async with async_session_factory() as db:
            closed_avail = await appointment_service.get_availability(
                db, business_id=biz.id, target_date=closed_date
            )
            assert closed_avail.is_open is False
            assert closed_avail.slots == []

        # Book 09:30 confirmed (blocks) and create a cancelled 10:00 + completed 10:30 directly (non-blocking)
        async with async_session_factory() as db:
            confirmed = await appointment_service.create_appointment(
                db,
                business_id=biz.id,
                payload=AppointmentCreate(
                    customer_name="Sara Ahmed",
                    customer_phone="+923001112233",
                    scheduled_at=_local_dt(target_date, 9, 30),
                ),
            )
            cancelled_row = Appointment(
                business_id=biz.id,
                customer_name="Cancelled User",
                customer_email="cancel@example.com",
                scheduled_at=_local_dt(target_date, 10, 0).astimezone(timezone.utc),
                duration_minutes=30,
                status=AppointmentStatus.CANCELLED.value,
            )
            completed_row = Appointment(
                business_id=biz.id,
                customer_name="Completed User",
                customer_email="done@example.com",
                scheduled_at=_local_dt(target_date, 10, 30).astimezone(timezone.utc),
                duration_minutes=30,
                status=AppointmentStatus.COMPLETED.value,
            )
            db.add_all([cancelled_row, completed_row])
            await db.commit()

        async with async_session_factory() as db:
            avail = await appointment_service.get_availability(
                db, business_id=biz.id, target_date=target_date
            )
            assert avail.is_open is True
            assert avail.timezone == "Asia/Karachi"
            assert avail.duration_minutes == 30
            slot_starts = [s.start_at.strftime("%H:%M") for s in avail.slots]
            assert slot_starts == ["09:00", "10:00", "10:30"]
            assert avail.slots[0].start_at.tzinfo == ZoneInfo("Asia/Karachi")

            # Custom 60-min duration steps by 60 from 09:00 -> 09:00..10:00 (blocked by 09:30) and 10:00..11:00 (free!)
            avail_60 = await appointment_service.get_availability(
                db, business_id=biz.id, target_date=target_date, duration_minutes=60
            )
            assert [s.start_at.strftime("%H:%M") for s in avail_60.slots] == ["10:00"]

            # Past cutoff skips 09:00 when now_utc is 09:10 local
            now_0910 = _local_dt(target_date, 9, 10).astimezone(timezone.utc)
            avail_later = await appointment_service.get_availability(
                db, business_id=biz.id, target_date=target_date, now_utc=now_0910
            )
            assert [s.start_at.strftime("%H:%M") for s in avail_later.slots] == ["10:00", "10:30"]

            assert confirmed.status == AppointmentStatus.CONFIRMED.value
    finally:
        await _cleanup_businesses(biz.id)


@pytest.mark.asyncio
async def test_past_and_outside_operating_hours_rejected():
    target_date = _future_local_date(5, "Asia/Karachi")
    hours = default_operating_hours()
    hours[WEEKDAY_KEYS[target_date.weekday()]] = {
        "is_open": True,
        "intervals": [{"open": "10:00", "close": "11:00"}],
    }

    async with async_session_factory() as db:
        biz = await _create_business(db, tz="Asia/Karachi", operating_hours=hours, duration=30)

    try:
        async with async_session_factory() as db:
            # Past appointment rejected
            with pytest.raises(AppointmentPastTimeError):
                await appointment_service.create_appointment(
                    db,
                    business_id=biz.id,
                    payload=AppointmentCreate(
                        customer_name="Past Customer",
                        customer_phone="+923001234567",
                        scheduled_at=datetime.now(timezone.utc) - timedelta(hours=1),
                    ),
                )

            # Closed day rejected
            with pytest.raises(AppointmentOutsideOperatingHoursError):
                await appointment_service.create_appointment(
                    db,
                    business_id=biz.id,
                    payload=AppointmentCreate(
                        customer_name="Closed Customer",
                        customer_phone="+923001234567",
                        scheduled_at=_local_dt(target_date + timedelta(days=1), 10, 0),
                    ),
                )

            # Extending past close (10:45 + 30m = 11:15 > 11:00) rejected
            with pytest.raises(AppointmentOutsideOperatingHoursError):
                await appointment_service.create_appointment(
                    db,
                    business_id=biz.id,
                    payload=AppointmentCreate(
                        customer_name="Late Customer",
                        customer_phone="+923001234567",
                        scheduled_at=_local_dt(target_date, 10, 45),
                    ),
                )
    finally:
        await _cleanup_businesses(biz.id)


# ---------------------------------------------------------------------------
# 3. Transitions, Cancellation, Customer Ownership Verification & Concurrency
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_status_transition_matrix_enforced():
    target_date = _future_local_date(6, "Asia/Karachi")
    async with async_session_factory() as db:
        biz = await _create_business(db)

    try:
        async with async_session_factory() as db:
            # 1. Pending appointment: only pending -> confirmed or cancelled allowed
            pending_appt = await appointment_service.create_appointment(
                db,
                business_id=biz.id,
                payload=AppointmentCreate(
                    customer_name="Pending User",
                    customer_email="pending@example.com",
                    scheduled_at=_local_dt(target_date, 9, 0),
                    status=AppointmentStatus.PENDING,
                ),
            )
            # Editing time or duration on pending must be rejected
            with pytest.raises(AppointmentTransitionError):
                await appointment_service.update_appointment(
                    db,
                    business_id=biz.id,
                    appointment_id=pending_appt.id,
                    payload=AppointmentUpdate(scheduled_at=_local_dt(target_date, 9, 30)),
                )
            with pytest.raises(AppointmentTransitionError):
                await appointment_service.update_appointment(
                    db,
                    business_id=biz.id,
                    appointment_id=pending_appt.id,
                    payload=AppointmentUpdate(duration_minutes=45),
                )
            # Disallowed explicit transitions from pending
            for bad_target in (AppointmentStatus.RESCHEDULED, AppointmentStatus.COMPLETED):
                with pytest.raises(AppointmentTransitionError):
                    await appointment_service.update_appointment(
                        db,
                        business_id=biz.id,
                        appointment_id=pending_appt.id,
                        payload=AppointmentUpdate(status=bad_target),
                    )
            # Allowed: pending -> cancelled
            pending_cancelled = await appointment_service.cancel_appointment(
                db, business_id=biz.id, appointment_id=pending_appt.id
            )
            assert pending_cancelled.status == "cancelled"
            # Terminal cancelled rejects same-timestamp reschedule, same-status update, and outbound changes
            with pytest.raises(AppointmentTransitionError):
                await appointment_service.update_appointment(
                    db,
                    business_id=biz.id,
                    appointment_id=pending_cancelled.id,
                    payload=AppointmentUpdate(scheduled_at=pending_cancelled.scheduled_at),
                )
            for terminal_target in (
                AppointmentStatus.CANCELLED,
                AppointmentStatus.CONFIRMED,
                AppointmentStatus.PENDING,
            ):
                with pytest.raises(AppointmentTransitionError):
                    await appointment_service.update_appointment(
                        db,
                        business_id=biz.id,
                        appointment_id=pending_cancelled.id,
                        payload=AppointmentUpdate(status=terminal_target),
                    )

            # 2. Pending -> Confirmed -> Rescheduled -> Cancelled / Completed
            appt = await appointment_service.create_appointment(
                db,
                business_id=biz.id,
                payload=AppointmentCreate(
                    customer_name="Flow User",
                    customer_email="flow@example.com",
                    scheduled_at=_local_dt(target_date, 9, 0),
                    status=AppointmentStatus.PENDING,
                ),
            )
            appt = await appointment_service.update_appointment(
                db,
                business_id=biz.id,
                appointment_id=appt.id,
                payload=AppointmentUpdate(status=AppointmentStatus.CONFIRMED),
            )
            assert appt.status == "confirmed"

            # Confirmed rejects pending and confirmed+time
            with pytest.raises(AppointmentTransitionError):
                await appointment_service.update_appointment(
                    db,
                    business_id=biz.id,
                    appointment_id=appt.id,
                    payload=AppointmentUpdate(status=AppointmentStatus.PENDING),
                )
            with pytest.raises(AppointmentTransitionError):
                await appointment_service.update_appointment(
                    db,
                    business_id=biz.id,
                    appointment_id=appt.id,
                    payload=AppointmentUpdate(
                        scheduled_at=_local_dt(target_date, 9, 30),
                        status=AppointmentStatus.CONFIRMED,
                    ),
                )

            # Confirmed time edit transitions to rescheduled
            appt = await appointment_service.update_appointment(
                db,
                business_id=biz.id,
                appointment_id=appt.id,
                payload=AppointmentUpdate(scheduled_at=_local_dt(target_date, 9, 30)),
            )
            assert appt.status == "rescheduled"

            # Rescheduled cannot edit time/duration or transition to confirmed/pending
            with pytest.raises(AppointmentTransitionError):
                await appointment_service.update_appointment(
                    db,
                    business_id=biz.id,
                    appointment_id=appt.id,
                    payload=AppointmentUpdate(scheduled_at=_local_dt(target_date, 10, 0)),
                )
            with pytest.raises(AppointmentTransitionError):
                await appointment_service.update_appointment(
                    db,
                    business_id=biz.id,
                    appointment_id=appt.id,
                    payload=AppointmentUpdate(duration_minutes=60),
                )
            for bad_resched_target in (AppointmentStatus.CONFIRMED, AppointmentStatus.PENDING):
                with pytest.raises(AppointmentTransitionError):
                    await appointment_service.update_appointment(
                        db,
                        business_id=biz.id,
                        appointment_id=appt.id,
                        payload=AppointmentUpdate(status=bad_resched_target),
                    )

            # Rescheduled -> Completed allowed & terminal
            completed = await appointment_service.update_appointment(
                db,
                business_id=biz.id,
                appointment_id=appt.id,
                payload=AppointmentUpdate(status=AppointmentStatus.COMPLETED),
            )
            assert completed.status == "completed"

            # Completed rejects same-timestamp reschedule, same-status update, and cancel
            with pytest.raises(AppointmentTransitionError):
                await appointment_service.update_appointment(
                    db,
                    business_id=biz.id,
                    appointment_id=completed.id,
                    payload=AppointmentUpdate(scheduled_at=completed.scheduled_at),
                )
            with pytest.raises(AppointmentTransitionError):
                await appointment_service.update_appointment(
                    db,
                    business_id=biz.id,
                    appointment_id=completed.id,
                    payload=AppointmentUpdate(status=AppointmentStatus.COMPLETED),
                )
            with pytest.raises(AppointmentTransitionError):
                await appointment_service.cancel_appointment(
                    db, business_id=biz.id, appointment_id=completed.id
                )

            # Also verify confirmed -> completed and rescheduled -> cancelled direct transitions
            appt_c = await appointment_service.create_appointment(
                db,
                business_id=biz.id,
                payload=AppointmentCreate(
                    customer_name="Confirm Complete",
                    customer_phone="+923001112233",
                    scheduled_at=_local_dt(target_date, 10, 30),
                ),
            )
            appt_c = await appointment_service.update_appointment(
                db,
                business_id=biz.id,
                appointment_id=appt_c.id,
                payload=AppointmentUpdate(status=AppointmentStatus.COMPLETED),
            )
            assert appt_c.status == "completed"

            appt_r = await appointment_service.create_appointment(
                db,
                business_id=biz.id,
                payload=AppointmentCreate(
                    customer_name="Resched Cancel",
                    customer_phone="+923001112244",
                    scheduled_at=_local_dt(target_date, 11, 0),
                ),
            )
            appt_r = await appointment_service.update_appointment(
                db,
                business_id=biz.id,
                appointment_id=appt_r.id,
                payload=AppointmentUpdate(scheduled_at=_local_dt(target_date, 11, 30)),
            )
            assert appt_r.status == "rescheduled"
            appt_r = await appointment_service.cancel_appointment(
                db, business_id=biz.id, appointment_id=appt_r.id
            )
            assert appt_r.status == "cancelled"
    finally:
        await _cleanup_businesses(biz.id)


@pytest.mark.asyncio
async def test_customer_ownership_verification_for_reschedule_and_cancel():
    target_date = _future_local_date(7, "Asia/Karachi")
    async with async_session_factory() as db:
        biz1 = await _create_business(db)
        biz2 = await _create_business(db)
        conv1 = await conversation_repository.create_conversation(db, business_id=biz1.id)
        conv_other = await conversation_repository.create_conversation(db, business_id=biz1.id)
        conv_biz2 = await conversation_repository.create_conversation(db, business_id=biz2.id)
        await db.commit()

    try:
        async with async_session_factory() as db:
            appt = await appointment_service.create_customer_appointment(
                db,
                business_id=biz1.id,
                conversation_id=conv1.id,
                customer_name="Bilal Tariq",
                customer_phone="0300-1234567",
                customer_email="Bilal@Example.com",
                scheduled_at=_local_dt(target_date, 9, 0),
                service="Dental Checkup",
            )
            assert appt.status == "confirmed"
            assert appt.customer_phone == "+923001234567"
            assert appt.customer_email == "bilal@example.com"

            # Wrong business + conversation fails
            with pytest.raises(AppointmentOwnershipError):
                await appointment_service.reschedule_customer_appointment(
                    db,
                    business_id=biz2.id,
                    conversation_id=conv1.id,
                    appointment_id=appt.id,
                    new_scheduled_at=_local_dt(target_date, 10, 0),
                    customer_phone="03001234567",
                )

            # Different conversation in same business fails
            with pytest.raises(AppointmentOwnershipError):
                await appointment_service.reschedule_customer_appointment(
                    db,
                    business_id=biz1.id,
                    conversation_id=conv_other.id,
                    appointment_id=appt.id,
                    new_scheduled_at=_local_dt(target_date, 10, 0),
                    customer_phone="03001234567",
                )

            # Wrong contact fails
            with pytest.raises(AppointmentOwnershipError):
                await appointment_service.cancel_customer_appointment(
                    db,
                    business_id=biz1.id,
                    conversation_id=conv1.id,
                    appointment_id=appt.id,
                    customer_phone="03009999999",
                )

            # Missing contact fails
            with pytest.raises(AppointmentValidationError):
                await appointment_service.cancel_customer_appointment(
                    db,
                    business_id=biz1.id,
                    conversation_id=conv1.id,
                    appointment_id=appt.id,
                )

            # Matching phone (even with Urdu numerals) succeeds on confirmed reschedule
            rescheduled = await appointment_service.reschedule_customer_appointment(
                db,
                business_id=biz1.id,
                conversation_id=conv1.id,
                appointment_id=appt.id,
                new_scheduled_at=_local_dt(target_date, 10, 0),
                customer_phone="۰۳۰۰۱۲۳۴۵۶۷",
            )
            assert rescheduled.status == "rescheduled"

            # Customer cannot reschedule an already rescheduled appointment (even with same timestamp)
            with pytest.raises(AppointmentTransitionError):
                await appointment_service.reschedule_customer_appointment(
                    db,
                    business_id=biz1.id,
                    conversation_id=conv1.id,
                    appointment_id=appt.id,
                    new_scheduled_at=rescheduled.scheduled_at,
                    customer_phone="03001234567",
                )

            # Matching email (case-insensitive) succeeds on cancel
            cancelled = await appointment_service.cancel_customer_appointment(
                db,
                business_id=biz1.id,
                conversation_id=conv1.id,
                appointment_id=appt.id,
                customer_email="BILAL@example.com",
            )
            assert cancelled.status == "cancelled"

            # Legacy DB row storing un-prefixed local '03007778899' still matches '+923007778899'
            from sqlalchemy import text as sa_text

            legacy_appt = await appointment_service.create_customer_appointment(
                db,
                business_id=biz1.id,
                conversation_id=conv1.id,
                customer_name="Legacy Row Customer",
                customer_phone="03007778899",
                scheduled_at=_local_dt(target_date, 11, 0),
                service="Checkup",
            )
            await db.execute(
                sa_text("UPDATE appointments SET customer_phone = '03007778899' WHERE id = :aid"),
                {"aid": legacy_appt.id},
            )
            await db.commit()
            legacy_rescheduled = await appointment_service.reschedule_customer_appointment(
                db,
                business_id=biz1.id,
                conversation_id=conv1.id,
                appointment_id=legacy_appt.id,
                new_scheduled_at=_local_dt(target_date, 11, 30),
                customer_phone="+92 300 7778899",
            )
            assert legacy_rescheduled.status == "rescheduled"

            # Customer cannot reschedule cancelled appointment even with the exact same timestamp
            with pytest.raises(AppointmentTransitionError):
                await appointment_service.reschedule_customer_appointment(
                    db,
                    business_id=biz1.id,
                    conversation_id=conv1.id,
                    appointment_id=appt.id,
                    new_scheduled_at=cancelled.scheduled_at,
                    customer_email="bilal@example.com",
                )

            # Customer cannot reschedule or cancel an owner-created appointment with conversation_id=None
            owner_appt = await appointment_service.create_appointment(
                db,
                business_id=biz1.id,
                payload=AppointmentCreate(
                    customer_name="Owner Booked",
                    customer_phone="+923001119999",
                    scheduled_at=_local_dt(target_date, 11, 0),
                ),
            )
            assert owner_appt.conversation_id is None
            with pytest.raises(AppointmentOwnershipError):
                await appointment_service.reschedule_customer_appointment(
                    db,
                    business_id=biz1.id,
                    conversation_id=conv1.id,
                    appointment_id=owner_appt.id,
                    new_scheduled_at=_local_dt(target_date, 11, 30),
                    customer_phone="+923001119999",
                )
            with pytest.raises(AppointmentOwnershipError):
                await appointment_service.cancel_customer_appointment(
                    db,
                    business_id=biz1.id,
                    conversation_id=conv1.id,
                    appointment_id=owner_appt.id,
                    customer_phone="+923001119999",
                )

            # Cross-tenant conversation creation rejected
            with pytest.raises(AppointmentOwnershipError):
                await appointment_service.create_customer_appointment(
                    db,
                    business_id=biz1.id,
                    conversation_id=conv_biz2.id,
                    customer_name="Intruder",
                    customer_phone="+923001234567",
                    scheduled_at=_local_dt(target_date, 11, 0),
                )
    finally:
        await _cleanup_businesses(biz1.id, biz2.id)


@pytest.mark.asyncio
async def test_concurrent_slot_booking_enforces_single_winner_via_db_constraint():
    target_date = _future_local_date(8, "Asia/Karachi")
    slot_time = _local_dt(target_date, 10, 0)

    async with async_session_factory() as db:
        biz = await _create_business(db)

    try:
        async def _book(name: str, phone: str):
            async with async_session_factory() as session:
                return await appointment_service.create_appointment(
                    session,
                    business_id=biz.id,
                    payload=AppointmentCreate(
                        customer_name=name,
                        customer_phone=phone,
                        scheduled_at=slot_time,
                    ),
                )

        results = await asyncio.gather(
            _book("Racer One", "+923001110001"),
            _book("Racer Two", "+923001110002"),
            return_exceptions=True,
        )
        successes = [r for r in results if isinstance(r, Appointment)]
        conflicts = [r for r in results if isinstance(r, AppointmentConflictError)]
        assert len(successes) == 1
        assert len(conflicts) == 1

        async with async_session_factory() as db:
            listed = await appointment_service.list_appointments(
                db, business_id=biz.id, filters=AppointmentFilterParams()
            )
            assert listed.total == 1
    finally:
        await _cleanup_businesses(biz.id)
