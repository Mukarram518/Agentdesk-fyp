"""Tests for AgentDesk Phase 9 — Appointment & Business Booking Database Foundation."""

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import uuid
from zoneinfo import ZoneInfo

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError

from app.core.config import get_settings
from app.core.database import (
    async_session_factory,
    enforce_test_database_isolation,
    engine,
)
from app.models import (
    ACTIVE_APPOINTMENT_STATUSES,
    Appointment,
    AppointmentStatus,
    Base,
    Business,
    Conversation,
    NON_BLOCKING_APPOINTMENT_STATUSES,
    PERMITTED_APPOINTMENT_STATUS_TRANSITIONS,
    VALID_APPOINTMENT_STATUSES,
)
from app.models.business import (
    DEFAULT_APPOINTMENT_DURATION_MINUTES,
    DEFAULT_BUSINESS_TIMEZONE,
    WEEKDAY_KEYS,
    default_operating_hours,
)
from app.models.conversation import ConversationChannel
from app.repositories.conversation_repository import conversation_repository


async def _create_business(db, name: str = "Booking Test Biz") -> Business:
    biz = Business(
        name=name,
        slug=f"booking-biz-{uuid.uuid4().hex[:10]}",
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
# 1. Business Model Defaults & Booking Field Validation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_business_booking_defaults_persist_cleanly():
    """Businesses default to Asia/Karachi, 30-min duration, and all 7 days closed."""
    async with async_session_factory() as db:
        biz = await _create_business(db)
        try:
            assert biz.timezone == DEFAULT_BUSINESS_TIMEZONE == "Asia/Karachi"
            assert biz.default_appointment_duration_minutes == DEFAULT_APPOINTMENT_DURATION_MINUTES == 30
            assert set(biz.operating_hours.keys()) == set(WEEKDAY_KEYS)
            for day in WEEKDAY_KEYS:
                assert biz.operating_hours[day] == {"is_open": False, "intervals": []}

            # Ensure fresh per-instance dict copies
            copy_a = default_operating_hours()
            copy_a["monday"]["is_open"] = True
            copy_a["monday"]["intervals"].append({"open": "09:00", "close": "17:00"})
            assert default_operating_hours()["monday"] == {"is_open": False, "intervals": []}
        finally:
            await _delete_businesses(db, biz.id)


def test_business_booking_field_validation():
    """Validates IANA timezones, structured weekday operating_hours, and positive duration."""
    biz = Business(name="Valid Clinic", slug="valid-clinic-1")

    biz.timezone = "UTC"
    assert biz.timezone == "UTC"

    biz.timezone = "Asia/Karachi"
    assert biz.timezone == "Asia/Karachi"
    assert ZoneInfo("Asia/Karachi").key == "Asia/Karachi"

    # Large custom duration works (no invented upper limit)
    biz.default_appointment_duration_minutes = 600
    assert biz.default_appointment_duration_minutes == 600

    valid_hours = default_operating_hours()
    valid_hours["monday"] = {"is_open": True, "intervals": [{"open": "09:00", "close": "17:00"}]}
    valid_hours["tuesday"] = {
        "is_open": True,
        "intervals": [
            {"open": "09:00", "close": "12:00"},
            {"open": "12:00", "close": "17:00"},
        ],
    }
    biz.operating_hours = valid_hours
    assert biz.operating_hours["monday"]["is_open"] is True
    assert len(biz.operating_hours["tuesday"]["intervals"]) == 2

    for invalid_tz in (
        "Mars/Olympus",
        "Asia/FakeCity",
        "Asia/Karachi..",
        "Asia/1234",
        "America/Foo/Bar",
        "   ",
    ):
        with pytest.raises(ValueError):
            biz.timezone = invalid_tz

    with pytest.raises(ValueError):
        biz.default_appointment_duration_minutes = 0

    with pytest.raises(ValueError):
        biz.default_appointment_duration_minutes = -15

    # Closed day with intervals must fail
    with pytest.raises(ValueError):
        bad_hours = default_operating_hours()
        bad_hours["monday"] = {"is_open": False, "intervals": [{"open": "09:00", "close": "10:00"}]}
        biz.operating_hours = bad_hours

    # Open day with empty intervals must fail
    with pytest.raises(ValueError):
        bad_hours = default_operating_hours()
        bad_hours["monday"] = {"is_open": True, "intervals": []}
        biz.operating_hours = bad_hours

    # Trailing newline in HH:MM time strings must fail
    for trailing_bad in (
        {"open": "09:00\n", "close": "17:00"},
        {"open": "09:00", "close": "17:00\n"},
    ):
        with pytest.raises(ValueError):
            bad_hours = default_operating_hours()
            bad_hours["monday"] = {"is_open": True, "intervals": [trailing_bad]}
            biz.operating_hours = bad_hours

    # Open >= Close must fail
    for order_bad in (
        {"open": "17:00", "close": "09:00"},
        {"open": "12:00", "close": "12:00"},
    ):
        with pytest.raises(ValueError):
            bad_hours = default_operating_hours()
            bad_hours["monday"] = {"is_open": True, "intervals": [order_bad]}
            biz.operating_hours = bad_hours

    # Overlapping intervals must fail
    with pytest.raises(ValueError):
        bad_hours = default_operating_hours()
        bad_hours["monday"] = {
            "is_open": True,
            "intervals": [
                {"open": "09:00", "close": "12:00"},
                {"open": "11:30", "close": "13:00"},
            ],
        }
        biz.operating_hours = bad_hours


# ---------------------------------------------------------------------------
# 2. Appointment Model Metadata, Defaults, Statuses & Contact Validation
# ---------------------------------------------------------------------------


def test_appointment_model_registration_enums_and_transitions():
    """Appointment is registered in Base.metadata with approved lowercase statuses and transitions."""
    assert "appointments" in Base.metadata.tables
    assert VALID_APPOINTMENT_STATUSES == {
        "pending",
        "confirmed",
        "rescheduled",
        "cancelled",
        "completed",
    }
    assert ACTIVE_APPOINTMENT_STATUSES == {"pending", "confirmed", "rescheduled"}
    assert NON_BLOCKING_APPOINTMENT_STATUSES == {"cancelled", "completed"}
    assert PERMITTED_APPOINTMENT_STATUS_TRANSITIONS["pending"] == {
        "confirmed",
        "cancelled",
    }
    assert PERMITTED_APPOINTMENT_STATUS_TRANSITIONS["confirmed"] == {
        "rescheduled",
        "cancelled",
        "completed",
    }
    assert PERMITTED_APPOINTMENT_STATUS_TRANSITIONS["rescheduled"] == {
        "cancelled",
        "completed",
    }
    assert PERMITTED_APPOINTMENT_STATUS_TRANSITIONS["cancelled"] == frozenset()
    assert PERMITTED_APPOINTMENT_STATUS_TRANSITIONS["completed"] == frozenset()


def test_appointment_orm_validation_reuses_contact_validation():
    """ORM validates customer_name, phone/email contact formats, timezone awareness, and duration."""
    b_id = uuid.uuid4()
    pkt_tz = timezone(timedelta(hours=5))
    slot_time = datetime(2026, 12, 10, 14, 0, tzinfo=pkt_tz)

    appt = Appointment(
        business_id=b_id,
        customer_name="  Ayesha   Tariq  ",
        customer_phone="۰۳۰۰-۱۲۳۴۵۶۷",
        customer_email="  Ayesha@Example.COM  ",
        scheduled_at=slot_time,
    )
    assert appt.customer_name == "Ayesha   Tariq"
    assert appt.customer_phone == "+923001234567"
    assert appt.customer_email == "ayesha@example.com"
    assert appt.scheduled_at.tzinfo == timezone.utc
    assert appt.scheduled_at == datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)
    assert appt.google_event_id is None

    with pytest.raises(ValueError):
        Appointment(
            business_id=b_id,
            customer_name="   ",
            customer_phone="+923001234567",
            scheduled_at=slot_time,
        )

    with pytest.raises(ValueError):
        Appointment(
            business_id=b_id,
            customer_name="Ali",
            customer_phone="12345",
            scheduled_at=slot_time,
        )

    with pytest.raises(ValueError):
        Appointment(
            business_id=b_id,
            customer_name="Ali",
            customer_email="not-an-email",
            scheduled_at=slot_time,
        )

    with pytest.raises(ValueError):
        Appointment(
            business_id=b_id,
            customer_name="Ali",
            customer_email="ali@example.com",
            scheduled_at=datetime(2026, 12, 10, 14, 0),  # naive
        )

    with pytest.raises(ValueError):
        Appointment(
            business_id=b_id,
            customer_name="Ali",
            customer_email="ali@example.com",
            scheduled_at=slot_time,
            duration_minutes=0,
        )


# ---------------------------------------------------------------------------
# 3. PostgreSQL Constraints, Overlap Exclusion & Tenant Isolation Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_appointment_defaults_and_db_constraints():
    """Verifies DB defaults, contact-presence CHECK, cross-tenant conversation FK, and cascades."""
    async with async_session_factory() as db:
        biz_a = await _create_business(db, "Appt Biz A")
        biz_b = await _create_business(db, "Appt Biz B")
        biz_a_id, biz_b_id = biz_a.id, biz_b.id
        try:
            conv_a = await conversation_repository.create_conversation(
                db, business_id=biz_a_id, channel=ConversationChannel.WEB.value
            )
            conv_b = await conversation_repository.create_conversation(
                db, business_id=biz_b_id, channel=ConversationChannel.WEB.value
            )
            conv_a_id, conv_b_id = conv_a.id, conv_b.id
            await db.commit()

            slot = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)

            # 1. Valid appointment defaults status='confirmed', duration_minutes=30, google_event_id=None
            appt = Appointment(
                business_id=biz_a_id,
                conversation_id=conv_a_id,
                customer_name="Bilal Khan",
                customer_phone="+923001112233",
                scheduled_at=slot,
                service="Dental Checkup",
            )
            db.add(appt)
            await db.commit()
            await db.refresh(appt)
            appt_id = appt.id
            assert appt.status == AppointmentStatus.CONFIRMED.value
            assert appt.duration_minutes == 30
            assert appt.google_event_id is None
            assert appt.created_at is not None

            # 2. Missing both customer_phone and customer_email rejected by DB CHECK constraint
            missing_contact = Appointment(
                business_id=biz_a_id,
                customer_name="No Contact",
                scheduled_at=slot + timedelta(hours=2),
            )
            db.add(missing_contact)
            with pytest.raises(IntegrityError):
                await db.commit()
            await db.rollback()

            # 3. Cross-tenant conversation_id rejected by composite FK fk_appointments_conversation_business
            cross_tenant_appt = Appointment(
                business_id=biz_a_id,
                conversation_id=conv_b_id,
                customer_name="Cross Tenant",
                customer_email="cross@example.com",
                scheduled_at=slot + timedelta(hours=3),
            )
            db.add(cross_tenant_appt)
            with pytest.raises(IntegrityError):
                await db.commit()
            await db.rollback()

            # 4. Raw SQL invalid status & non-positive duration rejected by DB CHECK constraints
            with pytest.raises(IntegrityError):
                await db.execute(
                    text(
                        "INSERT INTO appointments "
                        "(business_id, customer_name, customer_email, scheduled_at, duration_minutes, status) "
                        "VALUES (:bid, 'Bad Status', 'bad@example.com', :sched, 30, 'invalid_status')"
                    ),
                    {"bid": biz_a_id, "sched": slot + timedelta(hours=4)},
                )
            await db.rollback()

            with pytest.raises(IntegrityError):
                await db.execute(
                    text(
                        "INSERT INTO appointments "
                        "(business_id, customer_name, customer_email, scheduled_at, duration_minutes, status) "
                        "VALUES (:bid, 'Bad Dur', 'dur@example.com', :sched, 0, 'confirmed')"
                    ),
                    {"bid": biz_a_id, "sched": slot + timedelta(hours=5)},
                )
            await db.rollback()

            # 5. Deleting conversation sets conversation_id=NULL without deleting appointment
            conv_a_row = await db.get(Conversation, conv_a_id)
            assert conv_a_row is not None
            await db.delete(conv_a_row)
            await db.commit()
            refreshed = await db.get(Appointment, appt_id)
            assert refreshed is not None
            assert refreshed.conversation_id is None
        finally:
            await _delete_businesses(db, biz_a_id, biz_b_id)


@pytest.mark.asyncio
async def test_appointment_overlap_exclusion_constraint():
    """Verifies GiST overlap guard enforces one active booking per business while ignoring cancelled/completed."""
    async with async_session_factory() as db:
        biz_a = await _create_business(db, "Overlap Biz A")
        biz_b = await _create_business(db, "Overlap Biz B")
        biz_a_id, biz_b_id = biz_a.id, biz_b.id
        pkt_tz = timezone(timedelta(hours=5))
        try:
            # 10:00 - 10:30 UTC (equals 15:00 - 15:30 Asia/Karachi)
            t10_utc = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)

            for active_status in ("confirmed", "pending", "rescheduled"):
                first = Appointment(
                    business_id=biz_a_id,
                    customer_name="Primary Customer",
                    customer_email="primary@example.com",
                    scheduled_at=t10_utc,
                    duration_minutes=30,
                    status=active_status,
                )
                db.add(first)
                await db.commit()
                first_id = first.id

                # Overlapping +05:00 instant (15:15 PKT = 10:15 UTC) must fail
                overlap = Appointment(
                    business_id=biz_a_id,
                    customer_name="Overlapping Customer",
                    customer_email="overlap@example.com",
                    scheduled_at=datetime(2026, 12, 20, 15, 15, tzinfo=pkt_tz),
                    duration_minutes=30,
                )
                db.add(overlap)
                with pytest.raises(IntegrityError):
                    await db.commit()
                await db.rollback()

                # Clean up active row before next loop status
                await db.execute(
                    text("DELETE FROM appointments WHERE id = :aid"),
                    {"aid": first_id},
                )
                await db.commit()

            # Long 90-minute active appointment (10:00 - 11:30 UTC) blocks 11:00 UTC overlap
            long_appt = Appointment(
                business_id=biz_a_id,
                customer_name="Long Session",
                customer_phone="+923009998877",
                scheduled_at=t10_utc,
                duration_minutes=90,
                status="confirmed",
            )
            db.add(long_appt)
            await db.commit()
            long_appt_id = long_appt.id

            mid_overlap = Appointment(
                business_id=biz_a_id,
                customer_name="Mid Overlap",
                customer_phone="+923009998866",
                scheduled_at=t10_utc + timedelta(minutes=60),
                duration_minutes=30,
            )
            db.add(mid_overlap)
            with pytest.raises(IntegrityError):
                await db.commit()
            await db.rollback()

            # Adjacent back-to-back appointment starting at exact boundary (11:30 UTC) succeeds
            adjacent = Appointment(
                business_id=biz_a_id,
                customer_name="Next Customer",
                customer_email="next@example.com",
                scheduled_at=t10_utc + timedelta(minutes=90),
                duration_minutes=30,
            )
            db.add(adjacent)
            await db.commit()

            # Different business can book the exact same 10:00 - 11:30 UTC slot
            other_biz = Appointment(
                business_id=biz_b_id,
                customer_name="Biz B Customer",
                customer_email="bizb@example.com",
                scheduled_at=t10_utc,
                duration_minutes=90,
            )
            db.add(other_biz)
            await db.commit()

            # Cancelled and completed appointments do NOT block overlapping rebooking
            long_row = await db.get(Appointment, long_appt_id)
            assert long_row is not None
            long_row.status = AppointmentStatus.CANCELLED.value
            await db.commit()

            rebooked_after_cancel = Appointment(
                business_id=biz_a_id,
                customer_name="Rebooked Customer",
                customer_email="rebook@example.com",
                scheduled_at=t10_utc + timedelta(minutes=15),
                duration_minutes=45,
                status="confirmed",
            )
            db.add(rebooked_after_cancel)
            await db.commit()
            rebooked_id = rebooked_after_cancel.id

            rebooked_row = await db.get(Appointment, rebooked_id)
            assert rebooked_row is not None
            rebooked_row.status = AppointmentStatus.COMPLETED.value
            await db.commit()

            booked_over_completed = Appointment(
                business_id=biz_a_id,
                customer_name="Same Slot After Complete",
                customer_email="aftercomplete@example.com",
                scheduled_at=t10_utc + timedelta(minutes=15),
                duration_minutes=30,
                status="confirmed",
            )
            db.add(booked_over_completed)
            await db.commit()
        finally:
            await _delete_businesses(db, biz_a_id, biz_b_id)


# ---------------------------------------------------------------------------
# 4. Alembic Migration 0014 Upgrade & Downgrade Round-Trip on agentdesk_test
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_alembic_0014_appointments_migration_upgrade_and_downgrade_on_test_db():
    """Verify migration 0014 cleanly downgrades to 0013 and upgrades back to head on agentdesk_test."""
    enforce_test_database_isolation(get_settings().async_database_url)

    backend_dir = Path(__file__).resolve().parents[1]
    alembic_cfg = Config(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))

    script = ScriptDirectory.from_config(alembic_cfg)
    assert script.get_current_head() in (
        "0014_appointments_table",
        "0015_google_calendar_fields",
        "0016_whatsapp_foundation",
        "0017_whatsapp_delivery_states",
        "0018_analytics_snapshots",
        "0019_notification_email",
        "0020_notifications_system",
        "0021_auth_verify_and_reset",
    )
    rev = script.get_revision("0014_appointments_table")
    assert rev is not None
    assert rev.down_revision == "0013_lead_notification_outbox"

    def _inspect_schema(sync_conn):
        inspector = inspect(sync_conn)
        tables = set(inspector.get_table_names())
        biz_cols = {col["name"] for col in inspector.get_columns("businesses")}
        appt_indexes = (
            {idx["name"] for idx in inspector.get_indexes("appointments")}
            if "appointments" in tables
            else set()
        )
        return tables, biz_cols, appt_indexes

    await engine.dispose()
    try:
        await asyncio.to_thread(
            command.downgrade, alembic_cfg, "0013_lead_notification_outbox"
        )
        async with engine.connect() as conn:
            tables_down, biz_cols_down, _ = await conn.run_sync(_inspect_schema)
            rev_row = await conn.execute(
                text("SELECT version_num FROM alembic_version LIMIT 1")
            )
            assert rev_row.scalar_one() == "0013_lead_notification_outbox"

        assert "appointments" not in tables_down
        assert "timezone" not in biz_cols_down
        assert "operating_hours" not in biz_cols_down
        assert "default_appointment_duration_minutes" not in biz_cols_down

        await asyncio.to_thread(
            command.upgrade, alembic_cfg, "0014_appointments_table"
        )
        async with engine.connect() as conn:
            tables_up, biz_cols_up, appt_indexes_up = await conn.run_sync(_inspect_schema)
            rev_row = await conn.execute(
                text("SELECT version_num FROM alembic_version LIMIT 1")
            )
            assert rev_row.scalar_one() == "0014_appointments_table"
            ext_installed = (
                await conn.execute(
                    text("SELECT extname FROM pg_extension WHERE extname = 'btree_gist'")
                )
            ).scalar_one_or_none()
            excl_con = (
                await conn.execute(
                    text(
                        "SELECT contype::text FROM pg_constraint WHERE conname = 'uq_appointments_no_active_overlap'"
                    )
                )
            ).scalar_one_or_none()
    finally:
        await asyncio.to_thread(command.upgrade, alembic_cfg, "head")
        await engine.dispose()

    assert "appointments" in tables_up
    assert {"timezone", "operating_hours", "default_appointment_duration_minutes"}.issubset(
        biz_cols_up
    )
    assert {
        "ix_appointments_business_id",
        "ix_appointments_conversation_id",
        "ix_appointments_business_scheduled",
        "ix_appointments_business_status",
    }.issubset(appt_indexes_up)
    assert ext_installed == "btree_gist"
    assert excl_con == "x"
