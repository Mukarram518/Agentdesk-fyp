"""Comprehensive API, snapshot worker, timezone, migration, and security tests for Phase 15 Analytics."""

import asyncio
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Tuple
import uuid
from zoneinfo import ZoneInfo

from alembic import command
from alembic.config import Config
from arq.cron import next_cron
from httpx import AsyncClient
import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.core.database import async_session_factory, engine
from app.models import (
    AnalyticsSnapshot,
    AppointmentStatus,
    Business,
    BusinessMember,
    ConversationChannel,
    ConversationStatus,
    LeadScore,
    LeadStatus,
    MemberRole,
    MessageRole,
    User,
)
from app.repositories import (
    analytics_repository,
    conversation_repository,
    message_repository,
)
from app.repositories.appointment_repository import appointment_repository
from app.repositories.lead_repository import lead_repository
from app.services.analytics_service import AnalyticsValidationError, analytics_service
from app.worker.settings import WorkerSettings
from app.worker.tasks import generate_daily_analytics_snapshots
from tests.conftest import verify_test_user_email

BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _make_alembic_config() -> Config:
    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    return cfg


async def _register_and_login(async_client: AsyncClient, *, name: str) -> Tuple[uuid.UUID, str]:
    email = f"analytics_{uuid.uuid4().hex[:10]}@example.com"
    password = "StrongPassword123!"
    reg = await async_client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "full_name": name},
    )
    assert reg.status_code == 201, reg.text
    user_id = uuid.UUID(reg.json()["user"]["id"])
    await verify_test_user_email(email)

    login = await async_client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200, login.text
    async_client.cookies.clear()
    token = login.cookies["agentdesk_session"]
    return user_id, token


async def _create_owner_business(
    async_client: AsyncClient,
    *,
    owner_name: str = "Analytics Owner",
    business_name: str = "Analytics Clinic",
) -> Tuple[uuid.UUID, str, uuid.UUID]:
    user_id, token = await _register_and_login(async_client, name=owner_name)
    unique_business_name = f"{business_name} {uuid.uuid4().hex[:6]}"
    res = await async_client.post(
        "/api/v1/businesses",
        headers={"Authorization": f"Bearer {token}"},
        json={"name": unique_business_name},
    )
    assert res.status_code == 201, res.text
    biz_id = uuid.UUID(res.json()["id"])
    return user_id, token, biz_id


async def _cleanup(business_ids: list[uuid.UUID], user_ids: list[uuid.UUID]) -> None:
    async with async_session_factory() as db:
        for bid in business_ids:
            biz = await db.get(Business, bid)
            if biz is not None:
                await db.delete(biz)
        for uid in user_ids:
            user = await db.get(User, uid)
            if user is not None:
                await db.delete(user)
        await db.commit()


@pytest.mark.asyncio
async def test_analytics_migration_0018_upgrade_downgrade_and_constraints(async_client: AsyncClient):
    """Verify Alembic 0018 downgrade/upgrade cycle, schema constraints, and uniqueness."""
    alembic_cfg = _make_alembic_config()

    # Dispose pooled async connections before running Alembic DDL in worker thread
    await engine.dispose()
    try:
        await asyncio.to_thread(command.downgrade, alembic_cfg, "0017_whatsapp_delivery_states")
        async with engine.connect() as conn:
            has_table_after_down = await conn.run_sync(
                lambda sync_conn: inspect(sync_conn).has_table("analytics_snapshots")
            )
        assert has_table_after_down is False
    finally:
        await asyncio.to_thread(command.upgrade, alembic_cfg, "0018_analytics_snapshots")

    async with engine.connect() as conn:
        has_table_after_up = await conn.run_sync(
            lambda sync_conn: inspect(sync_conn).has_table("analytics_snapshots")
        )
        rev = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
    assert has_table_after_up is True
    assert rev == "0018_analytics_snapshots"
    await asyncio.to_thread(command.upgrade, alembic_cfg, "head")
    await engine.dispose()

    # Verify DB-level UNIQUE(business_id, date) and CHECK(non-negative)
    owner_uid, _token, biz_id = await _create_owner_business(async_client)
    try:
        snap_date = date(2026, 12, 10)
        async with async_session_factory() as db:
            db.add(
                AnalyticsSnapshot(
                    business_id=biz_id,
                    date=snap_date,
                    calls=1,
                    chats=2,
                    leads=1,
                    bookings=1,
                    top_intents={"faq": 2},
                )
            )
            await db.commit()

            # Duplicate (business_id, date) rejected by unique constraint
            with pytest.raises(IntegrityError):
                async with db.begin_nested():
                    db.add(
                        AnalyticsSnapshot(
                            business_id=biz_id,
                            date=snap_date,
                            calls=0,
                            chats=0,
                            leads=0,
                            bookings=0,
                        )
                    )
                    await db.flush()

            # Negative count rejected by check constraint
            with pytest.raises(IntegrityError):
                async with db.begin_nested():
                    db.add(
                        AnalyticsSnapshot(
                            business_id=biz_id,
                            date=date(2026, 12, 11),
                            calls=-1,
                            chats=0,
                            leads=0,
                            bookings=0,
                        )
                    )
                    await db.flush()
    finally:
        await _cleanup([biz_id], [owner_uid])


@pytest.mark.asyncio
async def test_analytics_auth_rbac_and_query_validation(async_client: AsyncClient):
    """Verify 401 unauth, 404 no business, 403 non-owner, and 422 invalid date/limit inputs."""
    for path in (
        "/api/v1/analytics/summary",
        "/api/v1/analytics/timeseries",
        "/api/v1/analytics/intents",
    ):
        assert (await async_client.get(path)).status_code == 401

    no_biz_uid, no_biz_tok = await _register_and_login(async_client, name="No Biz User")
    owner_uid, owner_tok, biz_id = await _create_owner_business(async_client)
    staff_uid, staff_tok = await _register_and_login(async_client, name="Staff Member")

    try:
        for path in (
            "/api/v1/analytics/summary",
            "/api/v1/analytics/timeseries",
            "/api/v1/analytics/intents",
        ):
            assert (
                await async_client.get(path, headers={"Authorization": f"Bearer {no_biz_tok}"})
            ).status_code == 404

        async with async_session_factory() as db:
            db.add(
                BusinessMember(
                    business_id=biz_id,
                    user_id=staff_uid,
                    role=MemberRole.MEMBER.value,
                )
            )
            await db.commit()

        for path in (
            "/api/v1/analytics/summary",
            "/api/v1/analytics/timeseries",
            "/api/v1/analytics/intents",
        ):
            assert (
                await async_client.get(path, headers={"Authorization": f"Bearer {staff_tok}"})
            ).status_code == 403

        # Invalid date ranges & bounds -> 422
        for invalid in (
            "/api/v1/analytics/summary?date_from=2026-12-10&date_to=2026-12-01",
            "/api/v1/analytics/timeseries?date_from=2025-01-01&date_to=2026-12-31",
            "/api/v1/analytics/intents?limit=0",
            "/api/v1/analytics/intents?limit=21",
        ):
            res = await async_client.get(
                invalid,
                headers={"Authorization": f"Bearer {owner_tok}"},
            )
            assert res.status_code == 422, f"Expected 422 for {invalid}, got {res.status_code}"
    finally:
        await _cleanup([biz_id], [no_biz_uid, owner_uid, staff_uid])


@pytest.mark.asyncio
async def test_analytics_snapshots_live_merge_timezone_bookings_intents_and_isolation(
    async_client: AsyncClient,
):
    """Verify calls/chats/leads/bookings counts, timezone bucketing, ARQ snapshot idempotency, intents, zero-fill, and tenant isolation."""
    owner_a, tok_a, biz_a = await _create_owner_business(
        async_client, owner_name="Owner A", business_name="Apex Books"
    )
    owner_b, tok_b, biz_b = await _create_owner_business(
        async_client, owner_name="Owner B", business_name="Beacon Dental"
    )

    karachi = ZoneInfo("Asia/Karachi")
    now_utc = datetime.now(timezone.utc)
    today_khi = now_utc.astimezone(karachi).date()
    yesterday_khi = today_khi - timedelta(days=1)
    three_days_ago_khi = today_khi - timedelta(days=3)

    # Yesterday 11:30 AM Asia/Karachi
    yest_local_mid = datetime.combine(yesterday_khi, time(11, 30), tzinfo=karachi).astimezone(
        timezone.utc
    )
    # 20:30 UTC on two_days_ago is 01:30 AM *yesterday* in Asia/Karachi (UTC+5)!
    two_days_ago_khi = today_khi - timedelta(days=2)
    khi_boundary_utc = datetime.combine(two_days_ago_khi, time(20, 30), tzinfo=timezone.utc)
    # Verify boundary actually falls on yesterday_khi in Asia/Karachi
    assert khi_boundary_utc.astimezone(karachi).date() == yesterday_khi

    today_early_utc = datetime.combine(today_khi, time(9, 0), tzinfo=karachi).astimezone(
        timezone.utc
    )
    secret_user_text = "Math ki book ki price kya hai? Private phone 03001234567"

    try:
        async with async_session_factory() as db:
            # Yesterday: 1 voice call + 1 whatsapp chat (at Karachi boundary), 1 lead, 1 booking created yesterday (even if scheduled next month)
            c_voice_yest = await conversation_repository.create_conversation(
                db,
                business_id=biz_a,
                channel=ConversationChannel.VOICE.value,
                language="mixed",
                status=ConversationStatus.COMPLETED.value,
                started_at=yest_local_mid,
            )
            m_voice_yest = await message_repository.create_message(
                db,
                conversation_id=c_voice_yest.id,
                business_id=biz_a,
                role=MessageRole.USER.value,
                content=secret_user_text,  # LEAD intent (price)
            )
            m_voice_yest.created_at = yest_local_mid

            c_wa_yest = await conversation_repository.create_conversation(
                db,
                business_id=biz_a,
                channel=ConversationChannel.WHATSAPP.value,
                language="ur",
                status=ConversationStatus.COMPLETED.value,
                started_at=khi_boundary_utc,
                external_contact_id="923001234567",
            )
            m_wa_yest = await message_repository.create_message(
                db,
                conversation_id=c_wa_yest.id,
                business_id=biz_a,
                role=MessageRole.USER.value,
                content="What are your opening hours?",  # FAQ intent
            )
            m_wa_yest.created_at = khi_boundary_utc

            lead_yest = await lead_repository.create_lead(
                db,
                business_id=biz_a,
                conversation_id=c_voice_yest.id,
                name="Bilal Ahmed",
                contact="+923001234567",
                score=LeadScore.HOT.value,
                status=LeadStatus.NEW.value,
                source_channel=ConversationChannel.VOICE.value,
            )
            lead_yest.created_at = yest_local_mid

            # Appointment CREATED yesterday, scheduled NEXT MONTH -> MUST count in yesterday bookings
            appt_created_yest = await appointment_repository.create_appointment(
                db,
                business_id=biz_a,
                customer_name="Ayesha Khan",
                customer_phone="+923009998877",
                scheduled_at=now_utc + timedelta(days=25),
                duration_minutes=30,
                status=AppointmentStatus.CONFIRMED.value,
            )
            appt_created_yest.created_at = yest_local_mid

            # Appointment CREATED 10 days ago, scheduled TODAY -> MUST NOT count in [three_days_ago..today] bookings
            appt_created_old = await appointment_repository.create_appointment(
                db,
                business_id=biz_a,
                customer_name="Old Created Scheduled Today",
                customer_phone="+923001112244",
                scheduled_at=now_utc + timedelta(hours=2),
                duration_minutes=30,
                status=AppointmentStatus.CONFIRMED.value,
            )
            appt_created_old.created_at = now_utc - timedelta(days=10)

            # Tenant B data (must never leak into Tenant A)
            c_b = await conversation_repository.create_conversation(
                db,
                business_id=biz_b,
                channel=ConversationChannel.VOICE.value,
                language="en",
                status=ConversationStatus.ACTIVE.value,
                started_at=yest_local_mid,
            )
            m_b = await message_repository.create_message(
                db,
                conversation_id=c_b.id,
                business_id=biz_b,
                role=MessageRole.USER.value,
                content="Tenant B confidential booking request",
            )
            m_b.created_at = yest_local_mid
            await db.commit()

        # Verify ARQ cron registration in WorkerSettings
        cron_fns = {job.coroutine for job in WorkerSettings.cron_jobs}
        assert generate_daily_analytics_snapshots in cron_fns

        # Run scheduled ARQ snapshot task twice -> idempotent, creates yesterday & today snapshots
        run1 = await generate_daily_analytics_snapshots(
            {
                "session_factory": async_session_factory,
                "now": now_utc,
                "business_ids": [biz_a, biz_b],
            }
        )
        assert run1["status"] == "completed"
        assert run1["errors"] == 0
        assert run1["businesses_scanned"] == 2
        assert run1["snapshots_upserted"] == 4

        run2 = await generate_daily_analytics_snapshots(
            {
                "session_factory": async_session_factory,
                "now": now_utc,
                "business_ids": [biz_a, biz_b],
            }
        )
        assert run2["status"] == "completed"
        assert run2["errors"] == 0
        assert run2["businesses_scanned"] == 2
        assert run2["snapshots_upserted"] == 4

        # Add a NEW live Web conversation TODAY *after* the snapshot run -> must appear in live merge without double counting yesterday!
        async with async_session_factory() as db:
            c_web_today = await conversation_repository.create_conversation(
                db,
                business_id=biz_a,
                channel=ConversationChannel.WEB.value,
                language="en",
                status=ConversationStatus.ACTIVE.value,
                started_at=today_early_utc,
            )
            m_web_today = await message_repository.create_message(
                db,
                conversation_id=c_web_today.id,
                business_id=biz_a,
                role=MessageRole.USER.value,
                content="Please book an appointment for tomorrow at 3 PM.",  # APPOINTMENT intent
            )
            m_web_today.created_at = today_early_utc

            # Also verify idempotency of snapshots table: still 1 snapshot row per (biz_a, yesterday_khi)
            snaps = await analytics_repository.list_snapshots_in_range(
                db,
                business_id=biz_a,
                date_from=three_days_ago_khi,
                date_to=today_khi,
            )
            assert len([s for s in snaps if s.date == yesterday_khi]) == 1
            await db.commit()

        q = f"date_from={three_days_ago_khi.isoformat()}&date_to={today_khi.isoformat()}"

        # 1. Summary (with forged business_id query ignored!)
        res_sum = await async_client.get(
            f"/api/v1/analytics/summary?{q}&business_id={biz_b}",
            headers={"Authorization": f"Bearer {tok_a}"},
        )
        assert res_sum.status_code == 200, res_sum.text
        sum_data = res_sum.json()
        assert sum_data["business_id"] == str(biz_a)
        assert sum_data["business_timezone"] == "Asia/Karachi"
        assert sum_data["totals"] == {
            "calls": 1,
            "chats": 2,  # 1 WhatsApp yesterday + 1 Web today (no double counting!)
            "total_conversations": 3,
            "leads": 1,
            "bookings": 1,  # Only appt_created_yest; appt_created_old excluded!
        }
        assert sum_data["snapshot_coverage"]["days_in_range"] == 4
        assert sum_data["snapshot_coverage"]["snapshotted_days"] >= 1
        assert sum_data["snapshot_coverage"]["live_days"] >= 1  # today is always live

        dist = {item["channel"]: item for item in sum_data["channel_distribution"]}
        assert dist["web"]["count"] == 1
        assert dist["whatsapp"]["count"] == 1
        assert dist["voice"]["count"] == 1

        # Strict privacy: no raw user messages, phone numbers, or Tenant B strings
        assert secret_user_text not in res_sum.text
        assert "03001234567" not in res_sum.text
        assert "Bilal Ahmed" not in res_sum.text
        assert "Tenant B confidential" not in res_sum.text

        # 2. Timeseries (4 days, zero-filled quiet days, snapshot yesterday + live today)
        res_ts = await async_client.get(
            f"/api/v1/analytics/timeseries?{q}",
            headers={"Authorization": f"Bearer {tok_a}"},
        )
        assert res_ts.status_code == 200, res_ts.text
        points = res_ts.json()["points"]
        assert len(points) == 4
        assert [p["date"] for p in points] == [
            (three_days_ago_khi + timedelta(days=i)).isoformat() for i in range(4)
        ]
        by_date = {p["date"]: p for p in points}
        # Quiet days zero-filled
        assert by_date[three_days_ago_khi.isoformat()]["calls"] == 0
        assert by_date[three_days_ago_khi.isoformat()]["chats"] == 0
        assert by_date[two_days_ago_khi.isoformat()]["chats"] == 0
        # Yesterday came from snapshot
        yest_pt = by_date[yesterday_khi.isoformat()]
        assert yest_pt == {
            "date": yesterday_khi.isoformat(),
            "calls": 1,
            "chats": 1,
            "leads": 1,
            "bookings": 1,
            "is_snapshot": True,
        }
        # Today reflects live post-snapshot conversation
        today_pt = by_date[today_khi.isoformat()]
        assert today_pt == {
            "date": today_khi.isoformat(),
            "calls": 0,
            "chats": 1,
            "leads": 0,
            "bookings": 0,
            "is_snapshot": False,
        }

        # 3. Top Intents (1 lead yesterday snapshot + 1 faq yesterday snapshot + 1 appointment today live)
        res_int = await async_client.get(
            f"/api/v1/analytics/intents?{q}&limit=10",
            headers={"Authorization": f"Bearer {tok_a}"},
        )
        assert res_int.status_code == 200, res_int.text
        int_data = res_int.json()
        assert int_data["total_classified_turns"] == 3
        counts_by_intent = {item["intent"]: item["count"] for item in int_data["items"]}
        assert counts_by_intent == {"appointment": 1, "faq": 1, "lead": 1}
        assert secret_user_text not in res_int.text

        # Tenant B isolated check
        res_b = await async_client.get(
            f"/api/v1/analytics/summary?{q}",
            headers={"Authorization": f"Bearer {tok_b}"},
        )
        assert res_b.status_code == 200
        assert res_b.json()["totals"] == {
            "calls": 1,
            "chats": 0,
            "total_conversations": 1,
            "leads": 0,
            "bookings": 0,
        }
    finally:
        await _cleanup([biz_a, biz_b], [owner_a, owner_b])


@pytest.mark.asyncio
async def test_analytics_empty_business_and_service_validation(async_client: AsyncClient):
    """Verify zeroed defaults on empty business and AnalyticsValidationError on invalid service args."""
    owner_uid, token, biz_id = await _create_owner_business(
        async_client, owner_name="Empty Owner", business_name="Empty Studio"
    )
    try:
        res_sum = await async_client.get(
            "/api/v1/analytics/summary",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert res_sum.status_code == 200
        assert res_sum.json()["totals"] == {
            "calls": 0,
            "chats": 0,
            "total_conversations": 0,
            "leads": 0,
            "bookings": 0,
        }

        res_ts = await async_client.get(
            "/api/v1/analytics/timeseries",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert res_ts.status_code == 200
        assert len(res_ts.json()["points"]) == 30
        assert all(p["calls"] == 0 and p["chats"] == 0 for p in res_ts.json()["points"])

        res_int = await async_client.get(
            "/api/v1/analytics/intents",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert res_int.status_code == 200
        assert res_int.json()["total_classified_turns"] == 0
        assert res_int.json()["items"] == []

        async with async_session_factory() as db:
            with pytest.raises(AnalyticsValidationError):
                await analytics_service.get_summary(db, business=None)  # type: ignore[arg-type]
    finally:
        await _cleanup([biz_id], [owner_uid])


def test_analytics_snapshot_cron_schedule_is_daily():
    """Verify generate_daily_analytics_snapshots runs once daily at 00:05 UTC, not hourly."""
    matching = [
        job
        for job in WorkerSettings.cron_jobs
        if job.coroutine is generate_daily_analytics_snapshots
    ]
    assert len(matching) == 1
    cron_job = matching[0]
    assert cron_job.hour == 0
    assert cron_job.minute == 5
    assert cron_job.run_at_startup is False
    assert cron_job.unique is True

    start = datetime(2026, 12, 14, 0, 0, 0, tzinfo=timezone.utc)
    first_run = next_cron(
        start,
        month=cron_job.month,
        day=cron_job.day,
        weekday=cron_job.weekday,
        hour=cron_job.hour,
        minute=cron_job.minute,
        second=cron_job.second,
        microsecond=cron_job.microsecond,
    )
    second_run = next_cron(
        first_run,
        month=cron_job.month,
        day=cron_job.day,
        weekday=cron_job.weekday,
        hour=cron_job.hour,
        minute=cron_job.minute,
        second=cron_job.second,
        microsecond=cron_job.microsecond,
    )

    assert (first_run.hour, first_run.minute, first_run.second) == (0, 5, 0)
    assert (second_run.hour, second_run.minute, second_run.second) == (0, 5, 0)
    assert second_run - first_run == timedelta(days=1)
