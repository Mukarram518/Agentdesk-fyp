"""Comprehensive API, service, repository, and security tests for Phase 14 Owner Dashboard."""

import base64
from datetime import datetime, timedelta, timezone
from typing import Tuple
import uuid

from httpx import AsyncClient
import pytest

from app.core.database import async_session_factory
from app.models import (
    AppointmentStatus,
    Business,
    BusinessMember,
    ConversationChannel,
    ConversationStatus,
    KnowledgeFileStatus,
    LeadScore,
    LeadStatus,
    MemberRole,
    MessageRole,
    User,
)
from app.repositories import (
    agent_config_repository,
    conversation_repository,
    knowledge_file_repository,
    knowledge_repository,
    message_repository,
    whatsapp_integration_repository,
)
from app.repositories.appointment_repository import appointment_repository
from app.repositories.lead_repository import lead_repository
from app.services.dashboard_service import DashboardValidationError, dashboard_service
from tests.conftest import verify_test_user_email


async def _register_and_login(async_client: AsyncClient, *, name: str) -> Tuple[uuid.UUID, str]:
    email = f"dash_{uuid.uuid4().hex[:10]}@example.com"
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
    owner_name: str = "Dash Owner",
    business_name: str = "Dash Clinic",
) -> Tuple[uuid.UUID, str, uuid.UUID]:
    user_id, token = await _register_and_login(async_client, name=owner_name)
    res = await async_client.post(
        "/api/v1/businesses",
        headers={"Authorization": f"Bearer {token}"},
        json={"name": business_name},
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
async def test_dashboard_summary_auth_rbac_and_missing_business(async_client: AsyncClient):
    """Verify 401 unauthenticated, 404 without business, and 403 non-owner RBAC."""
    unauth = await async_client.get("/api/v1/dashboard/summary")
    assert unauth.status_code == 401

    no_biz_uid, no_biz_tok = await _register_and_login(async_client, name="No Biz User")
    owner_uid, _owner_tok, biz_id = await _create_owner_business(async_client)
    staff_uid, staff_tok = await _register_and_login(async_client, name="Staff User")

    try:
        missing_res = await async_client.get(
            "/api/v1/dashboard/summary",
            headers={"Authorization": f"Bearer {no_biz_tok}"},
        )
        assert missing_res.status_code == 404

        async with async_session_factory() as db:
            db.add(
                BusinessMember(
                    business_id=biz_id,
                    user_id=staff_uid,
                    role=MemberRole.MEMBER.value,
                )
            )
            await db.commit()

        staff_res = await async_client.get(
            "/api/v1/dashboard/summary",
            headers={"Authorization": f"Bearer {staff_tok}"},
        )
        assert staff_res.status_code == 403
    finally:
        await _cleanup([biz_id], [no_biz_uid, owner_uid, staff_uid])


@pytest.mark.asyncio
async def test_dashboard_summary_real_counts_isolation_upcoming_filter_and_secret_redaction(
    async_client: AsyncClient,
):
    """Verify real DB-backed counts, upcoming appointment filters, multi-tenant isolation, and secret redaction."""
    owner_a, tok_a, biz_a = await _create_owner_business(
        async_client, owner_name="Owner A", business_name="Apex Books"
    )
    owner_b, tok_b, biz_b = await _create_owner_business(
        async_client, owner_name="Owner B", business_name="Beacon Dental"
    )

    now = datetime.now(timezone.utc)
    raw_wa_token = "EAAB_SUPER_SECRET_WA_TOKEN_DO_NOT_LEAK_12345"
    raw_wa_phone_id = "109876543210987"
    raw_wa_waba_id = "209876543210987"
    raw_gcal_refresh = "1//0g_SUPER_SECRET_GOOGLE_REFRESH_TOKEN"
    raw_gcal_email = "private-owner-calendar@example.com"
    test_enc_key = base64.b64encode(b"A" * 32).decode("ascii")

    try:
        async with async_session_factory() as db:
            # Configure Tenant A business hours, Google Calendar tokens, allowed origins, AgentConfig, WhatsApp
            biz_a_row = await db.get(Business, biz_a)
            assert biz_a_row is not None
            biz_a_row.allowed_origins = ["https://shop.apexbooks.example"]
            biz_a_row.operating_hours = {
                **biz_a_row.operating_hours,
                "monday": {"is_open": True, "intervals": [{"open": "09:00", "close": "17:00"}]},
            }
            biz_a_row.google_calendar_id = "primary"
            biz_a_row.google_calendar_account_email = raw_gcal_email
            biz_a_row.google_refresh_token = raw_gcal_refresh

            await agent_config_repository.create_default(db, business_id=biz_a)
            await agent_config_repository.update(
                db,
                biz_a,
                chat_enabled=True,
                lead_enabled=True,
                voice_enabled=False,
                tone="friendly",
                greeting="Assalam-o-Alaikum, welcome to Apex Books!",
                language_priority=["ur", "en"],
            )

            await whatsapp_integration_repository.upsert_for_business(
                db,
                business_id=biz_a,
                phone_number_id=raw_wa_phone_id,
                waba_id=raw_wa_waba_id,
                display_phone_number="+92 300 1234567",
                access_token=raw_wa_token,
                is_enabled=True,
                encryption_key=test_enc_key,
            )

            # Tenant A conversations: 1 active web, 1 completed whatsapp, 1 completed voice
            c_web = await conversation_repository.create_conversation(
                db,
                business_id=biz_a,
                channel=ConversationChannel.WEB.value,
                language="en",
                status=ConversationStatus.ACTIVE.value,
                started_at=now - timedelta(hours=3),
            )
            await message_repository.create_message(
                db,
                conversation_id=c_web.id,
                business_id=biz_a,
                role=MessageRole.USER.value,
                content="Do you deliver across Lahore?",
                request_id=uuid.uuid4(),
            )

            c_wa = await conversation_repository.create_conversation(
                db,
                business_id=biz_a,
                channel=ConversationChannel.WHATSAPP.value,
                language="ur",
                status=ConversationStatus.COMPLETED.value,
                started_at=now - timedelta(hours=2),
                external_contact_id="923001234567",
            )
            await message_repository.create_message(
                db,
                conversation_id=c_wa.id,
                business_id=biz_a,
                role=MessageRole.USER.value,
                content="گیارہویں کلاس کی کتاب کی قیمت کیا ہے؟",
                external_message_id="wamid.secret.inbound.001",
            )

            c_voice = await conversation_repository.create_conversation(
                db,
                business_id=biz_a,
                channel=ConversationChannel.VOICE.value,
                language="mixed",
                status=ConversationStatus.COMPLETED.value,
                started_at=now - timedelta(hours=1),
            )
            await message_repository.create_message(
                db,
                conversation_id=c_voice.id,
                business_id=biz_a,
                role=MessageRole.ASSISTANT.value,
                content="Ji bilkul, maths ki book 850 PKR ki hai.",
            )

            # Tenant A leads: 1 hot/new, 1 warm/qualified
            lead_old = await lead_repository.create_lead(
                db,
                business_id=biz_a,
                conversation_id=c_web.id,
                name="Sana Tariq",
                contact="sana@example.com",
                need="Bulk school textbooks",
                score=LeadScore.WARM.value,
                status=LeadStatus.QUALIFIED.value,
                source_channel=ConversationChannel.WEB.value,
            )
            lead_old.created_at = now - timedelta(hours=2)

            lead_new = await lead_repository.create_lead(
                db,
                business_id=biz_a,
                conversation_id=c_wa.id,
                name="Bilal Ahmed",
                contact="+923009876543",
                need="11th Class Mathematics bundle",
                score=LeadScore.HOT.value,
                status=LeadStatus.NEW.value,
                source_channel=ConversationChannel.WHATSAPP.value,
            )
            lead_new.created_at = now - timedelta(minutes=15)

            # Tenant A appointments: 2 upcoming active (pending, confirmed) + 3 excluded (past, cancelled, completed)
            appt_next = await appointment_repository.create_appointment(
                db,
                business_id=biz_a,
                conversation_id=c_web.id,
                customer_name="Ayesha Khan",
                customer_phone="+923001112233",
                scheduled_at=now + timedelta(hours=4),
                duration_minutes=30,
                service="Curriculum Consultation",
                google_event_id="gcal_secret_event_1",
                status=AppointmentStatus.CONFIRMED.value,
            )
            appt_later = await appointment_repository.create_appointment(
                db,
                business_id=biz_a,
                conversation_id=c_voice.id,
                customer_name="Usman Ali",
                customer_email="usman@example.com",
                scheduled_at=now + timedelta(days=1),
                duration_minutes=30,
                service="Wholesale Order Review",
                status=AppointmentStatus.PENDING.value,
            )
            # Past appointment -> must be excluded
            await appointment_repository.create_appointment(
                db,
                business_id=biz_a,
                customer_name="Past Customer",
                customer_phone="+923004445566",
                scheduled_at=now - timedelta(days=1),
                duration_minutes=30,
                status=AppointmentStatus.CONFIRMED.value,
            )
            # Cancelled future appointment -> must be excluded
            await appointment_repository.create_appointment(
                db,
                business_id=biz_a,
                customer_name="Cancelled Customer",
                customer_phone="+923004445567",
                scheduled_at=now + timedelta(hours=6),
                duration_minutes=30,
                status=AppointmentStatus.CANCELLED.value,
            )
            # Completed future appointment -> must be excluded
            await appointment_repository.create_appointment(
                db,
                business_id=biz_a,
                customer_name="Completed Customer",
                customer_phone="+923004445568",
                scheduled_at=now + timedelta(hours=8),
                duration_minutes=30,
                status=AppointmentStatus.COMPLETED.value,
            )

            # Tenant A knowledge: 2 FAQs + 1 chunk + 1 ready / 1 processing / 1 failed files
            await knowledge_repository.create_faq(
                db, biz_a, question="Store hours?", answer="9 AM to 8 PM"
            )
            await knowledge_repository.create_faq(
                db, biz_a, question="Cash on delivery?", answer="Yes nationwide"
            )
            ready_file = await knowledge_file_repository.create_file(
                db,
                biz_a,
                filename="catalog.pdf",
                storage_key="biz_a/catalog.pdf",
                mime_type="application/pdf",
                size_bytes=1024,
                processing_status=KnowledgeFileStatus.READY.value,
            )
            await knowledge_repository.create_chunk(
                db,
                biz_a,
                answer="Math textbook price is 850 PKR.",
                source_file_id=ready_file.id,
                chunk_index=0,
            )
            await knowledge_file_repository.create_file(
                db,
                biz_a,
                filename="syllabus.docx",
                storage_key="biz_a/syllabus.docx",
                mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                size_bytes=2048,
                processing_status=KnowledgeFileStatus.PROCESSING.value,
            )
            await knowledge_file_repository.create_file(
                db,
                biz_a,
                filename="broken.pdf",
                storage_key="biz_a/broken.pdf",
                mime_type="application/pdf",
                size_bytes=512,
                processing_status=KnowledgeFileStatus.FAILED.value,
            )

            # Tenant B data (must remain isolated from Tenant A and be empty-free for Tenant B check)
            c_b = await conversation_repository.create_conversation(
                db,
                business_id=biz_b,
                channel=ConversationChannel.WEB.value,
                language="en",
                status=ConversationStatus.ACTIVE.value,
                started_at=now,
            )
            await message_repository.create_message(
                db,
                conversation_id=c_b.id,
                business_id=biz_b,
                role=MessageRole.USER.value,
                content="Tenant B confidential dental question",
            )
            await lead_repository.create_lead(
                db,
                business_id=biz_b,
                name="Tenant B Lead",
                contact="b@example.com",
                score=LeadScore.HOT.value,
                status=LeadStatus.NEW.value,
            )
            await db.commit()

        # Pass forged business_id query param -> must be ignored (returns Tenant A only)
        res_a = await async_client.get(
            f"/api/v1/dashboard/summary?business_id={biz_b}",
            headers={"Authorization": f"Bearer {tok_a}"},
        )
        assert res_a.status_code == 200, res_a.text
        body_text = res_a.text
        data_a = res_a.json()

        assert data_a["business_id"] == str(biz_a)
        assert data_a["business_name"] == "Apex Books"
        assert data_a["overview"] == {
            "total_conversations": 3,
            "active_conversations": 1,
            "total_leads": 2,
            "new_leads": 1,
            "hot_leads": 1,
            "upcoming_appointments": 2,
            "active_agents": 2,
        }

        assert [item["id"] for item in data_a["recent_conversations"]] == [
            str(c_voice.id),
            str(c_wa.id),
            str(c_web.id),
        ]
        assert data_a["recent_conversations"][1]["last_message_preview"] == (
            "گیارہویں کلاس کی کتاب کی قیمت کیا ہے؟"
        )
        assert [item["id"] for item in data_a["recent_leads"]] == [
            str(lead_new.id),
            str(lead_old.id),
        ]
        assert [item["id"] for item in data_a["upcoming_appointments"]] == [
            str(appt_next.id),
            str(appt_later.id),
        ]
        assert "Past Customer" not in body_text
        assert "Cancelled Customer" not in body_text
        assert "Completed Customer" not in body_text

        assert data_a["knowledge"] == {
            "faq_count": 2,
            "document_count": 3,
            "ready_document_count": 1,
            "processing_document_count": 1,
            "failed_document_count": 1,
            "chunk_count": 1,
            "is_ready": True,
        }
        assert data_a["agents"] == {
            "chat_enabled": True,
            "lead_enabled": True,
            "voice_enabled": False,
            "tone": "friendly",
            "language_priority": ["ur", "en"],
            "has_custom_greeting": True,
            "has_custom_voice": False,
        }
        assert data_a["channels"]["web_chat"] == {
            "enabled": True,
            "allowed_origin_count": 1,
            "conversation_count": 1,
        }
        assert data_a["channels"]["whatsapp"]["enabled"] is True
        assert data_a["channels"]["whatsapp"]["connected"] is True
        assert data_a["channels"]["whatsapp"]["display_phone_number"] == "+92 300 1234567"
        assert data_a["channels"]["whatsapp"]["conversation_count"] == 1
        assert data_a["channels"]["voice"]["enabled"] is False
        assert data_a["channels"]["voice"]["conversation_count"] == 1
        assert data_a["channels"]["google_calendar"]["connected"] is True
        assert data_a["channels"]["google_calendar"]["requires_calendar_selection"] is False
        assert data_a["setup"] == {
            "knowledge_ready": True,
            "channel_ready": True,
            "agent_configured": True,
            "booking_hours_configured": True,
        }

        # Strict secret & external identifier redaction checks
        for forbidden in (
            raw_wa_token,
            raw_wa_phone_id,
            raw_wa_waba_id,
            raw_gcal_refresh,
            raw_gcal_email,
            "wamid.secret.inbound.001",
            "gcal_secret_event_1",
            "Tenant B confidential dental question",
            "Tenant B Lead",
            "923001234567",
            "https://shop.apexbooks.example",
        ):
            assert forbidden not in body_text

        # Tenant B sees only its own data
        res_b = await async_client.get(
            "/api/v1/dashboard/summary",
            headers={"Authorization": f"Bearer {tok_b}"},
        )
        assert res_b.status_code == 200, res_b.text
        data_b = res_b.json()
        assert data_b["business_id"] == str(biz_b)
        assert data_b["overview"]["total_conversations"] == 1
        assert data_b["overview"]["total_leads"] == 1
        assert data_b["overview"]["upcoming_appointments"] == 0
        assert "Apex Books" not in res_b.text
    finally:
        await _cleanup([biz_a, biz_b], [owner_a, owner_b])


@pytest.mark.asyncio
async def test_dashboard_summary_empty_business_and_service_validation(async_client: AsyncClient):
    """Verify safe empty/uninitialized defaults and service validation."""
    owner_uid, token, biz_id = await _create_owner_business(
        async_client, owner_name="Fresh Owner", business_name="Fresh Studio"
    )
    try:
        res = await async_client.get(
            "/api/v1/dashboard/summary",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert res.status_code == 200, res.text
        data = res.json()
        assert data["overview"] == {
            "total_conversations": 0,
            "active_conversations": 0,
            "total_leads": 0,
            "new_leads": 0,
            "hot_leads": 0,
            "upcoming_appointments": 0,
            "active_agents": 3,
        }
        assert data["recent_conversations"] == []
        assert data["recent_leads"] == []
        assert data["upcoming_appointments"] == []
        assert data["knowledge"]["is_ready"] is False
        assert data["channels"]["whatsapp"]["connected"] is False
        assert data["channels"]["google_calendar"]["connected"] is False
        assert data["setup"]["knowledge_ready"] is False
        assert data["setup"]["agent_configured"] is False
        assert data["setup"]["booking_hours_configured"] is False

        async with async_session_factory() as db:
            with pytest.raises(DashboardValidationError):
                await dashboard_service.get_summary(db, business=None)  # type: ignore[arg-type]
    finally:
        await _cleanup([biz_id], [owner_uid])
