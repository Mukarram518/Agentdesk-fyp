"""Phase 17 Stage 6 — Complete Cross-Phase FYP End-to-End Acceptance & QA Workflow."""

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import time
from typing import Dict
from unittest.mock import AsyncMock, patch
import uuid
from zoneinfo import ZoneInfo

import docx
from httpx import AsyncClient
from pydantic import SecretStr
import pytest
from sqlalchemy import update

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.main import app
from app.models.appointment import Appointment
from app.models.lead import Lead, LeadScore, LeadStatus
from app.models.notification import NotificationEventType
from app.orchestrator.schemas import AgentTurnOutput, AgentType, IntentType, LanguageCode
from app.providers.email import MockEmailProvider
from app.providers.messaging.factory import clear_whatsapp_provider_cache
from app.services.document_processing_service import DocumentProcessingService
from app.services.notification_service import notification_service
from app.core.internal_auth import (
    INTERNAL_NONCE_HEADER,
    INTERNAL_SIGNATURE_HEADER,
    INTERNAL_TIMESTAMP_HEADER,
    build_internal_embed_config_canonical_message,
)

settings = get_settings()

TEST_INTERNAL_SECRET = "stage6-e2e-internal-widget-secret-min-32-chars!"
TEST_WIDGET_SECRET = "stage6-e2e-widget-jwt-secret-min-32-chars-abcd!"
TEST_VOICE_SECRET = "stage6-e2e-voice-ws-secret-min-32-chars-efgh!"
HOSTED_SESSION_PATH = "/api/v1/internal/widget/hosted-session"
KARACHI_TZ = ZoneInfo("Asia/Karachi")


def _new_fernet_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")


def _sign_internal_headers(public_widget_id: uuid.UUID, path: str = HOSTED_SESSION_PATH) -> dict[str, str]:
    ts = str(int(time.time()))
    nonce = f"e2e_{secrets.token_urlsafe(20)}"
    canonical = build_internal_embed_config_canonical_message(
        method="POST",
        path=path,
        public_widget_id=public_widget_id,
        timestamp=ts,
        nonce=nonce,
    )
    sig = hmac.new(
        TEST_INTERNAL_SECRET.encode("utf-8"),
        canonical.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return {
        INTERNAL_TIMESTAMP_HEADER: ts,
        INTERNAL_NONCE_HEADER: nonce,
        INTERNAL_SIGNATURE_HEADER: sig,
    }


def _sign_whatsapp_webhook(payload_bytes: bytes, app_secret: str) -> str:
    digest = hmac.new(app_secret.encode("utf-8"), payload_bytes, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _next_karachi_weekday_10am_utc() -> datetime:
    now_local = datetime.now(KARACHI_TZ)
    candidate_date = (now_local + timedelta(days=2)).date()
    while candidate_date.weekday() >= 5:
        candidate_date += timedelta(days=1)
    local_dt = datetime(
        candidate_date.year,
        candidate_date.month,
        candidate_date.day,
        10,
        0,
        0,
        tzinfo=KARACHI_TZ,
    )
    return local_dt.astimezone(timezone.utc)


def _csrf_headers(token: str) -> Dict[str, str]:
    return {
        "Origin": "http://localhost:3000",
        "X-Requested-With": "XMLHttpRequest",
        "Cookie": f"{settings.SESSION_COOKIE_NAME}={token}",
    }


@pytest.mark.asyncio
async def test_phase17_complete_fyp_cross_feature_e2e_workflow(
    async_client: AsyncClient,
    monkeypatch,
):
    """End-to-end QA workflow connecting all Phase 1-17 owner and customer flows under real DB/Redis."""
    enc_key = _new_fernet_key()
    wa_app_secret = "wa_e2e_app_secret_0123456789"
    wa_verify_token = "wa_e2e_verify_token_0123456789"

    monkeypatch.setattr(settings, "WIDGET_TOKEN_SECRET", SecretStr(TEST_WIDGET_SECRET))
    monkeypatch.setattr(settings, "INTERNAL_WIDGET_CONFIG_SECRET", SecretStr(TEST_INTERNAL_SECRET))
    monkeypatch.setattr(settings, "VOICE_WS_TOKEN_SECRET", SecretStr(TEST_VOICE_SECRET))
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", enc_key)
    monkeypatch.setattr(settings, "FRONTEND_URL", "http://localhost:3000")
    monkeypatch.setattr(settings, "CORS_ORIGINS", ["http://localhost:3000"])
    monkeypatch.setattr(settings, "WHATSAPP_PROVIDER", "mock")
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", SecretStr(wa_app_secret))
    monkeypatch.setattr(settings, "WHATSAPP_VERIFY_TOKEN", SecretStr(wa_verify_token))
    monkeypatch.setattr(settings, "STT_PROVIDER", "mock")
    monkeypatch.setattr(settings, "TTS_PROVIDER", "mock")
    monkeypatch.setattr(settings, "CHAT_RATE_LIMIT_IP_BURST", 40)
    clear_whatsapp_provider_cache()

    mock_email = MockEmailProvider()
    owner_a_email = f"qa_owner_a_{uuid.uuid4().hex[:8]}@clinic.pk"
    owner_a_pass = "ClinicOwner#2026"

    with patch("app.services.auth_service.get_email_provider", return_value=mock_email):
        # 1. Signup -> unverified restricted cookie -> blocked (403) on business onboarding -> OTP verify -> full cookie
        reg_a = await async_client.post(
            "/api/v1/auth/register",
            json={
                "email": owner_a_email,
                "password": owner_a_pass,
                "full_name": "Dr. Ayesha Khan",
            },
        )
        assert reg_a.status_code == 201, reg_a.text
        assert reg_a.json()["requires_verification"] is True
        async_client.cookies.clear()
        restricted_cookie = reg_a.cookies[settings.SESSION_COOKIE_NAME]

        blocked_onboard = await async_client.post(
            "/api/v1/businesses",
            json={"name": "Blocked Before Verify"},
            headers=_csrf_headers(restricted_cookie),
        )
        assert blocked_onboard.status_code == 403

        otp_match = re.search(r"\b(\d{6})\b", mock_email.sent_messages[-1].text_body)
        assert otp_match is not None
        verify_res = await async_client.post(
            "/api/v1/auth/verify-email",
            json={"code": otp_match.group(1)},
            headers=_csrf_headers(restricted_cookie),
        )
        assert verify_res.status_code == 200, verify_res.text
        assert verify_res.json()["verified"] is True
        owner_a_token = verify_res.cookies[settings.SESSION_COOKIE_NAME]
        async_client.cookies.clear()

    # 2. Business Onboarding + Separate Notification Email + Pakistani Mobile SMS Validation
    biz_res = await async_client.post(
        "/api/v1/businesses",
        json={
            "name": "Lahore Care Dental Clinic",
            "slug": f"lahore-care-{uuid.uuid4().hex[:6]}",
        },
        headers={"Authorization": f"Bearer {owner_a_token}"},
    )
    assert biz_res.status_code == 201, biz_res.text
    biz_a = biz_res.json()
    biz_a_id = uuid.UUID(biz_a["id"])

    widget_cfg = await async_client.get(
        "/api/v1/businesses/current/widget",
        headers={"Authorization": f"Bearer {owner_a_token}"},
    )
    assert widget_cfg.status_code == 200
    widget_id = uuid.UUID(widget_cfg.json()["public_widget_id"])

    # Invalid landline phone rejected cleanly
    bad_sms = await async_client.patch(
        "/api/v1/notifications/preferences",
        json={"sms_phone_number": "02135551234"},
        headers={"Authorization": f"Bearer {owner_a_token}"},
    )
    assert bad_sms.status_code == 422

    # Valid alternative notification email + verification token + Pakistani SMS mobile
    mock_email.clear()
    notif_email = f"alerts_{uuid.uuid4().hex[:6]}@clinic.pk"
    with patch("app.services.business_service.get_email_provider", return_value=mock_email):
        upd_notif = await async_client.patch(
            "/api/v1/businesses/current/notification-settings",
            json={"notification_email": notif_email},
            headers={"Authorization": f"Bearer {owner_a_token}"},
        )
        assert upd_notif.status_code == 200
        assert upd_notif.json()["notification_email_verified"] is False

        send_ver = await async_client.post(
            "/api/v1/businesses/current/notification-email/send-verification",
            headers={"Authorization": f"Bearer {owner_a_token}"},
        )
        assert send_ver.status_code == 200
        notif_tok_match = re.search(
            r"notification_verify_token=([A-Za-z0-9_-]+)",
            mock_email.sent_messages[-1].text_body,
        )
        assert notif_tok_match is not None

        ver_notif = await async_client.post(
            "/api/v1/businesses/current/notification-email/verify",
            json={"token": notif_tok_match.group(1)},
            headers={"Authorization": f"Bearer {owner_a_token}"},
        )
        assert ver_notif.status_code == 200
        assert ver_notif.json()["notification_email_verified"] is True

    pref_ok = await async_client.patch(
        "/api/v1/notifications/preferences",
        json={
            "sms_phone_number": "03017654321",
            "in_app_enabled": True,
            "email_enabled": True,
        },
        headers={"Authorization": f"Bearer {owner_a_token}"},
    )
    assert pref_ok.status_code == 200
    assert pref_ok.json()["sms_phone_number"] == "+923017654321"

    # 3. Agent Configuration + English/Urdu FAQ + Document Upload/Processing + Search
    cfg_res = await async_client.patch(
        "/api/v1/agents/config",
        json={
            "chat_enabled": True,
            "lead_enabled": True,
            "voice_enabled": True,
            "tone": "friendly",
            "language_priority": ["en", "ur"],
            "greeting": "Welcome to Lahore Care Dental Clinic!",
        },
        headers={"Authorization": f"Bearer {owner_a_token}"},
    )
    assert cfg_res.status_code == 200, cfg_res.text

    faq_en = await async_client.post(
        "/api/v1/knowledge",
        json={
            "question": "What are your dental consultation charges?",
            "answer": "Initial dental consultation fee is PKR 2,000.",
            "language": "en",
            "tags": ["fees", "dental"],
        },
        headers={"Authorization": f"Bearer {owner_a_token}"},
    )
    assert faq_en.status_code == 201

    faq_ur = await async_client.post(
        "/api/v1/knowledge",
        json={
            "question": "آپ کے کلینک کے اوقات کیا ہیں؟",
            "answer": "ہمارا کلینک پیر سے ہفتہ صبح 9 بجے سے شام 6 بجے تک کھلا رہتا ہے۔",
            "language": "ur",
            "tags": ["hours"],
        },
        headers={"Authorization": f"Bearer {owner_a_token}"},
    )
    assert faq_ur.status_code == 201

    fake_arq = AsyncMock()
    fake_arq.enqueue_job = AsyncMock(return_value=None)
    monkeypatch.setattr(app.state, "arq_pool", fake_arq, raising=False)
    docx_buf = io.BytesIO()
    doc = docx.Document()
    doc.add_heading("Dental Services Guide", level=1)
    doc.add_paragraph("Teeth whitening session takes 45 minutes and costs PKR 15,000.")
    doc.save(docx_buf)

    upload_res = await async_client.post(
        "/api/v1/knowledge/files",
        files={
            "file": (
                "clinic_guide.docx",
                docx_buf.getvalue(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
        headers={"Authorization": f"Bearer {owner_a_token}"},
    )
    assert upload_res.status_code == 202, upload_res.text
    file_id = uuid.UUID(upload_res.json()["id"])

    doc_proc = DocumentProcessingService()
    proc_result = await doc_proc.process_file(file_id)
    assert proc_result.status.value in ("ready", "already_ready")

    # Simulate KB failure notification cleanly
    async with async_session_factory() as db:
        await notification_service.record_event_in_tx(
            db,
            business_id=biz_a_id,
            event_type=NotificationEventType.KNOWLEDGE_FILE_FAILED.value,
            title="Document processing failed",
            message="brochure.pdf could not be processed.",
            severity="error",
            idempotency_key=f"e2e_kb_fail_{file_id}",
        )
        await db.commit()

    kb_search = await async_client.post(
        "/api/v1/knowledge/search",
        json={"query": "teeth whitening cost", "top_k": 3},
        headers={"Authorization": f"Bearer {owner_a_token}"},
    )
    assert kb_search.status_code == 200
    assert len(kb_search.json()["results"]) >= 1

    # 4. Public Shareable Chat Link (EN + UR + disallowed Origin rejection)
    hosted_res = await async_client.post(
        HOSTED_SESSION_PATH,
        json={"public_widget_id": str(widget_id), "origin": "http://localhost:3000"},
        headers=_sign_internal_headers(widget_id),
    )
    assert hosted_res.status_code == 200, hosted_res.text
    widget_jwt = hosted_res.json()["token"]

    assert (
        await async_client.post(
            "/api/v1/chat/messages",
            json={"message": "Forbidden origin", "request_id": str(uuid.uuid4())},
            headers={"Origin": "https://evil.example.com", "X-Widget-Token": widget_jwt},
        )
    ).status_code == 403

    with patch(
        "app.orchestrator.service.AIOrchestrator.handle_turn",
        side_effect=[
            AgentTurnOutput(
                response="Our initial dental consultation fee is PKR 2,000.",
                language=LanguageCode.EN,
                intent=IntentType.FAQ,
                agent=AgentType.CHAT,
            ),
            AgentTurnOutput(
                response="جی ہاں، ہم پیر سے ہفتہ صبح 9 سے شام 6 بجے تک کھلے رہتے ہیں۔",
                language=LanguageCode.UR,
                intent=IntentType.FAQ,
                agent=AgentType.CHAT,
            ),
        ],
    ):
        en_chat = await async_client.post(
            "/api/v1/chat/messages",
            json={"message": "What is the consultation fee?", "request_id": str(uuid.uuid4())},
            headers={"Origin": "http://localhost:3000", "X-Widget-Token": widget_jwt},
        )
        assert en_chat.status_code == 200, en_chat.text
        web_conv_id = uuid.UUID(en_chat.json()["conversation_id"])

        ur_chat = await async_client.post(
            "/api/v1/chat/messages",
            json={
                "conversation_id": str(web_conv_id),
                "message": "کلینک کے اوقات کیا ہیں؟",
                "request_id": str(uuid.uuid4()),
            },
            headers={"Origin": "http://localhost:3000", "X-Widget-Token": widget_jwt},
        )
        assert ur_chat.status_code == 200, ur_chat.text

    # 5. Qualified Hot Lead + Formula-Safe CSV Export + In-App Notifications
    async with async_session_factory() as db:
        lead = Lead(
            business_id=biz_a_id,
            conversation_id=web_conv_id,
            name="=CMD|'/C calc'!A0",
            contact="+923001112233",
            need="Dental Consultation Package",
            score=LeadScore.HOT.value,
            status=LeadStatus.NEW.value,
        )
        db.add(lead)
        await db.flush()
        lead_id = lead.id
        await notification_service.record_event_in_tx(
            db,
            business_id=biz_a_id,
            event_type=NotificationEventType.HOT_LEAD.value,
            title="New Hot Lead Captured",
            message="Interested in Dental Consultation Package",
            severity="warning",
            idempotency_key=f"e2e_hot_lead_{lead_id}",
        )
        await db.commit()

    lead_patch = await async_client.patch(
        f"/api/v1/leads/{lead_id}",
        json={"status": "contacted"},
        headers={"Authorization": f"Bearer {owner_a_token}"},
    )
    assert lead_patch.status_code == 200
    assert lead_patch.json()["status"] == "contacted"

    csv_res = await async_client.get(
        "/api/v1/leads/export",
        headers={"Authorization": f"Bearer {owner_a_token}"},
    )
    assert csv_res.status_code == 200
    assert "'=CMD|'/C calc'!A0" in csv_res.text

    # 6. Appointment Booking + Status Transitions + Overlap Guard (No Google Calendar required)
    operating_hours = {
        day: (
            {"is_open": True, "intervals": [{"open": "09:00", "close": "17:00"}]}
            if day in ("monday", "tuesday", "wednesday", "thursday", "friday")
            else {"is_open": False, "intervals": []}
        )
        for day in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
    }
    booking_cfg_res = await async_client.patch(
        "/api/v1/businesses/current/booking-settings",
        json={
            "timezone": "Asia/Karachi",
            "operating_hours": operating_hours,
            "default_appointment_duration_minutes": 30,
        },
        headers={"Authorization": f"Bearer {owner_a_token}"},
    )
    assert booking_cfg_res.status_code == 200, booking_cfg_res.text

    slot_start = _next_karachi_weekday_10am_utc()
    avail_res = await async_client.get(
        "/api/v1/appointments/availability",
        params={"date": slot_start.astimezone(KARACHI_TZ).date().isoformat()},
        headers={"Authorization": f"Bearer {owner_a_token}"},
    )
    assert avail_res.status_code == 200
    assert len(avail_res.json()["slots"]) > 0

    appt_create = await async_client.post(
        "/api/v1/appointments",
        json={
            "customer_name": "Bilal Ahmed",
            "customer_phone": "+923009998877",
            "service": "Dental Consultation",
            "scheduled_at": slot_start.isoformat(),
            "duration_minutes": 30,
            "status": "pending",
        },
        headers={"Authorization": f"Bearer {owner_a_token}"},
    )
    assert appt_create.status_code == 201, appt_create.text
    appt_id = uuid.UUID(appt_create.json()["id"])

    async with async_session_factory() as db:
        await db.execute(
            update(Appointment)
            .where(Appointment.id == appt_id)
            .values(conversation_id=web_conv_id)
        )
        await db.commit()

    # Overlapping slot conflict -> 409
    overlap = await async_client.post(
        "/api/v1/appointments",
        json={
            "customer_name": "Sara Khan",
            "customer_phone": "+923009990000",
            "service": "Dental Consultation",
            "scheduled_at": slot_start.isoformat(),
            "duration_minutes": 30,
        },
        headers={"Authorization": f"Bearer {owner_a_token}"},
    )
    assert overlap.status_code == 409

    # Valid transition pending -> confirmed -> completed; completed -> cancelled blocked (422)
    assert (
        await async_client.patch(
            f"/api/v1/appointments/{appt_id}",
            json={"status": "confirmed"},
            headers={"Authorization": f"Bearer {owner_a_token}"},
        )
    ).status_code == 200
    assert (
        await async_client.patch(
            f"/api/v1/appointments/{appt_id}",
            json={"status": "completed"},
            headers={"Authorization": f"Bearer {owner_a_token}"},
        )
    ).status_code == 200
    assert (
        await async_client.post(
            f"/api/v1/appointments/{appt_id}/cancel",
            headers={"Authorization": f"Bearer {owner_a_token}"},
        )
    ).status_code == 422

    # 7. Notifications Unread Count + Read State
    notif_list = await async_client.get(
        "/api/v1/notifications",
        headers={"Authorization": f"Bearer {owner_a_token}"},
    )
    assert notif_list.status_code == 200
    assert notif_list.json()["total"] >= 2

    unread_res = await async_client.get(
        "/api/v1/notifications/unread-count",
        headers={"Authorization": f"Bearer {owner_a_token}"},
    )
    assert unread_res.status_code == 200
    assert unread_res.json()["unread_count"] >= 2

    read_all = await async_client.post(
        "/api/v1/notifications/read-all",
        headers={"Authorization": f"Bearer {owner_a_token}"},
    )
    assert read_all.status_code == 200

    # 8. Conversation History + Global Search + Dashboard + Analytics
    conv_detail = await async_client.get(
        f"/api/v1/conversations/{web_conv_id}",
        headers={"Authorization": f"Bearer {owner_a_token}"},
    )
    assert conv_detail.status_code == 200
    cdata = conv_detail.json()
    assert cdata["linked_lead"]["id"] == str(lead_id)
    assert len(cdata["linked_appointments"]) == 1

    conv_msgs = await async_client.get(
        f"/api/v1/conversations/{web_conv_id}/messages",
        headers={"Authorization": f"Bearer {owner_a_token}"},
    )
    assert conv_msgs.status_code == 200
    assert conv_msgs.json()["total"] == 4

    search_res = await async_client.get(
        "/api/v1/search",
        params={"q": "Dental Consultation"},
        headers={"Authorization": f"Bearer {owner_a_token}"},
    )
    assert search_res.status_code == 200
    sdata = search_res.json()
    assert len(sdata["leads"]) >= 1
    assert len(sdata["appointments"]) >= 1
    assert len(sdata["knowledge"]) >= 1

    dash_res = await async_client.get(
        "/api/v1/dashboard/summary",
        headers={"Authorization": f"Bearer {owner_a_token}"},
    )
    assert dash_res.status_code == 200
    assert dash_res.json()["overview"]["total_conversations"] >= 1
    assert dash_res.json()["overview"]["total_leads"] >= 1

    today_karachi = datetime.now(KARACHI_TZ).date()
    an_summary = await async_client.get(
        "/api/v1/analytics/summary",
        params={
            "date_from": (today_karachi - timedelta(days=6)).isoformat(),
            "date_to": today_karachi.isoformat(),
        },
        headers={"Authorization": f"Bearer {owner_a_token}"},
    )
    assert an_summary.status_code == 200
    assert an_summary.json()["totals"]["chats"] >= 1
    assert an_summary.json()["totals"]["leads"] >= 1
    assert an_summary.json()["totals"]["bookings"] >= 1

    # 9. Mock Voice Session + Mock WhatsApp Lifecycle (International Customer E.164 Allowed)
    voice_res = await async_client.post(
        "/api/v1/voice/session",
        json={"language": "ur"},
        headers={"Authorization": f"Bearer {owner_a_token}"},
    )
    assert voice_res.status_code == 201
    assert voice_res.json()["stt_provider"] == "mock"

    phone_id = f"pn_e2e_{uuid.uuid4().hex[:10]}"
    wa_conn = await async_client.post(
        "/api/v1/integrations/whatsapp/connect",
        json={
            "phone_number_id": phone_id,
            "waba_id": f"waba_{uuid.uuid4().hex[:8]}",
            "access_token": "mock_e2e_wa_token_value",
            "display_phone_number": "+92 300 1234567",
        },
        headers={"Authorization": f"Bearer {owner_a_token}"},
    )
    assert wa_conn.status_code == 200
    assert wa_conn.json()["connected"] is True

    wa_payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "waba_entry",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {"phone_number_id": phone_id},
                            "messages": [
                                {
                                    "from": "447911123456",
                                    "id": f"wamid.e2e.{uuid.uuid4().hex[:10]}",
                                    "timestamp": str(int(time.time())),
                                    "type": "text",
                                    "text": {"body": "Hello from UK WhatsApp customer"},
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }
    raw_wa_bytes = json.dumps(wa_payload).encode("utf-8")
    wa_hook = await async_client.post(
        "/api/v1/webhooks/whatsapp",
        content=raw_wa_bytes,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": _sign_whatsapp_webhook(raw_wa_bytes, wa_app_secret),
        },
    )
    assert wa_hook.status_code == 200

    wa_disc = await async_client.post(
        "/api/v1/integrations/whatsapp/disconnect",
        headers={"Authorization": f"Bearer {owner_a_token}"},
    )
    assert wa_disc.status_code == 200
    assert wa_disc.json()["connected"] is False

    # 10. Multi-Tenant Isolation Against Business B
    owner_b_email = f"qa_owner_b_{uuid.uuid4().hex[:8]}@bakery.pk"
    with patch("app.services.auth_service.get_email_provider", return_value=mock_email):
        reg_b = await async_client.post(
            "/api/v1/auth/register",
            json={"email": owner_b_email, "password": "BakeryOwner#2026", "full_name": "Owner B"},
        )
        assert reg_b.status_code == 201
        cookie_b = reg_b.cookies[settings.SESSION_COOKIE_NAME]
        async_client.cookies.clear()
        otp_b = re.search(r"\b(\d{6})\b", mock_email.sent_messages[-1].text_body)
        assert otp_b is not None
        ver_b = await async_client.post(
            "/api/v1/auth/verify-email",
            json={"code": otp_b.group(1)},
            headers=_csrf_headers(cookie_b),
        )
        owner_b_token = ver_b.cookies[settings.SESSION_COOKIE_NAME]
        async_client.cookies.clear()

    biz_b = await async_client.post(
        "/api/v1/businesses",
        json={
            "name": "Karachi Sweet Bakery",
            "slug": f"karachi-bakery-{uuid.uuid4().hex[:6]}",
        },
        headers={"Authorization": f"Bearer {owner_b_token}"},
    )
    assert biz_b.status_code == 201

    # Owner B gets 404 on Business A's resources and empty search for Business A data
    assert (
        await async_client.get(
            f"/api/v1/conversations/{web_conv_id}",
            headers={"Authorization": f"Bearer {owner_b_token}"},
        )
    ).status_code == 404
    assert (
        await async_client.get(
            f"/api/v1/leads/{lead_id}",
            headers={"Authorization": f"Bearer {owner_b_token}"},
        )
    ).status_code == 404
    assert (
        await async_client.get(
            f"/api/v1/appointments/{appt_id}",
            headers={"Authorization": f"Bearer {owner_b_token}"},
        )
    ).status_code == 404
    b_search = await async_client.get(
        "/api/v1/search",
        params={"q": "Dental Consultation"},
        headers={"Authorization": f"Bearer {owner_b_token}"},
    )
    assert b_search.status_code == 200
    assert b_search.json()["total"] == 0

    # 11. Forgot Password & Reset Revokes Existing Sessions and Allows Login With New Password
    mock_email.clear()
    new_owner_a_pass = "ClinicOwnerNew#2026"
    with patch("app.services.auth_service.get_email_provider", return_value=mock_email):
        fp = await async_client.post(
            "/api/v1/auth/forgot-password",
            json={"email": owner_a_email},
        )
        assert fp.status_code == 200

    tok_match = re.search(
        r"reset-password\?token=([A-Za-z0-9_\-]+)",
        mock_email.sent_messages[-1].text_body,
    )
    assert tok_match is not None
    reset_res = await async_client.post(
        "/api/v1/auth/reset-password",
        json={
            "token": tok_match.group(1),
            "new_password": new_owner_a_pass,
            "confirm_password": new_owner_a_pass,
        },
    )
    assert reset_res.status_code == 200

    # Previous Owner A session must be immediately invalidated (401)
    assert (
        await async_client.get(
            "/api/v1/dashboard/summary",
            headers={"Authorization": f"Bearer {owner_a_token}"},
        )
    ).status_code == 401

    # Logging in with new password restores verified workspace access
    relogin = await async_client.post(
        "/api/v1/auth/login",
        json={"email": owner_a_email, "password": new_owner_a_pass},
    )
    assert relogin.status_code == 200
    assert relogin.json()["user"]["verified"] is True
    assert relogin.json()["requires_verification"] is False
    fresh_token = relogin.cookies[settings.SESSION_COOKIE_NAME]
    async_client.cookies.clear()
    assert (
        await async_client.get(
            "/api/v1/dashboard/summary",
            headers={"Authorization": f"Bearer {fresh_token}"},
        )
    ).status_code == 200
