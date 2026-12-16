"""Tests for AgentDesk Phase 8.4 Reliability Hardening.

Covers all 16 Section 6 verification requirements against isolated `agentdesk_test`:
1. Lead and outbox event are committed atomically in one transaction (and roll back together).
2. No extra outbox event for reused or updated leads.
3. Duplicate outbox event prevention via `uq_outbox_lead_event_type`.
4. Durable recovery via `recover_pending_lead_notifications` after Redis enqueue failure.
5. Bounded batch recovery processing for due pending events (deferring future retries).
6. Transient failure retry scheduling with `next_attempt_at` backoff (`notified_at` untouched).
7. Exponential backoff progression and bounded max retry limit -> `permanently_failed`.
8. Stale `processing` crash recovery (reclaimed when retries remain; failed when exhausted).
9. Concurrent worker protection (`FOR UPDATE SKIP LOCKED` prevents double delivery).
10. Successful delivery atomically completes outbox (`processed_at`) and sets `Lead.notified_at`.
11. Failed delivery leaves `Lead.notified_at` None.
12. Cross-tenant composite FK & tenant-scoped event isolation.
13. Missing owner email transitions outbox to `permanently_failed` cleanly.
14. Privacy: `ConsoleEmailProvider` logs zero customer PII or email bodies.
15. Production guard: `mock` and `console` providers rejected in `ENVIRONMENT=production`,
    and SMTP credentials never appear in exception messages.
16. Alembic migration `0013_lead_notification_outbox` upgrade/downgrade + ARQ cron registration.
"""

import asyncio
from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import uuid
from unittest.mock import AsyncMock, MagicMock

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest
from sqlalchemy import func, inspect, select, text
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings, get_settings
from app.core.database import (
    async_session_factory,
    enforce_test_database_isolation,
    engine,
)
from app.models.business import Business
from app.models.business_member import BusinessMember, MemberRole
from app.models.lead import Lead
from app.models.lead_notification_outbox import (
    LeadNotificationOutbox,
    OutboxEventType,
    OutboxStatus,
)
from app.models.user import User
from app.providers.email import (
    ConsoleEmailProvider,
    EmailConfigurationError,
    EmailMessage,
    MockEmailProvider,
    get_email_provider,
)
from app.repositories.conversation_repository import conversation_repository
from app.repositories.lead_outbox_repository import (
    LeadNotificationOutboxRepository,
    compute_outbox_backoff_seconds,
    lead_outbox_repository,
)
from app.services.lead_notification_service import (
    LeadNotificationService,
    LeadNotificationStatus,
)
from app.services.lead_scoring import LeadQualificationSignals
from app.services.lead_service import LeadService
from app.worker.settings import WorkerSettings
from app.worker.tasks import recover_pending_lead_notifications


async def _seed_tenant_with_owner(
    db,
    *,
    business_name: str = "Hardened Clinic",
    owner_email: str | None = None,
) -> tuple[Business, User | None]:
    biz = Business(
        name=business_name,
        slug=f"hardened-{uuid.uuid4().hex[:10]}",
        is_active=True,
    )
    db.add(biz)
    await db.flush()

    owner = None
    if owner_email is not None:
        owner = User(
            email=owner_email,
            full_name="Verified Owner",
            is_verified=True,
            is_active=True,
        )
        db.add(owner)
        await db.flush()
        db.add(
            BusinessMember(
                business_id=biz.id,
                user_id=owner.id,
                role=MemberRole.OWNER.value,
            )
        )

    await db.commit()
    await db.refresh(biz)
    return biz, owner


async def _cleanup(db, *, business_ids=(), user_ids=()) -> None:
    await db.rollback()
    for bid in business_ids:
        biz = await db.get(Business, bid)
        if biz is not None:
            await db.delete(biz)
    for uid in user_ids:
        usr = await db.get(User, uid)
        if usr is not None:
            await db.delete(usr)
    await db.commit()


# ---------------------------------------------------------------------------
# 1-3, 12. Atomic Transaction, Reuse Suppression, Duplicates & Cross-Tenant FK
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_atomic_lead_and_outbox_commit_and_rollback():
    """Lead + outbox event commit together atomically and roll back together on failure."""
    enforce_test_database_isolation(get_settings().async_database_url)

    async with async_session_factory() as db:
        owner_email = f"atomic-{uuid.uuid4().hex[:8]}@biz.example"
        biz, owner = await _seed_tenant_with_owner(db, owner_email=owner_email)
        biz_id = biz.id
        owner_id = owner.id
        try:
            conv1 = await conversation_repository.create_conversation(db=db, business_id=biz_id)
            conv1_id = conv1.id
            conv2 = await conversation_repository.create_conversation(db=db, business_id=biz_id)
            conv2_id = conv2.id
            await db.commit()

            # 1a. Simulated failure inside outbox_repo rolls back BOTH Lead and Outbox!
            failing_outbox_repo = MagicMock(spec=LeadNotificationOutboxRepository)
            failing_outbox_repo.create_event = AsyncMock(
                side_effect=RuntimeError("Simulated outbox write failure")
            )
            svc_failing = LeadService(outbox_repo=failing_outbox_repo)

            with pytest.raises(RuntimeError, match="Simulated outbox write failure"):
                await svc_failing.create_lead(
                    db=db,
                    business_id=biz_id,
                    conversation_id=conv1_id,
                    name="Rolled Back Customer",
                    contact="+923001234567",
                    need="Should roll back completely",
                    signals=LeadQualificationSignals(explicit_buy_intent=True),
                )

            assert (
                await db.scalar(select(func.count(Lead.id)).where(Lead.business_id == biz_id))
                == 0
            )
            assert (
                await db.scalar(
                    select(func.count(LeadNotificationOutbox.id)).where(
                        LeadNotificationOutbox.business_id == biz_id
                    )
                )
                == 0
            )

            # 1b. Normal LeadService commits Lead and pending Outbox atomically
            svc = LeadService()
            res = await svc.create_lead(
                db=db,
                business_id=biz_id,
                conversation_id=conv2_id,
                name="Atomic Customer",
                contact="+923001234567",
                need="CRM integration",
                signals=LeadQualificationSignals(explicit_buy_intent=True),
            )
            assert res.created is True
            assert res.outbox_event_id is not None
            lead_id = res.lead.id

            outbox = await lead_outbox_repository.get_by_lead_id(
                db, business_id=biz_id, lead_id=lead_id
            )
            assert outbox is not None
            assert outbox.id == res.outbox_event_id
            assert outbox.status == OutboxStatus.PENDING.value
            assert outbox.attempts == 0

            # 2. Reusing/updating existing lead must NOT create another outbox event
            reused = await svc.create_lead(
                db=db,
                business_id=biz_id,
                conversation_id=conv2_id,
                need="CRM integration + billing",
                signals=LeadQualificationSignals(urgency_or_timeline=True),
                reuse_existing=True,
            )
            assert reused.created is False
            assert reused.reused_existing is True
            await svc.update_lead(
                db=db,
                business_id=biz_id,
                lead_id=lead_id,
                name="Atomic Customer Updated",
            )
            outbox_count = await db.scalar(
                select(func.count(LeadNotificationOutbox.id)).where(
                    LeadNotificationOutbox.lead_id == lead_id
                )
            )
            assert outbox_count == 1

            # 3. Direct DB duplicate `(lead_id, event_type)` blocked by uq_outbox_lead_event_type
            dup = LeadNotificationOutbox(
                lead_id=lead_id,
                business_id=biz_id,
                event_type=OutboxEventType.LEAD_CREATED.value,
            )
            db.add(dup)
            with pytest.raises(IntegrityError):
                await db.commit()
            await db.rollback()
        finally:
            await _cleanup(db, business_ids=[biz_id], user_ids=[owner_id])


@pytest.mark.asyncio
async def test_outbox_cross_tenant_composite_fk_and_isolation():
    """Outbox composite FK blocks associating Tenant A lead with Tenant B business."""
    enforce_test_database_isolation(get_settings().async_database_url)

    async with async_session_factory() as db:
        biz_a, owner_a = await _seed_tenant_with_owner(
            db, business_name="Biz A", owner_email=f"a-{uuid.uuid4().hex[:8]}@a.example"
        )
        biz_a_id = biz_a.id
        owner_a_id = owner_a.id
        biz_b, owner_b = await _seed_tenant_with_owner(
            db, business_name="Biz B", owner_email=f"b-{uuid.uuid4().hex[:8]}@b.example"
        )
        biz_b_id = biz_b.id
        owner_b_id = owner_b.id
        try:
            lead_a = Lead(
                business_id=biz_a_id,
                name="Lead A",
                contact="+923001112233",
                need="Setup",
            )
            db.add(lead_a)
            await db.commit()
            lead_a_id = lead_a.id

            # Cross-tenant outbox insert violates fk_outbox_lead_business
            bad_outbox = LeadNotificationOutbox(
                lead_id=lead_a_id,
                business_id=biz_b_id,
                event_type=OutboxEventType.LEAD_CREATED.value,
            )
            db.add(bad_outbox)
            with pytest.raises(IntegrityError):
                await db.commit()
            await db.rollback()
        finally:
            await _cleanup(
                db,
                business_ids=[biz_a_id, biz_b_id],
                user_ids=[owner_a_id, owner_b_id],
            )


# ---------------------------------------------------------------------------
# 4-11, 13. Recovery After Redis Outage, Backoff, Stale Locks & Concurrency
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_outbox_recovers_after_redis_failure_and_completes_lead():
    """Lead created during Redis outage is durably recovered and delivered by scheduled sweep."""
    enforce_test_database_isolation(get_settings().async_database_url)

    owner_email = f"recover-{uuid.uuid4().hex[:8]}@clinic.example"
    async with async_session_factory() as db:
        biz, owner = await _seed_tenant_with_owner(db, owner_email=owner_email)
        biz_id = biz.id
        owner_id = owner.id
        try:
            failing_pool = MagicMock()
            failing_pool.enqueue_job = AsyncMock(side_effect=ConnectionError("Redis offline"))
            svc = LeadService(arq_pool=failing_pool)

            lead_res = await svc.create_lead(
                db=db,
                business_id=biz_id,
                name="Saad Ahmad",
                contact="+923001234567",
                need="Monthly support plan",
                signals=LeadQualificationSignals(explicit_buy_intent=True),
            )
            assert lead_res.created is True
            assert lead_res.notification_dispatched is False
            lead_id = lead_res.lead.id
            outbox_id = lead_res.outbox_event_id

            # Scheduled ARQ cron recovery executes with MockEmailProvider
            mock_email = MockEmailProvider()
            cron_out = await recover_pending_lead_notifications(
                {
                    "session_factory": async_session_factory,
                    "email_provider": mock_email,
                    "lock_factory": lambda _lid: None,
                }
            )
            assert cron_out["status"] == "completed"
            assert cron_out["claimed"] >= 1
            assert cron_out["sent"] >= 1
            assert len(mock_email.sent_messages) == 1
            assert mock_email.sent_messages[0].recipient == owner_email

            db.expire_all()
            refreshed_lead = await db.get(Lead, lead_id)
            refreshed_outbox = await db.get(LeadNotificationOutbox, outbox_id)
            assert refreshed_lead is not None and refreshed_lead.notified_at is not None
            assert refreshed_outbox is not None
            assert refreshed_outbox.status == OutboxStatus.COMPLETED.value
            assert refreshed_outbox.processed_at is not None
            assert refreshed_outbox.locked_at is None
        finally:
            await _cleanup(db, business_ids=[biz_id], user_ids=[owner_id])


@pytest.mark.asyncio
async def test_transient_failure_backoff_retry_limit_and_permanent_failure():
    """Verify bounded exponential backoff, untouched notified_at on failure, and retry cap."""
    enforce_test_database_isolation(get_settings().async_database_url)

    assert compute_outbox_backoff_seconds(1) == 30
    assert compute_outbox_backoff_seconds(2) == 60
    assert compute_outbox_backoff_seconds(3) == 120
    assert compute_outbox_backoff_seconds(4) == 240
    assert compute_outbox_backoff_seconds(10) == 900  # capped

    owner_email = f"retry-{uuid.uuid4().hex[:8]}@biz.example"
    async with async_session_factory() as db:
        biz, owner = await _seed_tenant_with_owner(db, owner_email=owner_email)
        biz_id = biz.id
        owner_id = owner.id
        try:
            svc = LeadService()
            lead_res = await svc.create_lead(
                db=db,
                business_id=biz_id,
                contact="client@example.com",
                need="Retry workflow verification",
                signals=LeadQualificationSignals(explicit_buy_intent=True),
            )
            lead_id = lead_res.lead.id
            outbox_id = lead_res.outbox_event_id

            failing_provider = MockEmailProvider(should_fail=True)
            notif_svc = LeadNotificationService(
                session_factory=async_session_factory,
                email_provider=failing_provider,
                max_attempts=2,
                base_backoff_seconds=60,
                lock_factory=lambda _lid: None,
            )

            # Attempt 1 fails transiently -> status returns to pending with future next_attempt_at
            summary1 = await notif_svc.recover_pending_notifications(batch_size=10)
            assert summary1.claimed >= 1
            assert summary1.retried >= 1

            db.expire_all()
            row_after_1 = await db.get(LeadNotificationOutbox, outbox_id)
            lead_after_1 = await db.get(Lead, lead_id)
            assert row_after_1 is not None
            assert row_after_1.status == OutboxStatus.PENDING.value
            assert row_after_1.attempts == 1
            assert row_after_1.next_attempt_at > datetime.now(timezone.utc)
            assert lead_after_1 is not None and lead_after_1.notified_at is None

            # Before next_attempt_at arrives, recovery sweep must NOT re-attempt yet
            summary_early = await notif_svc.recover_pending_notifications(batch_size=10)
            assert summary_early.claimed == 0

            # Fast-forward next_attempt_at to due and exhaust max_attempts=2
            row_after_1.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=5)
            await db.commit()

            summary2 = await notif_svc.recover_pending_notifications(batch_size=10)
            assert summary2.permanently_failed >= 1

            db.expire_all()
            row_after_2 = await db.get(LeadNotificationOutbox, outbox_id)
            lead_after_2 = await db.get(Lead, lead_id)
            assert row_after_2 is not None
            assert row_after_2.status == OutboxStatus.PERMANENTLY_FAILED.value
            assert row_after_2.attempts == 2
            assert row_after_2.processed_at is not None
            assert lead_after_2 is not None and lead_after_2.notified_at is None
        finally:
            await _cleanup(db, business_ids=[biz_id], user_ids=[owner_id])


@pytest.mark.asyncio
async def test_stale_processing_recovery_and_stale_exhausted_failure():
    """Verify crashed worker stale `processing` events are reclaimed or permanently failed."""
    enforce_test_database_isolation(get_settings().async_database_url)

    owner_email = f"stale-{uuid.uuid4().hex[:8]}@biz.example"
    async with async_session_factory() as db:
        biz, owner = await _seed_tenant_with_owner(db, owner_email=owner_email)
        biz_id = biz.id
        owner_id = owner.id
        try:
            svc = LeadService()
            res_recoverable = await svc.create_lead(
                db=db,
                business_id=biz_id,
                contact="+923001112233",
                need="Stale lock recoverable",
                signals=LeadQualificationSignals(explicit_buy_intent=True),
            )
            res_exhausted = await svc.create_lead(
                db=db,
                business_id=biz_id,
                contact="+923004445566",
                need="Stale lock exhausted",
                signals=LeadQualificationSignals(explicit_buy_intent=True),
            )

            stale_time = datetime.now(timezone.utc) - timedelta(minutes=10)
            row1 = await db.get(LeadNotificationOutbox, res_recoverable.outbox_event_id)
            row1.status = OutboxStatus.PROCESSING.value
            row1.attempts = 1
            row1.locked_at = stale_time

            row2 = await db.get(LeadNotificationOutbox, res_exhausted.outbox_event_id)
            row2.status = OutboxStatus.PROCESSING.value
            row2.attempts = 5
            row2.locked_at = stale_time
            await db.commit()

            mock_email = MockEmailProvider()
            notif_svc = LeadNotificationService(
                session_factory=async_session_factory,
                email_provider=mock_email,
                max_attempts=5,
                stale_lock_seconds=60,
                lock_factory=lambda _lid: None,
            )
            summary = await notif_svc.recover_pending_notifications(batch_size=10)
            assert summary.claimed == 1
            assert summary.sent == 1
            assert len(mock_email.sent_messages) == 1

            db.expire_all()
            refreshed_1 = await db.get(LeadNotificationOutbox, res_recoverable.outbox_event_id)
            refreshed_2 = await db.get(LeadNotificationOutbox, res_exhausted.outbox_event_id)
            assert refreshed_1.status == OutboxStatus.COMPLETED.value
            assert refreshed_2.status == OutboxStatus.PERMANENTLY_FAILED.value
        finally:
            await _cleanup(db, business_ids=[biz_id], user_ids=[owner_id])


@pytest.mark.asyncio
async def test_concurrent_workers_deliver_at_most_once_via_skip_locked():
    """Two concurrent recovery/fast-path workers cannot double-deliver the same outbox event."""
    enforce_test_database_isolation(get_settings().async_database_url)

    owner_email = f"concurrent-{uuid.uuid4().hex[:8]}@biz.example"
    async with async_session_factory() as db:
        biz, owner = await _seed_tenant_with_owner(db, owner_email=owner_email)
        biz_id = biz.id
        owner_id = owner.id
        try:
            svc = LeadService()
            res = await svc.create_lead(
                db=db,
                business_id=biz_id,
                contact="+923211112233",
                need="Concurrency check",
                signals=LeadQualificationSignals(explicit_buy_intent=True),
            )

            mock_email = MockEmailProvider()
            worker_1 = LeadNotificationService(
                session_factory=async_session_factory,
                email_provider=mock_email,
                lock_factory=lambda _lid: None,
            )
            worker_2 = LeadNotificationService(
                session_factory=async_session_factory,
                email_provider=mock_email,
                lock_factory=lambda _lid: None,
            )

            out_1, out_2 = await asyncio.gather(
                worker_1.notify_lead(res.lead.id),
                worker_2.notify_lead(res.lead.id),
            )
            statuses = {out_1.status, out_2.status}
            assert LeadNotificationStatus.SENT in statuses
            assert len(mock_email.sent_messages) == 1
        finally:
            await _cleanup(db, business_ids=[biz_id], user_ids=[owner_id])


@pytest.mark.asyncio
async def test_missing_owner_email_marks_outbox_permanently_failed():
    """Missing owner email moves outbox event cleanly to permanently_failed with zero retries."""
    enforce_test_database_isolation(get_settings().async_database_url)

    async with async_session_factory() as db:
        biz, _ = await _seed_tenant_with_owner(db, owner_email=None)
        biz_id = biz.id
        try:
            svc = LeadService()
            res = await svc.create_lead(
                db=db,
                business_id=biz_id,
                contact="+923001234567",
                need="No owner configured",
                signals=LeadQualificationSignals(explicit_buy_intent=True),
            )
            mock_email = MockEmailProvider()
            notif_svc = LeadNotificationService(
                session_factory=async_session_factory,
                email_provider=mock_email,
                lock_factory=lambda _lid: None,
            )
            summary = await notif_svc.recover_pending_notifications(batch_size=10)
            assert summary.permanently_failed >= 1
            assert len(mock_email.sent_messages) == 0

            db.expire_all()
            row = await db.get(LeadNotificationOutbox, res.outbox_event_id)
            assert row is not None
            assert row.status == OutboxStatus.PERMANENTLY_FAILED.value
        finally:
            await _cleanup(db, business_ids=[biz_id])


# ---------------------------------------------------------------------------
# 14-15. Console Privacy & Production Email Provider Enforcement
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_console_email_provider_emits_no_customer_pii():
    """ConsoleEmailProvider logs only masked recipient & metadata, never PII or body text."""
    provider = ConsoleEmailProvider()
    secret_name = "SecretCustomer Name"
    secret_phone = "+923339998877"
    secret_need = "Confidential dental implant pricing request"
    owner_email = "private.owner@dentalclinic.pk"

    msg = EmailMessage(
        recipient=owner_email,
        subject="New Lead Alert for SecretCustomer",
        html_body=f"<p>{secret_name} - {secret_phone} - {secret_need}</p>",
        text_body=f"Name: {secret_name}\nContact: {secret_phone}\nNeed: {secret_need}",
        metadata={"lead_id": str(uuid.uuid4())},
    )

    captured_messages: list[str] = []

    class _MemoryHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured_messages.append(record.getMessage())

    app_logger = logging.getLogger("agentdesk")
    prev_level = app_logger.level
    handler = _MemoryHandler(level=logging.INFO)
    app_logger.setLevel(logging.INFO)
    app_logger.addHandler(handler)
    try:
        result = await provider.send(msg)
    finally:
        app_logger.removeHandler(handler)
        app_logger.setLevel(prev_level)

    assert result.success is True
    combined_logs = "\n".join(captured_messages)
    assert "delivery_result=success" in combined_logs
    assert "p***@dentalclinic.pk" in combined_logs
    assert owner_email not in combined_logs
    assert secret_name not in combined_logs
    assert secret_phone not in combined_logs
    assert secret_need not in combined_logs


def _valid_prod_settings(**overrides) -> Settings:
    import base64
    import os

    base = {
        "_env_file": None,
        "ENVIRONMENT": "production",
        "DEBUG": False,
        "SESSION_COOKIE_SECURE": True,
        "POSTGRES_PASSWORD": "StrongDbPassword!987654",
        "FRONTEND_URL": "https://app.agentdesk.example",
        "CORS_ORIGINS": ["https://app.agentdesk.example"],
        "GOOGLE_REDIRECT_URI": "https://api.agentdesk.example/api/v1/auth/google/callback",
        "GOOGLE_CALENDAR_REDIRECT_URI": "https://api.agentdesk.example/api/v1/integrations/google-calendar/callback",
        "WIDGET_TOKEN_SECRET": "prod-widget-secret-0123456789abcdef-long",
        "INTERNAL_WIDGET_CONFIG_SECRET": "prod-internal-secret-0123456789abcdef-long",
        "BOOKING_CONFIRMATION_HMAC_SECRET": "prod-booking-secret-0123456789abcdef-long",
        "VOICE_WS_TOKEN_SECRET": "prod-voice-ws-secret-0123456789abcdef-long",
        "ENCRYPTION_KEY": base64.urlsafe_b64encode(os.urandom(32)).decode("ascii"),
    }
    base.update(overrides)
    return Settings(**base)


def test_production_rejects_mock_and_console_providers_and_hides_secrets():
    """Production must require real SMTP config and reject mock/console without leaking passwords."""
    for dev_provider in ("mock", "console", "", "unknown"):
        prod_settings = _valid_prod_settings(
            EMAIL_PROVIDER=dev_provider,
            EMAIL_FROM="alerts@agentdesk.example",
            EMAIL_SMTP_HOST="smtp.agentdesk.example",
        )
        with pytest.raises(EmailConfigurationError):
            get_email_provider(settings=prod_settings, force_reload=True)

        with pytest.raises(EmailConfigurationError):
            get_email_provider(
                provider_type=dev_provider or None,
                settings=_valid_prod_settings(EMAIL_PROVIDER="smtp"),
                force_reload=True,
            )

    secret_pw = "super_secret_smtp_password_12345"
    bad_prod = _valid_prod_settings(
        EMAIL_PROVIDER="smtp",
        EMAIL_FROM="invalid-sender",
        EMAIL_SMTP_HOST="smtp.agentdesk.example",
        EMAIL_SMTP_USERNAME="apikey",
        EMAIL_SMTP_PASSWORD=secret_pw,
    )
    with pytest.raises(EmailConfigurationError) as exc_info:
        get_email_provider(settings=bad_prod, force_reload=True)
    assert secret_pw not in str(exc_info.value)


# ---------------------------------------------------------------------------
# 16. Migration 0013 Upgrade/Downgrade & Worker Cron Registration
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_alembic_0013_outbox_migration_upgrade_and_downgrade_on_test_db():
    """Verify migration 0013 cleanly downgrades to 0012 and upgrades back to head."""
    enforce_test_database_isolation(get_settings().async_database_url)

    backend_dir = Path(__file__).resolve().parents[1]
    alembic_cfg = Config(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))

    script = ScriptDirectory.from_config(alembic_cfg)
    assert script.get_current_head() in (
        "0013_lead_notification_outbox",
        "0014_appointments_table",
        "0015_google_calendar_fields",
        "0016_whatsapp_foundation",
        "0017_whatsapp_delivery_states",
        "0018_analytics_snapshots",
        "0019_notification_email",
        "0020_notifications_system",
        "0021_auth_verify_and_reset",
    )
    assert any(
        job.coroutine == recover_pending_lead_notifications
        for job in WorkerSettings.cron_jobs
    )

    def _inspect_schema(sync_conn):
        inspector = inspect(sync_conn)
        tables = set(inspector.get_table_names())
        indexes = (
            {idx["name"] for idx in inspector.get_indexes("lead_notification_outbox")}
            if "lead_notification_outbox" in tables
            else set()
        )
        return tables, indexes

    await engine.dispose()
    try:
        await asyncio.to_thread(command.downgrade, alembic_cfg, "0012_leads_table")
        async with engine.connect() as conn:
            tables_down, _ = await conn.run_sync(_inspect_schema)
            rev_row = await conn.execute(
                text("SELECT version_num FROM alembic_version LIMIT 1")
            )
            assert rev_row.scalar_one() == "0012_leads_table"
        assert "lead_notification_outbox" not in tables_down

        await asyncio.to_thread(command.upgrade, alembic_cfg, "0013_lead_notification_outbox")
        async with engine.connect() as conn:
            tables_up, indexes_up = await conn.run_sync(_inspect_schema)
            rev_row = await conn.execute(
                text("SELECT version_num FROM alembic_version LIMIT 1")
            )
            assert rev_row.scalar_one() == "0013_lead_notification_outbox"

        assert "lead_notification_outbox" in tables_up
        assert {
            "ix_lead_notification_outbox_lead_id",
            "ix_lead_notification_outbox_business_id",
            "ix_outbox_status_next_attempt",
            "ix_outbox_status_locked_at",
        }.issubset(indexes_up)
    finally:
        await asyncio.to_thread(command.upgrade, alembic_cfg, "head")
        await engine.dispose()
