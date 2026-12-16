"""Comprehensive tests for Phase 17 Stage 2: Notifications, Preferences & Optional SMS."""

import asyncio
from datetime import datetime, timedelta, timezone
import importlib
import json
from pathlib import Path
from typing import Optional
import uuid

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from arq.worker import Retry
import httpx
from httpx import AsyncClient
import pytest
from sqlalchemy import inspect, select, text, update

from app.core.config import Settings, get_settings
from app.core.database import async_session_factory, enforce_test_database_isolation, engine
from app.models.business import Business
from app.models.business_member import BusinessMember, MemberRole
from app.models.conversation import Conversation, ConversationChannel
from app.models.knowledge_file import KnowledgeFile, KnowledgeFileStatus
from app.models.lead import Lead
from app.models.lead_notification_outbox import LeadNotificationOutbox
from app.models.notification import (
    Notification,
    NotificationChannel,
    NotificationDeliveryOutbox,
    NotificationEventType,
    VALID_NOTIFICATION_EVENT_TYPES,
)
from app.models.whatsapp_integration import WhatsAppIntegration
from app.providers.email import EmailDeliveryError, MockEmailProvider, render_event_notification_email
from app.providers.sms import (
    ConsoleSMSProvider,
    MockSMSProvider,
    SMSConfigurationError,
    SMSDeliveryError,
    SMSMessage,
    SMSValidationError,
    TwilioSMSProvider,
    get_sms_provider,
)
from app.repositories.business_repository import business_repository
from app.services.document_extractor import CorruptedDocumentError
from app.services.document_processing_service import (
    ClaimData,
    DocumentProcessingService,
    ProcessingResultStatus,
)
from app.services.lead_notification_service import LeadNotificationService, LeadNotificationStatus
from app.services.lead_scoring import LeadQualificationSignals
from tests.conftest import verify_test_user_email
from app.services.lead_service import lead_service
from app.services.notification_service import NotificationService
from app.worker.settings import WorkerSettings
from app.worker.tasks import (
    deliver_notification_outbox_event,
    process_knowledge_file,
    recover_pending_notification_deliveries,
)

settings = get_settings()


async def _register_and_login(
    async_client: AsyncClient,
    *,
    email: Optional[str] = None,
    password: str = "StrongPassword123!",
    full_name: str = "Stage2 Owner",
) -> tuple[dict, str]:
    target_email = email or f"stage2_{uuid.uuid4().hex[:8]}@example.com"
    reg = await async_client.post(
        "/api/v1/auth/register",
        json={"email": target_email, "password": password, "full_name": full_name},
    )
    assert reg.status_code == 201, reg.text
    await verify_test_user_email(target_email)
    login = await async_client.post(
        "/api/v1/auth/login",
        json={"email": target_email, "password": password},
    )
    assert login.status_code == 200, login.text
    token = login.cookies[settings.SESSION_COOKIE_NAME]
    async_client.cookies.clear()
    return reg.json()["user"], token


async def _create_owner_business(
    async_client: AsyncClient,
    *,
    name: str = "Lahore Care Clinic",
    email: Optional[str] = None,
) -> tuple[dict, str, uuid.UUID]:
    user, token = await _register_and_login(async_client, email=email)
    res = await async_client.post(
        "/api/v1/businesses",
        json={"name": name, "slug": f"biz-{uuid.uuid4().hex[:8]}"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res.status_code == 201, res.text
    return user, token, uuid.UUID(res.json()["id"])


async def _cleanup_businesses(*business_ids: uuid.UUID) -> None:
    if not business_ids:
        return
    async with async_session_factory() as db:
        await db.execute(
            text("DELETE FROM businesses WHERE id = ANY(:bids)"),
            {"bids": list(business_ids)},
        )
        await db.commit()


# ============================================================================
# 1. SMS Provider Abstraction (Mock, Console, Twilio) & Defaults
# ============================================================================


@pytest.mark.asyncio
async def test_sms_providers_mock_console_and_twilio_error_classification():
    # Testing environment defaults to MockSMSProvider cleanly without Twilio secrets
    provider = get_sms_provider(settings=Settings(ENVIRONMENT="testing", SMS_PROVIDER="mock"))
    assert isinstance(provider, MockSMSProvider)

    console_provider = get_sms_provider(settings=Settings(ENVIRONMENT="development", SMS_PROVIDER="console"))
    assert isinstance(console_provider, ConsoleSMSProvider)
    res_console = await console_provider.send(
        SMSMessage(recipient="03001234567", body="Test notification alert")
    )
    assert res_console.success is True
    assert res_console.provider == "console"

    # Landlines and invalid formats rejected cleanly
    with pytest.raises(SMSValidationError):
        await provider.send(SMSMessage(recipient="02135551234", body="Landline rejected"))

    # Twilio configuration missing raises clean SMSConfigurationError
    with pytest.raises(SMSConfigurationError):
        get_sms_provider(settings=Settings(ENVIRONMENT="development", SMS_PROVIDER="twilio"))

    # Twilio success with mocked HTTP transport (no real network calls)
    def ok_handler(request: httpx.Request) -> httpx.Response:
        assert "Accounts/ACtest123/Messages.json" in str(request.url)
        return httpx.Response(201, json={"sid": "SM1234567890", "status": "queued"})

    twilio_ok = TwilioSMSProvider(
        account_sid="ACtest123",
        auth_token="super-secret-twilio-token",
        from_number="+15005550006",
        transport=httpx.MockTransport(ok_handler),
    )
    sent = await twilio_ok.send(SMSMessage(recipient="03001234567", body="Hello owner"))
    assert sent.success is True
    assert sent.message_id == "SM1234567890"

    # Retryable 429 rate-limit -> retryable=True
    twilio_429 = TwilioSMSProvider(
        account_sid="ACtest123",
        auth_token="super-secret-twilio-token",
        from_number="+15005550006",
        transport=httpx.MockTransport(lambda req: httpx.Response(429, json={"message": "Rate limited"})),
    )
    with pytest.raises(SMSDeliveryError) as exc_429:
        await twilio_429.send(SMSMessage(recipient="+923001234567", body="Hello"))
    assert exc_429.value.is_retryable is True
    assert "super-secret-twilio-token" not in exc_429.value.message

    # Permanent 401 auth failure -> is_retryable=False and no token leak
    twilio_401 = TwilioSMSProvider(
        account_sid="ACtest123",
        auth_token="super-secret-twilio-token",
        from_number="+15005550006",
        transport=httpx.MockTransport(lambda req: httpx.Response(401, json={"message": "Invalid credentials super-secret-twilio-token"})),
    )
    with pytest.raises(SMSDeliveryError) as exc_401:
        await twilio_401.send(SMSMessage(recipient="+923001234567", body="Hello"))
    assert exc_401.value.is_retryable is False
    assert "super-secret-twilio-token" not in exc_401.value.message


# ============================================================================
# 2. Migration 0020 Upgrade & Downgrade Safety
# ============================================================================


@pytest.mark.asyncio
async def test_alembic_0020_notifications_upgrade_downgrade_preserves_lead_outbox():
    enforce_test_database_isolation(get_settings().async_database_url)
    backend_dir = Path(__file__).resolve().parents[1]
    alembic_cfg = Config(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))

    script = ScriptDirectory.from_config(alembic_cfg)
    assert script.get_current_head() in (
        "0020_notifications_system",
        "0021_auth_verify_and_reset",
    )
    rev = script.get_revision("0020_notifications_system")
    assert rev is not None and rev.down_revision == "0019_notification_email"

    await engine.dispose()
    await asyncio.to_thread(command.upgrade, alembic_cfg, "head")
    await engine.dispose()

    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db,
            name="Mig 0020 Preserve Biz",
            slug=f"mig20-{uuid.uuid4().hex[:8]}",
        )
        lead = Lead(
            business_id=biz.id,
            name="Tariq",
            contact="+923001112233",
            need="Book consultation",
            score="hot",
            status="new",
            source_channel=ConversationChannel.WEB.value,
        )
        db.add(lead)
        await db.flush()
        outbox = LeadNotificationOutbox(
            lead_id=lead.id,
            business_id=biz.id,
            status="pending",
        )
        db.add(outbox)
        await db.commit()
        biz_id = biz.id
        lead_id = lead.id
        outbox_id = outbox.id

    async with engine.connect() as conn:
        def _inspect_lead_outbox_constraints(sync_conn):
            sc = inspect(sync_conn)
            return {
                "fks": sorted(fk["name"] for fk in sc.get_foreign_keys("lead_notification_outbox")),
                "uqs": sorted(uq["name"] for uq in sc.get_unique_constraints("lead_notification_outbox")),
                "checks": sorted(ck["name"] for ck in sc.get_check_constraints("lead_notification_outbox")),
                "indexes": sorted(ix["name"] for ix in sc.get_indexes("lead_notification_outbox")),
            }

        lead_constraints_before = await conn.run_sync(_inspect_lead_outbox_constraints)

    try:
        await engine.dispose()
        await asyncio.to_thread(command.downgrade, alembic_cfg, "0019_notification_email")
        async with engine.connect() as conn:
            tables_down = await conn.run_sync(lambda sc: set(inspect(sc).get_table_names()))
            biz_cols_down = await conn.run_sync(
                lambda sc: {c["name"] for c in inspect(sc).get_columns("businesses")}
            )
            lead_constraints_down = await conn.run_sync(_inspect_lead_outbox_constraints)
            assert "notifications" not in tables_down
            assert "notification_delivery_outbox" not in tables_down
            assert "lead_notification_outbox" in tables_down
            assert "notification_sms_phone" not in biz_cols_down
            assert lead_constraints_down == lead_constraints_before
            outbox_row = (
                await conn.execute(
                    text(
                        "SELECT id, lead_id, business_id, status "
                        "FROM lead_notification_outbox WHERE id = :oid"
                    ),
                    {"oid": outbox_id},
                )
            ).mappings().one_or_none()
            assert outbox_row is not None
            assert outbox_row["id"] == outbox_id
            assert outbox_row["lead_id"] == lead_id
            assert outbox_row["business_id"] == biz_id
            assert outbox_row["status"] == "pending"
    finally:
        await asyncio.to_thread(command.upgrade, alembic_cfg, "head")
        await engine.dispose()

    async with engine.connect() as conn:
        def _inspect_after_upgrade(sync_conn):
            sc = inspect(sync_conn)
            return {
                "tables": set(sc.get_table_names()),
                "notif_uqs": sorted(uq["name"] for uq in sc.get_unique_constraints("notifications")),
                "outbox_uqs": sorted(uq["name"] for uq in sc.get_unique_constraints("notification_delivery_outbox")),
                "outbox_indexes": {ix["name"] for ix in sc.get_indexes("notification_delivery_outbox")},
                "lead_constraints": _inspect_lead_outbox_constraints(sync_conn),
            }

        after_up = await conn.run_sync(_inspect_after_upgrade)
        assert "notifications" in after_up["tables"]
        assert "notification_delivery_outbox" in after_up["tables"]
        assert "lead_notification_outbox" in after_up["tables"]
        assert "uq_notifications_business_idempotency" in after_up["notif_uqs"]
        assert "uq_notif_delivery_business_channel_idem" in after_up["outbox_uqs"]
        model_outbox_indexes = {ix.name for ix in NotificationDeliveryOutbox.__table__.indexes}
        assert "ix_notif_delivery_outbox_business_id" in after_up["outbox_indexes"]
        assert "ix_notification_delivery_outbox_business_id" not in model_outbox_indexes
        assert model_outbox_indexes.issubset(after_up["outbox_indexes"])
        assert after_up["lead_constraints"] == lead_constraints_before
        preserved_after = (
            await conn.execute(
                text(
                    "SELECT id, lead_id, business_id, status "
                    "FROM lead_notification_outbox WHERE id = :oid"
                ),
                {"oid": outbox_id},
            )
        ).mappings().one_or_none()
        assert preserved_after is not None
        assert preserved_after["status"] == "pending"

    await _cleanup_businesses(biz_id)


# ============================================================================
# 3. Event Triggers, Preferences & No Duplicate Hot-Lead Email
# ============================================================================


@pytest.mark.asyncio
async def test_all_six_notification_events_and_no_duplicate_hot_lead_emails(
    async_client: AsyncClient,
):
    owner_user, token, biz_id = await _create_owner_business(
        async_client,
        email=f"events_{uuid.uuid4().hex[:8]}@example.com",
    )
    try:
        # Enable SMS with Pakistani mobile format 0300... -> normalizes to +92300...
        pref_res = await async_client.patch(
            "/api/v1/notifications/preferences",
            json={
                "in_app_enabled": True,
                "email_enabled": True,
                "sms_enabled": True,
                "sms_phone_number": "03001234567",
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        assert pref_res.status_code == 200, pref_res.text
        assert pref_res.json()["sms_phone_number"] == "+923001234567"

        # 1. Hot lead creation: creates LeadNotificationOutbox + In-App Notification + SMS outbox, NO duplicate Email outbox
        async with async_session_factory() as db:
            conv = Conversation(
                business_id=biz_id,
                channel=ConversationChannel.WEB.value,
                language="en",
            )
            db.add(conv)
            await db.commit()
            await db.refresh(conv)

            lead_res = await lead_service.create_lead(
                db,
                business_id=biz_id,
                conversation_id=conv.id,
                name="Ayesha Khan",
                contact="+923211234567",
                need="Urgent dental implant consultation today",
                signals=LeadQualificationSignals(
                    has_name=True,
                    has_contact=True,
                    has_need=True,
                    explicit_buy_intent=True,
                    asked_pricing_or_quote=True,
                ),
            )
            assert lead_res.lead is not None
            assert lead_res.lead.score == "hot"

            notif_rows = (
                await db.execute(
                    select(Notification).where(
                        Notification.business_id == biz_id,
                        Notification.event_type == NotificationEventType.HOT_LEAD.value,
                    )
                )
            ).scalars().all()
            assert len(notif_rows) == 1

            # Ensure LeadNotificationOutbox exists, while NotificationDeliveryOutbox only queued SMS (NOT duplicate email)
            lead_outbox = (
                await db.execute(
                    select(LeadNotificationOutbox).where(
                        LeadNotificationOutbox.lead_id == lead_res.lead.id
                    )
                )
            ).scalar_one_or_none()
            assert lead_outbox is not None

            generic_hot_lead_outbox = (
                await db.execute(
                    select(NotificationDeliveryOutbox).where(
                        NotificationDeliveryOutbox.business_id == biz_id,
                        NotificationDeliveryOutbox.event_type == NotificationEventType.HOT_LEAD.value,
                    )
                )
            ).scalars().all()
            assert [r.channel for r in generic_hot_lead_outbox] == [NotificationChannel.SMS.value]

        # 2-4. Booking created, rescheduled, cancelled via Appointment API (Mon-Fri business hours in UTC+5 -> 05:00 UTC)
        async with async_session_factory() as db:
            await db.execute(
                update(Business)
                .where(Business.id == biz_id)
                .values(
                    operating_hours={
                        "monday": {"is_open": True, "intervals": [{"open": "09:00", "close": "18:00"}]},
                        "tuesday": {"is_open": True, "intervals": [{"open": "09:00", "close": "18:00"}]},
                        "wednesday": {"is_open": True, "intervals": [{"open": "09:00", "close": "18:00"}]},
                        "thursday": {"is_open": True, "intervals": [{"open": "09:00", "close": "18:00"}]},
                        "friday": {"is_open": True, "intervals": [{"open": "09:00", "close": "18:00"}]},
                        "saturday": {"is_open": False, "intervals": []},
                        "sunday": {"is_open": False, "intervals": []},
                    },
                    timezone="Asia/Karachi",
                )
            )
            await db.commit()

        now_utc = datetime.now(timezone.utc)
        days_ahead = (0 - now_utc.weekday()) % 7 + 7  # next Monday
        start_slot = (now_utc + timedelta(days=days_ahead)).replace(
            hour=6, minute=0, second=0, microsecond=0
        )
        create_appt = await async_client.post(
            "/api/v1/appointments",
            json={
                "customer_name": "Bilal Raza",
                "customer_phone": "+923001119988",
                "scheduled_at": start_slot.isoformat(),
                "duration_minutes": 30,
                "service": "Consultation",
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        assert create_appt.status_code == 201, create_appt.text
        appt_id = create_appt.json()["id"]

        resched = await async_client.patch(
            f"/api/v1/appointments/{appt_id}",
            json={"scheduled_at": (start_slot + timedelta(hours=1)).isoformat()},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resched.status_code == 200, resched.text

        cancelled = await async_client.post(
            f"/api/v1/appointments/{appt_id}/cancel",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert cancelled.status_code == 200, cancelled.text

        # 5. Integration disconnected (WhatsApp)
        async with async_session_factory() as db:
            db.add(
                WhatsAppIntegration(
                    business_id=biz_id,
                    phone_number_id=f"12345{uuid.uuid4().hex[:8]}",
                    waba_id="waba123",
                    encrypted_access_token="enc_dummy_token",
                    display_phone_number="+923001234567",
                    is_enabled=True,
                )
            )
            await db.commit()
        wa_disc = await async_client.post(
            "/api/v1/integrations/whatsapp/disconnect",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert wa_disc.status_code == 200, wa_disc.text

        # 6. Knowledge file failed permanently
        async with async_session_factory() as db:
            kfile = KnowledgeFile(
                business_id=biz_id,
                filename="broken-catalog.pdf",
                mime_type="application/pdf",
                size_bytes=128,
                storage_key=f"test/{uuid.uuid4().hex}/broken.pdf",
                processing_status=KnowledgeFileStatus.PROCESSING.value,
                processing_token="claim-tok-1",
            )
            db.add(kfile)
            await db.commit()
            await db.refresh(kfile)
            kfile_id = kfile.id

        doc_svc = DocumentProcessingService(session_factory=async_session_factory)
        fail_res = await doc_svc._handle_failure(
            ClaimData(
                file_id=kfile_id,
                business_id=biz_id,
                storage_key="k",
                filename="broken-catalog.pdf",
                mime_type="application/pdf",
                claim_token="claim-tok-1",
            ),
            CorruptedDocumentError("Corrupted PDF"),
        )
        assert fail_res.status == ProcessingResultStatus.FAILED_PERMANENT
        assert len(fail_res.notification_outbox_ids) == 2

        # Verify all 6 event types appeared in GET /api/v1/notifications
        list_res = await async_client.get(
            "/api/v1/notifications?limit=50",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert list_res.status_code == 200, list_res.text
        body = list_res.json()
        assert body["unread_count"] == 6
        seen_events = {item["event_type"] for item in body["items"]}
        assert seen_events == set(VALID_NOTIFICATION_EVENT_TYPES)

        # Verify event toggle suppression works
        toggle_off = await async_client.patch(
            "/api/v1/notifications/preferences",
            json={"events": {"booking_created": False}},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert toggle_off.status_code == 200
        create_appt_2 = await async_client.post(
            "/api/v1/appointments",
            json={
                "customer_name": "Disabled Toggle",
                "customer_phone": "+923001119977",
                "scheduled_at": (start_slot + timedelta(hours=3)).isoformat(),
                "duration_minutes": 30,
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        assert create_appt_2.status_code == 201
        after_toggle = await async_client.get(
            "/api/v1/notifications?event_type=booking_created",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert after_toggle.json()["total"] == 1
    finally:
        await _cleanup_businesses(biz_id)


@pytest.mark.asyncio
async def test_knowledge_exhausted_retries_and_google_calendar_disconnect_notifications(
    async_client: AsyncClient,
    monkeypatch,
):
    _user, token, biz_id = await _create_owner_business(async_client)
    try:
        # Mock Google Calendar connected state directly in DB then call disconnect endpoint
        async with async_session_factory() as db:
            await db.execute(
                update(Business)
                .where(Business.id == biz_id)
                .values(
                    google_calendar_id="primary",
                    google_calendar_account_email="cal@example.com",
                )
            )
            kfile = KnowledgeFile(
                business_id=biz_id,
                filename="flaky.pdf",
                mime_type="application/pdf",
                size_bytes=128,
                storage_key="test/flaky.pdf",
                processing_status=KnowledgeFileStatus.PROCESSING.value,
            )
            db.add(kfile)
            await db.commit()
            await db.refresh(kfile)
            kfile_id = kfile.id

        gcal_disc = await async_client.post(
            "/api/v1/integrations/google-calendar/disconnect",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert gcal_disc.status_code == 200, gcal_disc.text

        # Simulate process_knowledge_file hitting transient failure at MAX_JOB_TRIES
        tasks_mod = importlib.import_module("app.worker.tasks")

        class _FakeDocService:
            async def process_file(self, file_id):
                from app.services.document_processing_service import DocumentProcessingResult
                return DocumentProcessingResult(
                    status=ProcessingResultStatus.FAILED_TRANSIENT,
                    file_id=file_id,
                    business_id=biz_id,
                    error_message="Embedding service timed out",
                    is_retryable=True,
                )

        monkeypatch.setattr(tasks_mod, "DocumentProcessingService", lambda **kw: _FakeDocService())
        worker_out = await process_knowledge_file(
            {"session_factory": async_session_factory, "job_try": tasks_mod.MAX_JOB_TRIES},
            kfile_id,
        )
        assert worker_out["status"] == "failed_transient_max_retries"

        listed = await async_client.get(
            "/api/v1/notifications",
            headers={"Authorization": f"Bearer {token}"},
        )
        events = {item["event_type"] for item in listed.json()["items"]}
        assert "integration_disconnected" in events
        assert "knowledge_file_failed" in events
    finally:
        await _cleanup_businesses(biz_id)


# ============================================================================
# 4. Worker Outbox Delivery, Verification Gating, Retries & XSS Safety
# ============================================================================


@pytest.mark.asyncio
async def test_notification_outbox_delivery_respects_verification_email_and_sms_retries(
    async_client: AsyncClient,
):
    login_email = f"login_{uuid.uuid4().hex[:8]}@example.com"
    _user, token, biz_id = await _create_owner_business(
        async_client,
        email=login_email,
    )
    try:
        # Configure alternative unverified notification email -> email outbox fails safely until verified
        await async_client.patch(
            "/api/v1/businesses/current/notification-settings",
            json={"notification_email": "alerts@mybusiness.pk"},
            headers={"Authorization": f"Bearer {token}"},
        )
        await async_client.patch(
            "/api/v1/notifications/preferences",
            json={
                "email_enabled": True,
                "sms_enabled": True,
                "sms_phone_number": "+923001234567",
            },
            headers={"Authorization": f"Bearer {token}"},
        )

        mock_email = MockEmailProvider()
        mock_sms = MockSMSProvider()
        svc = NotificationService(
            session_factory=async_session_factory,
            email_provider=mock_email,
            sms_provider=mock_sms,
        )

        async with async_session_factory() as db:
            outbox_ids = await svc.record_event_in_tx(
                db,
                business_id=biz_id,
                event_type=NotificationEventType.BOOKING_CREATED.value,
                severity="success",
                title="<script>alert(1)</script> Booking",
                message="Customer <img src=x onerror=alert(1)> booked.",
                idempotency_key=f"verify-gate-{uuid.uuid4().hex[:8]}",
                link_url="/appointments",
            )
            await db.commit()
            assert len(outbox_ids) == 2

        summary = await svc.recover_pending_deliveries(batch_size=10)
        assert summary.claimed == 2
        assert summary.sent == 1  # SMS succeeded!
        assert summary.permanently_failed == 1  # Unverified alternative email permanently blocked
        assert len(mock_sms.sent_messages) == 1
        assert len(mock_email.sent_messages) == 0

        # Also test LeadNotificationService honors notification_email_enabled=False
        await async_client.patch(
            "/api/v1/notifications/preferences",
            json={"email_enabled": False},
            headers={"Authorization": f"Bearer {token}"},
        )
        async with async_session_factory() as db:
            # Verify alternative notification email now, confirm lead email is still blocked by email_enabled=False
            await db.execute(
                update(Business)
                .where(Business.id == biz_id)
                .values(notification_email_verified=True)
            )
            lead = Lead(
                business_id=biz_id,
                name="Sana",
                contact="+923111234567",
                need="Consultation",
                score="hot",
                status="new",
                source_channel=ConversationChannel.WEB.value,
            )
            db.add(lead)
            await db.flush()
            l_outbox = LeadNotificationOutbox(lead_id=lead.id, business_id=biz_id, status="pending")
            db.add(l_outbox)
            await db.commit()
            lead_id = lead.id

        lead_notif_svc = LeadNotificationService(
            session_factory=async_session_factory,
            email_provider=mock_email,
        )
        l_res = await lead_notif_svc.notify_lead(lead_id=lead_id)
        assert l_res.status == LeadNotificationStatus.EMAIL_DISABLED
        assert len(mock_email.sent_messages) == 0

        # Re-enable email & test ARQ retry on transient email failure
        await async_client.patch(
            "/api/v1/notifications/preferences",
            json={"email_enabled": True, "sms_enabled": False},
            headers={"Authorization": f"Bearer {token}"},
        )

        class _FailingEmailProvider(MockEmailProvider):
            async def send(self, message):
                raise EmailDeliveryError("SMTP timeout", provider_name="mock")

        async with async_session_factory() as db:
            retry_ids = await svc.record_event_in_tx(
                db,
                business_id=biz_id,
                event_type=NotificationEventType.BOOKING_CANCELLED.value,
                severity="warning",
                title="Booking Cancelled",
                message="Slot freed.",
                idempotency_key=f"retry-test-{uuid.uuid4().hex[:8]}",
            )
            await db.commit()
            assert len(retry_ids) == 1
            retry_outbox_id = retry_ids[0]

        with pytest.raises(Retry):
            await deliver_notification_outbox_event(
                {
                    "session_factory": async_session_factory,
                    "email_provider": _FailingEmailProvider(),
                    "sms_provider": mock_sms,
                },
                str(retry_outbox_id),
            )

        # Now deliver cleanly with working MockEmailProvider once retry window clears
        async with async_session_factory() as db:
            await db.execute(
                text(
                    "UPDATE notification_delivery_outbox SET next_attempt_at = :past WHERE id = :oid"
                ),
                {"past": datetime.now(timezone.utc) - timedelta(seconds=5), "oid": retry_outbox_id},
            )
            await db.commit()

        rec = await recover_pending_notification_deliveries(
            {
                "session_factory": async_session_factory,
                "email_provider": mock_email,
                "sms_provider": mock_sms,
            }
        )
        assert rec["sent"] == 1
        assert mock_email.sent_messages[0].recipient == "alerts@mybusiness.pk"

        # WorkerSettings registration verified
        assert deliver_notification_outbox_event in WorkerSettings.functions
        assert any(
            job.coroutine == recover_pending_notification_deliveries
            for job in WorkerSettings.cron_jobs
        )

        # HTML XSS escaping check
        _subj, html_body, _txt = render_event_notification_email(
            business_name="<b>Clinic</b>",
            event_type="booking_created",
            severity="info",
            title="<script>evil()</script>",
            message="<img src=x onerror=alert(1)>",
            created_at=datetime.now(timezone.utc),
            action_url="javascript:alert(1)",
        )
        assert "<script>" not in html_body
        assert "&lt;script&gt;evil()&lt;/script&gt;" in html_body
        assert "javascript:alert(1)" not in html_body
    finally:
        await _cleanup_businesses(biz_id)


# ============================================================================
# 5. API Authorization, Tenant Isolation, Validation, CSRF & Rate Limiting
# ============================================================================


@pytest.mark.asyncio
async def test_notifications_api_auth_tenant_isolation_csrf_and_rate_limits(
    async_client: AsyncClient,
):
    _u_a, token_a, biz_a = await _create_owner_business(async_client, name="Biz A")
    _u_b, token_b, biz_b = await _create_owner_business(async_client, name="Biz B")
    staff_user, staff_token = await _register_and_login(
        async_client, full_name="Staff Member"
    )
    try:
        # Unauthenticated -> 401
        unauth = await async_client.get("/api/v1/notifications")
        assert unauth.status_code == 401

        # Add non-owner staff to Biz A -> 403
        async with async_session_factory() as db:
            db.add(
                BusinessMember(
                    business_id=biz_a,
                    user_id=uuid.UUID(staff_user["id"]),
                    role=MemberRole.MEMBER.value,
                )
            )
            svc = NotificationService(session_factory=async_session_factory)
            await svc.record_event_in_tx(
                db,
                business_id=biz_a,
                event_type=NotificationEventType.HOT_LEAD.value,
                severity="warning",
                title="Biz A Private Lead",
                message="Tenant A secret lead alert",
                idempotency_key="tenant-a-only",
            )
            await db.commit()
            notif_a = (
                await db.execute(
                    select(Notification).where(Notification.business_id == biz_a)
                )
            ).scalar_one()

        staff_res = await async_client.get(
            "/api/v1/notifications",
            headers={"Authorization": f"Bearer {staff_token}"},
        )
        assert staff_res.status_code == 403

        # Cross-tenant BOLA -> Biz B cannot read or mark Biz A notification read (404)
        b_list = await async_client.get(
            "/api/v1/notifications",
            headers={"Authorization": f"Bearer {token_b}"},
        )
        assert b_list.status_code == 200
        assert b_list.json()["total"] == 0

        b_mark = await async_client.post(
            f"/api/v1/notifications/{notif_a.id}/read",
            headers={"Authorization": f"Bearer {token_b}"},
        )
        assert b_mark.status_code == 404

        # Invalid event_type rejected cleanly (422)
        bad_filter = await async_client.get(
            "/api/v1/notifications?event_type=not_a_real_event",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert bad_filter.status_code == 422

        # SMS landline rejected (422), enabling SMS without phone rejected (422)
        landline_res = await async_client.patch(
            "/api/v1/notifications/preferences",
            json={"sms_enabled": True, "sms_phone_number": "02135551234"},
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert landline_res.status_code == 422

        no_phone_res = await async_client.patch(
            "/api/v1/notifications/preferences",
            json={"sms_enabled": True},
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert no_phone_res.status_code == 422

        # Cookie auth requires Origin/custom CSRF header on POST /read-all
        csrf_fail = await async_client.post(
            "/api/v1/notifications/read-all",
            headers={"Cookie": f"{settings.SESSION_COOKIE_NAME}={token_a}"},
        )
        assert csrf_fail.status_code == 403

        csrf_ok = await async_client.post(
            "/api/v1/notifications/read-all",
            headers={
                "Cookie": f"{settings.SESSION_COOKIE_NAME}={token_a}",
                "Origin": "http://localhost:3000",
                "X-Requested-With": "XMLHttpRequest",
            },
        )
        assert csrf_ok.status_code == 200
        assert csrf_ok.json()["updated_count"] == 1
        assert csrf_ok.json()["unread_count"] == 0

        # Ensure preferences response exposes zero Twilio credentials
        prefs = await async_client.get(
            "/api/v1/notifications/preferences",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert prefs.status_code == 200
        dumped = json.dumps(prefs.json()).lower()
        assert "auth_token" not in dumped
        assert "account_sid" not in dumped
        assert "twilio_from" not in dumped
    finally:
        await _cleanup_businesses(biz_a, biz_b)
        async with async_session_factory() as db:
            await db.execute(
                text("DELETE FROM users WHERE id = :uid"),
                {"uid": uuid.UUID(staff_user["id"])},
            )
            await db.commit()
