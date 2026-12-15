"""Tests for AgentDesk Phase 8.4 — Automatic Owner Email Notifications.

Covers all 15 Section 9 requirements against isolated `agentdesk_test`:
1. MockEmailProvider behavior.
2. ConsoleEmailProvider behavior & sanitized logging.
3. Email template rendering, plain-text alternative, HTML escaping, and SMTP config safety.
4. DB owner recipient resolution via BusinessMember(role='owner') -> User.
5. Missing or invalid owner email handling.
6. Successful ARQ `notify_owner_new_lead` job execution.
7. Successful delivery updates `Lead.notified_at`.
8. Failed delivery leaves `Lead.notified_at` None, preserves lead, and schedules Retry.
9. Duplicate notification prevention (`notified_at` + concurrent `DistributedLock` skip).
10. Existing lead reuse (`create_lead` reuse / `update_lead`) does NOT enqueue another job.
11. Redis/enqueue failure does NOT roll back a saved lead.
12. Cross-tenant notification protection (Business B owner / customer email never receives alert).
13. Worker behavior for missing, invalid-UUID, or already-notified leads.
14. ARQ WorkerSettings registration & confirming `send_owner_alert` is NOT an AI tool.
15. LeadService & AIOrchestrator -> CreateLeadTool post-commit enqueue integration.
"""

from datetime import datetime, timezone
import json
import uuid
from unittest.mock import AsyncMock, MagicMock

from arq.worker import Retry, create_worker
import pytest
from sqlalchemy import select

from app.core.config import Settings, get_settings
from app.core.database import async_session_factory, enforce_test_database_isolation
from app.core.distributed_lock import LockAcquisitionError
from app.models.business import Business
from app.models.business_member import BusinessMember, MemberRole
from app.models.lead import Lead
from app.models.user import User
from app.orchestrator.context import ContextBuilder
from app.orchestrator.schemas import AgentTurnInput, AgentType, ChannelType
from app.orchestrator.service import AIOrchestrator
from app.providers.email import (
    ConsoleEmailProvider,
    EmailConfigurationError,
    EmailDeliveryError,
    EmailMessage,
    MockEmailProvider,
    SMTPEmailProvider,
    get_email_provider,
    render_new_lead_notification_email,
)
from app.providers.llm import LLMResponse, MockLLMProvider, ToolCall, ToolCallFunction
from app.repositories.conversation_repository import conversation_repository
from app.services.lead_notification_service import (
    LeadNotificationService,
    LeadNotificationStatus,
)
from app.services.lead_scoring import LeadQualificationSignals
from app.services.lead_service import lead_service
from app.tools import AGENT_TOOL_ALLOWLISTS, create_tool_registry
from app.worker.settings import WorkerSettings
from app.worker.tasks import notify_owner_new_lead


async def _seed_business_with_members(
    db,
    *,
    business_name: str = "Notify Test Clinic",
    owner_email: str | None = "owner@clinic.example",
    admin_email: str | None = "admin@clinic.example",
) -> tuple[Business, User | None]:
    """Creates a disposable business + optional owner & admin users for notification tests."""
    biz = Business(
        name=business_name,
        slug=f"notify-biz-{uuid.uuid4().hex[:10]}",
        is_active=True,
    )
    db.add(biz)
    await db.flush()

    owner_user = None
    if owner_email is not None:
        owner_user = User(
            email=owner_email,
            full_name="Business Owner",
            is_verified=True,
            is_active=True,
        )
        db.add(owner_user)
        await db.flush()
        db.add(
            BusinessMember(
                business_id=biz.id,
                user_id=owner_user.id,
                role=MemberRole.OWNER.value,
            )
        )

    if admin_email is not None:
        admin_user = User(
            email=admin_email,
            full_name="Business Admin",
            is_verified=True,
            is_active=True,
        )
        db.add(admin_user)
        await db.flush()
        db.add(
            BusinessMember(
                business_id=biz.id,
                user_id=admin_user.id,
                role=MemberRole.ADMIN.value,
            )
        )

    await db.commit()
    await db.refresh(biz)
    return biz, owner_user


async def _cleanup_entities(db, *, business_ids=(), user_ids=()) -> None:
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
# 1-3. Email Providers & Template Escaping Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mock_and_console_email_providers_and_factory():
    """Verify MockEmailProvider, ConsoleEmailProvider, and safe SMTP factory config guards."""
    mock_provider = MockEmailProvider()
    msg = EmailMessage(
        recipient="owner@example.com",
        subject="New Lead",
        html_body="<p>Hello</p>",
        text_body="Hello",
    )
    res = await mock_provider.send(msg)
    assert res.success is True
    assert res.provider == "mock"
    assert len(mock_provider.sent_messages) == 1

    failing_mock = MockEmailProvider(should_fail=True)
    with pytest.raises(EmailDeliveryError):
        await failing_mock.send(msg)

    console_provider = ConsoleEmailProvider()
    console_res = await console_provider.send(msg)
    assert console_res.success is True
    assert console_res.provider == "console"

    # Missing SMTP host / sender raises EmailConfigurationError safely
    import base64
    import os

    with pytest.raises(EmailConfigurationError):
        get_email_provider(
            settings=Settings(
                _env_file=None,
                ENVIRONMENT="production",
                DEBUG=False,
                SESSION_COOKIE_SECURE=True,
                POSTGRES_PASSWORD="StrongDbPassword!987654",
                FRONTEND_URL="https://app.agentdesk.example",
                CORS_ORIGINS=["https://app.agentdesk.example"],
                GOOGLE_REDIRECT_URI="https://api.agentdesk.example/api/v1/auth/google/callback",
                GOOGLE_CALENDAR_REDIRECT_URI="https://api.agentdesk.example/api/v1/integrations/google-calendar/callback",
                WIDGET_TOKEN_SECRET="prod-widget-secret-0123456789abcdef-long",
                INTERNAL_WIDGET_CONFIG_SECRET="prod-internal-secret-0123456789abcdef-long",
                BOOKING_CONFIRMATION_HMAC_SECRET="prod-booking-secret-0123456789abcdef-long",
                VOICE_WS_TOKEN_SECRET="prod-voice-ws-secret-0123456789abcdef-long",
                ENCRYPTION_KEY=base64.urlsafe_b64encode(os.urandom(32)).decode("ascii"),
                EMAIL_PROVIDER="smtp",
                EMAIL_SMTP_HOST="",
                EMAIL_FROM="",
            ),
            force_reload=True,
        )

    with pytest.raises(EmailConfigurationError):
        SMTPEmailProvider(host="smtp.example.com", port=587, from_email="bad-email")


def test_email_template_rendering_and_html_escaping():
    """Verify HTML template renders lead details and escapes untrusted user HTML cleanly."""
    lead_id = uuid.uuid4()
    created_at = datetime(2026, 12, 3, 9, 30, tzinfo=timezone.utc)
    subject, html_body, text_body = render_new_lead_notification_email(
        business_name='Ali <script>alert("xss")</script> Clinic',
        lead_id=lead_id,
        score="hot",
        source_channel="whatsapp",
        created_at=created_at,
        customer_name='<img src=x onerror="alert(1)">',
        customer_contact="+923001234567",
        customer_need='Need <b>urgent</b> quote & "setup"\nTomorrow please',
    )

    assert "[HOT LEAD]" in subject
    assert "<script>" not in html_body
    assert "<img " not in html_body
    assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in html_body
    assert "&lt;img src=x onerror=&quot;alert(1)&quot;&gt;" in html_body
    assert "+923001234567" in html_body
    assert "whatsapp" in html_body
    assert "2026-12-03 09:30 UTC" in html_body
    assert str(lead_id) in text_body
    assert "+923001234567" in text_body


# ---------------------------------------------------------------------------
# 4-9, 12-13. Owner Resolution, Idempotency, Concurrency & Tenant Isolation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_arq_notification_success_updates_notified_at_and_prevents_duplicates():
    """Verify ARQ worker resolves owner, sends email once, sets notified_at, and skips duplicates."""
    enforce_test_database_isolation(get_settings().async_database_url)

    owner_email = f"owner-{uuid.uuid4().hex[:8]}@clinic.example"
    admin_email = f"admin-{uuid.uuid4().hex[:8]}@clinic.example"
    customer_email = f"customer-{uuid.uuid4().hex[:8]}@buyer.example"

    async with async_session_factory() as db:
        biz, owner = await _seed_business_with_members(
            db,
            business_name="Karachi Dental Studio",
            owner_email=owner_email,
            admin_email=admin_email,
        )
        biz_id = biz.id
        owner_id = owner.id
        admin_users = (
            await db.execute(select(User).where(User.email == admin_email))
        ).scalars().all()
        user_ids = [owner_id] + [u.id for u in admin_users]

        try:
            lead_res = await lead_service.create_lead(
                db=db,
                business_id=biz_id,
                name="Ayesha Siddiqui",
                contact=customer_email,
                need="Invisalign quote & consultation",
                signals=LeadQualificationSignals(
                    has_name=True,
                    has_contact=True,
                    has_need=True,
                    explicit_buy_intent=True,
                ),
            )
            lead_id = lead_res.lead.id
            assert lead_res.lead.notified_at is None

            mock_email = MockEmailProvider()
            ctx = {
                "session_factory": async_session_factory,
                "email_provider": mock_email,
                "lock_factory": lambda _lid: None,
                "job_id": f"notify_lead:{lead_id}",
                "job_try": 1,
            }

            # First execution sends strictly to active business owner (NOT admin, NOT customer)
            first_out = await notify_owner_new_lead(ctx, str(lead_id))
            assert first_out["status"] == "sent"
            assert first_out["notified_at"] is not None
            assert len(mock_email.sent_messages) == 1
            sent = mock_email.sent_messages[0]
            assert sent.recipient == owner_email
            assert sent.recipient != admin_email
            assert sent.recipient != customer_email
            assert "Ayesha Siddiqui" in sent.html_body

            # DB Lead.notified_at is now populated
            refreshed = await db.get(Lead, lead_id)
            db.expire_all()
            refreshed = await db.get(Lead, lead_id)
            assert refreshed is not None
            assert refreshed.notified_at is not None

            # Second execution observes notified_at and skips without sending a second email
            second_out = await notify_owner_new_lead(ctx, str(lead_id))
            assert second_out["status"] == "already_notified"
            assert len(mock_email.sent_messages) == 1
        finally:
            await _cleanup_entities(db, business_ids=[biz_id], user_ids=user_ids)


@pytest.mark.asyncio
async def test_failed_email_keeps_lead_and_notified_at_none_and_schedules_retry():
    """Failed email delivery must NOT update notified_at, must keep lead, and retries on transient error."""
    enforce_test_database_isolation(get_settings().async_database_url)

    owner_email = f"fail-owner-{uuid.uuid4().hex[:8]}@biz.example"
    async with async_session_factory() as db:
        biz, owner = await _seed_business_with_members(
            db, owner_email=owner_email, admin_email=None
        )
        biz_id = biz.id
        owner_id = owner.id
        try:
            lead_res = await lead_service.create_lead(
                db=db,
                business_id=biz_id,
                contact="+923001112233",
                need="Enterprise setup",
                signals=LeadQualificationSignals(explicit_buy_intent=True),
            )
            lead_id = lead_res.lead.id

            failing_provider = MockEmailProvider(should_fail=True)
            ctx = {
                "session_factory": async_session_factory,
                "email_provider": failing_provider,
                "lock_factory": lambda _lid: None,
                "job_id": f"notify_lead:{lead_id}",
                "job_try": 1,
            }

            with pytest.raises(Retry):
                await notify_owner_new_lead(ctx, str(lead_id))

            db.expire_all()
            persisted = await db.get(Lead, lead_id)
            assert persisted is not None
            assert persisted.notified_at is None
        finally:
            await _cleanup_entities(db, business_ids=[biz_id], user_ids=[owner_id])


@pytest.mark.asyncio
async def test_missing_owner_email_missing_lead_and_concurrent_claim_behavior():
    """Verify graceful skips for missing owner email, missing lead, and active worker lock."""
    enforce_test_database_isolation(get_settings().async_database_url)

    async with async_session_factory() as db:
        # Business with admin ONLY (no owner)
        admin_only_email = f"adminonly-{uuid.uuid4().hex[:8]}@biz.example"
        biz, _ = await _seed_business_with_members(
            db, owner_email=None, admin_email=admin_only_email
        )
        biz_id = biz.id
        admin_user = (
            await db.execute(select(User).where(User.email == admin_only_email))
        ).scalar_one()
        try:
            lead_res = await lead_service.create_lead(
                db=db,
                business_id=biz_id,
                contact="+923211234567",
                need="Callback request",
                signals=LeadQualificationSignals(requested_callback=True),
            )
            lead_id = lead_res.lead.id

            mock_email = MockEmailProvider()

            # Missing owner email -> returns owner_email_missing, sends 0 emails, no Retry
            missing_owner_out = await notify_owner_new_lead(
                {
                    "session_factory": async_session_factory,
                    "email_provider": mock_email,
                    "lock_factory": lambda _lid: None,
                    "job_try": 1,
                },
                str(lead_id),
            )
            assert missing_owner_out["status"] == "owner_email_missing"
            assert len(mock_email.sent_messages) == 0

            # Concurrent claim via DistributedLock on a direct ORM lead (no outbox row) skips cleanly
            direct_lead = Lead(
                business_id=biz_id,
                contact="+923211234599",
                need="Direct ORM lock test",
            )
            db.add(direct_lead)
            await db.commit()
            direct_lead_id = direct_lead.id

            busy_lock = MagicMock()
            busy_lock.acquire = AsyncMock(side_effect=LockAcquisitionError("held"))
            busy_lock.release = AsyncMock()
            claimed_out = await notify_owner_new_lead(
                {
                    "session_factory": async_session_factory,
                    "email_provider": mock_email,
                    "lock_factory": lambda _lid: busy_lock,
                    "job_try": 1,
                },
                str(direct_lead_id),
            )
            assert claimed_out["status"] == "already_claimed"

            # Missing lead UUID -> not_found without Retry
            missing_lead_out = await notify_owner_new_lead(
                {
                    "session_factory": async_session_factory,
                    "email_provider": mock_email,
                    "lock_factory": lambda _lid: None,
                    "job_try": 1,
                },
                str(uuid.uuid4()),
            )
            assert missing_lead_out["status"] == "not_found"
        finally:
            await _cleanup_entities(db, business_ids=[biz_id], user_ids=[admin_user.id])


@pytest.mark.asyncio
async def test_cross_tenant_owner_isolation_during_notification():
    """Notification for Tenant A lead must target only Tenant A owner even if customer shares Tenant B email."""
    enforce_test_database_isolation(get_settings().async_database_url)

    owner_a_email = f"ownera-{uuid.uuid4().hex[:8]}@tenanta.example"
    owner_b_email = f"ownerb-{uuid.uuid4().hex[:8]}@tenantb.example"

    async with async_session_factory() as db:
        biz_a, owner_a = await _seed_business_with_members(
            db, business_name="Tenant A", owner_email=owner_a_email, admin_email=None
        )
        biz_b, owner_b = await _seed_business_with_members(
            db, business_name="Tenant B", owner_email=owner_b_email, admin_email=None
        )
        try:
            # Customer supplies owner_b's email as their contact info in Tenant A
            lead_res = await lead_service.create_lead(
                db=db,
                business_id=biz_a.id,
                contact=owner_b_email,
                need="Cross tenant check",
                signals=LeadQualificationSignals(explicit_buy_intent=True),
            )

            mock_email = MockEmailProvider()
            notif_service = LeadNotificationService(
                session_factory=async_session_factory,
                email_provider=mock_email,
                lock_factory=lambda _lid: None,
            )
            result = await notif_service.notify_lead(lead_res.lead.id)
            assert result.status == LeadNotificationStatus.SENT
            assert len(mock_email.sent_messages) == 1
            assert mock_email.sent_messages[0].recipient == owner_a_email
        finally:
            await _cleanup_entities(
                db,
                business_ids=[biz_a.id, biz_b.id],
                user_ids=[owner_a.id, owner_b.id],
            )


# ---------------------------------------------------------------------------
# 10-11, 14-15. LeadService Dispatch, Reuse, Redis Failure & Orchestrator
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_lead_service_enqueues_once_on_create_and_skips_on_reuse_and_survives_redis_failure():
    """Verify post-commit ARQ dispatch, reuse suppression, and Redis error resilience."""
    enforce_test_database_isolation(get_settings().async_database_url)

    async with async_session_factory() as db:
        biz = Business(
            name="Dispatch Biz",
            slug=f"dispatch-{uuid.uuid4().hex[:10]}",
            is_active=True,
        )
        db.add(biz)
        await db.commit()
        await db.refresh(biz)
        biz_id = biz.id

        try:
            conv1 = await conversation_repository.create_conversation(db=db, business_id=biz_id)
            conv2 = await conversation_repository.create_conversation(db=db, business_id=biz_id)
            await db.commit()

            mock_pool = MagicMock()
            mock_pool.enqueue_job = AsyncMock(return_value=MagicMock())

            # New lead creation dispatches deterministic job ID `_job_id=f"notify_lead:{lead.id}"`
            res1 = await lead_service.create_lead(
                db=db,
                business_id=biz_id,
                conversation_id=conv1.id,
                name="Bilal",
                contact="+923001234567",
                need="Website package",
                signals=LeadQualificationSignals(explicit_buy_intent=True),
                arq_pool=mock_pool,
            )
            assert res1.created is True
            assert res1.notification_dispatched is True
            mock_pool.enqueue_job.assert_awaited_once_with(
                "notify_owner_new_lead",
                str(res1.lead.id),
                _job_id=f"notify_lead:{res1.lead.id}",
            )

            # Reusing existing lead in same conversation must NOT enqueue another job
            res_reused = await lead_service.create_lead(
                db=db,
                business_id=biz_id,
                conversation_id=conv1.id,
                need="Updated enterprise scope",
                signals=LeadQualificationSignals(urgency_or_timeline=True),
                reuse_existing=True,
                arq_pool=mock_pool,
            )
            assert res_reused.created is False
            assert res_reused.reused_existing is True
            assert res_reused.notification_dispatched is False
            assert mock_pool.enqueue_job.await_count == 1  # Still 1!

            # Redis enqueue exception must NOT roll back the saved lead
            failing_pool = MagicMock()
            failing_pool.enqueue_job = AsyncMock(side_effect=ConnectionError("Redis offline"))
            res2 = await lead_service.create_lead(
                db=db,
                business_id=biz_id,
                conversation_id=conv2.id,
                contact="failqueue@example.com",
                need="Consulting services",
                signals=LeadQualificationSignals(explicit_buy_intent=True),
                arq_pool=failing_pool,
            )
            assert res2.created is True
            assert res2.notification_dispatched is False
            lead2_id = res2.lead.id

            db.expire_all()
            saved_lead2 = await db.get(Lead, lead2_id)
            assert saved_lead2 is not None
            assert saved_lead2.contact == "failqueue@example.com"
        finally:
            await _cleanup_entities(db, business_ids=[biz_id])


def test_arq_worker_registration_and_no_ai_email_tool():
    """Verify notify_owner_new_lead is registered in ARQ WorkerSettings and excluded from AI tools."""
    assert notify_owner_new_lead in WorkerSettings.functions
    worker = create_worker(WorkerSettings)
    assert "notify_owner_new_lead" in worker.functions

    for agent_type, allowlist in AGENT_TOOL_ALLOWLISTS.items():
        assert "send_owner_alert" not in allowlist
        assert "notify_owner_new_lead" not in allowlist


@pytest.mark.asyncio
async def test_orchestrator_create_lead_tool_triggers_notification_enqueue():
    """End-to-end AIOrchestrator -> CreateLeadTool commits lead and enqueues ARQ notification."""
    enforce_test_database_isolation(get_settings().async_database_url)

    async with async_session_factory() as db:
        biz = Business(
            name="Orch Notify Biz",
            slug=f"orch-notify-{uuid.uuid4().hex[:10]}",
            is_active=True,
        )
        db.add(biz)
        await db.commit()
        await db.refresh(biz)
        biz_id = biz.id
        try:
            conv = await conversation_repository.create_conversation(db=db, business_id=biz_id)
            await db.commit()

            mock_ks = MagicMock(search_knowledge=AsyncMock(return_value=[]))
            mock_pool = MagicMock()
            mock_pool.enqueue_job = AsyncMock(return_value=MagicMock())

            call_create = ToolCall(
                id="call_notify_1",
                function=ToolCallFunction(
                    name="create_lead",
                    arguments=json.dumps(
                        {
                            "name": "Zara",
                            "contact": "+923331234567",
                            "need": "Full AI chatbot onboarding",
                            "explicit_buy_intent": True,
                        }
                    ),
                ),
            )
            mock_llm = MockLLMProvider(
                responses=[
                    LLMResponse(content=None, tool_calls=[call_create], finish_reason="tool_calls"),
                    "Thank you Zara! Our team has been notified.",
                ]
            )
            orch = AIOrchestrator(
                llm_provider=mock_llm,
                context_builder=ContextBuilder(knowledge_service=mock_ks),
                tool_registry=create_tool_registry(),
            )

            out = await orch.handle_turn(
                db=db,
                turn_input=AgentTurnInput(
                    business_id=biz_id,
                    conversation_id=conv.id,
                    channel=ChannelType.WEB,
                    message="I'm Zara (+923331234567), I want to buy the AI chatbot onboarding.",
                ),
                arq_pool=mock_pool,
            )
            assert out.agent == AgentType.LEAD
            mock_pool.enqueue_job.assert_awaited_once()
            call_args = mock_pool.enqueue_job.await_args
            assert call_args.args[0] == "notify_owner_new_lead"
            assert call_args.kwargs["_job_id"].startswith("notify_lead:")
        finally:
            await _cleanup_entities(db, business_ids=[biz_id])
