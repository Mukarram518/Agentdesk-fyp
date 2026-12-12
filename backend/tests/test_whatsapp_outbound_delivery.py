"""Focused tests for Phase 11 Stage 5: Reliable Outbound WhatsApp Delivery."""

import asyncio
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import logging
import os
from typing import Any, List, Optional
import uuid

from arq.worker import Retry
import httpx
from httpx import AsyncClient
import pytest

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.core.encryption import encrypt_secret
from app.core.whatsapp_security import WHATSAPP_SIGNATURE_HEADER
from app.models import (
    Conversation,
    ConversationChannel,
    Message,
    MessageDeliveryStatus,
    MessageRole,
    WebhookEventStatus,
)
from app.orchestrator.language import LanguageCode
from app.orchestrator.schemas import AgentTurnOutput, AgentType, IntentType
from app.orchestrator.service import AIOrchestrator
from app.providers.messaging.base import (
    MessagingAuthenticationError,
    MessagingPermissionError,
    MessagingRateLimitError,
    MessagingResponseError,
    MessagingTimeoutError,
    MessagingUnavailableError,
)
from app.providers.messaging.whatsapp_provider import MetaWhatsAppProvider
from app.repositories import (
    business_repository,
    conversation_repository,
    message_repository,
    webhook_event_repository,
    whatsapp_integration_repository,
)
from app.services.whatsapp_outbound_service import (
    WHATSAPP_OUTBOUND_TASK_NAME,
    WhatsAppOutboundService,
    WhatsAppOutboundStatus,
    build_whatsapp_outbound_job_id,
)
from app.worker.tasks import (
    MAX_JOB_TRIES,
    process_whatsapp_inbound_event,
    recover_pending_whatsapp_outbound_messages,
    send_whatsapp_outbound_message,
)

settings = get_settings()


class _FakeHeldLock:
    """In-memory lock stand-in for deterministic outbound worker tests."""

    def __init__(self, key: str) -> None:
        self.key = key

    async def acquire(self, raise_on_failure: bool = True) -> bool:
        return True

    async def assert_held_async(self) -> None:
        return None

    async def release(self) -> None:
        return None


def _new_enc_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")


def _sign_payload(raw_bytes: bytes, app_secret: str) -> str:
    digest = hmac.new(app_secret.encode("utf-8"), raw_bytes, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


async def _cleanup(business_ids: List[uuid.UUID], event_ids: List[str] | None = None) -> None:
    async with async_session_factory() as db:
        for ext_id in event_ids or []:
            ev = await webhook_event_repository.get_by_provider_event_id(
                db, provider="whatsapp", external_event_id=ext_id
            )
            if ev is not None:
                await db.delete(ev)
        for bid in business_ids:
            biz = await business_repository.get_by_id(db, bid)
            if biz is not None:
                await db.delete(biz)
        await db.commit()


# ---------------------------------------------------------------------------
# 1. Successful Send, Tenant-Bound Decryption, Deterministic Enqueue & Duplicate Guard
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_outbound_e2e_enqueue_from_inbound_decryption_send_and_duplicate_guard(
    monkeypatch,
    caplog,
):
    enc_key = _new_enc_key()
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", enc_key)

    phone_id = f"pn_{uuid.uuid4().hex[:12]}"
    inbound_wamid = f"wamid.in.{uuid.uuid4().hex}"
    outbound_wamid = f"wamid.out.{uuid.uuid4().hex}"
    secret_token = "EAAG_secret_tenant_outbound_token_never_log"
    reply_text = "Our clinic is open Monday to Saturday from 9:00 AM to 6:00 PM."

    captured_requests: List[dict[str, Any]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(
            {
                "url": str(request.url),
                "auth": request.headers.get("Authorization"),
                "json": json.loads(request.content.decode("utf-8")),
            }
        )
        return httpx.Response(
            200,
            json={
                "messaging_product": "whatsapp",
                "contacts": [{"input": "923001234567", "wa_id": "923001234567"}],
                "messages": [{"id": outbound_wamid}],
            },
        )

    meta_provider = MetaWhatsAppProvider(
        api_version="v27.0",
        encryption_key=enc_key,
        transport=httpx.MockTransport(_handler),
    )

    enqueued_outbound: list[tuple[str, tuple, Optional[str]]] = []

    class _FakeArqPool:
        async def enqueue_job(self, func_name: str, *args, _job_id: Optional[str] = None, **kwargs):
            enqueued_outbound.append((func_name, args, _job_id))
            return _job_id

    biz_id: Optional[uuid.UUID] = None
    event_id: Optional[uuid.UUID] = None
    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db, name="Outbound Clinic", slug=f"out-clinic-{uuid.uuid4().hex[:8]}"
        )
        await whatsapp_integration_repository.upsert_for_business(
            db,
            business_id=biz.id,
            phone_number_id=phone_id,
            access_token=secret_token,
            encryption_key=enc_key,
        )
        ev, _ = await webhook_event_repository.record_if_new(
            db,
            provider="whatsapp",
            external_event_id=inbound_wamid,
            event_type="inbound_message",
            business_id=biz.id,
            status=WebhookEventStatus.RECEIVED.value,
        )
        conv = await conversation_repository.create_conversation(
            db,
            business_id=biz.id,
            channel=ConversationChannel.WHATSAPP.value,
            external_contact_id="+923001234567",
        )
        await message_repository.create_whatsapp_message_idempotent(
            db,
            conversation_id=conv.id,
            business_id=biz.id,
            role=MessageRole.USER.value,
            content="What are your timings?",
            external_message_id=inbound_wamid,
        )
        await db.commit()
        biz_id = biz.id
        event_id = ev.id

    async def _fake_turn(self, db, turn_input, **kwargs):
        return AgentTurnOutput(
            agent=AgentType.CHAT,
            intent=IntentType.FAQ,
            language=LanguageCode.EN,
            response=reply_text,
        )

    monkeypatch.setattr(AIOrchestrator, "handle_turn", _fake_turn)

    try:
        # Step A: Inbound worker stages pending reply and enqueues deterministic outbound job
        in_res = await process_whatsapp_inbound_event(
            {
                "session_factory": async_session_factory,
                "lock_factory": lambda key: _FakeHeldLock(key),
                "arq_pool": _FakeArqPool(),
            },
            str(biz_id),
            str(event_id),
        )
        assert in_res["status"] == "processed"
        outbound_msg_id = uuid.UUID(in_res["outbound_message_id"])

        assert len(enqueued_outbound) == 1
        fn, (arg_biz, arg_msg), job_id = enqueued_outbound[0]
        assert fn == WHATSAPP_OUTBOUND_TASK_NAME
        assert arg_biz == str(biz_id)
        assert arg_msg == str(outbound_msg_id)
        assert job_id is not None and job_id.startswith(f"wa_outbound:{outbound_msg_id}")

        # Step B: Outbound worker decrypts tenant token, sends via MetaWhatsAppProvider, persists wamid
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="agentdesk"):
            out_res = await send_whatsapp_outbound_message(
                {
                    "session_factory": async_session_factory,
                    "messaging_provider": meta_provider,
                    "lock_factory": lambda key: _FakeHeldLock(key),
                },
                str(biz_id),
                str(outbound_msg_id),
            )

        assert out_res["status"] == WhatsAppOutboundStatus.SENT.value
        assert out_res["external_message_id"] == outbound_wamid
        assert len(captured_requests) == 1
        req = captured_requests[0]
        assert req["url"] == f"https://graph.facebook.com/v27.0/{phone_id}/messages"
        assert req["auth"] == f"Bearer {secret_token}"
        assert req["json"]["to"] == "923001234567"
        assert req["json"]["text"]["body"] == reply_text
        assert req["json"]["context"] == {"message_id": inbound_wamid}
        assert secret_token not in caplog.text

        async with async_session_factory() as db:
            saved_msg = await message_repository.get_by_id(
                db, outbound_msg_id, business_id=biz_id
            )
            assert saved_msg is not None
            assert saved_msg.delivery_status == MessageDeliveryStatus.SENT.value
            assert saved_msg.external_message_id == outbound_wamid

        # Step C: Duplicate worker execution must NEVER send a second time
        dup_out = await send_whatsapp_outbound_message(
            {
                "session_factory": async_session_factory,
                "messaging_provider": meta_provider,
                "lock_factory": lambda key: _FakeHeldLock(key),
            },
            str(biz_id),
            str(outbound_msg_id),
        )
        assert dup_out["status"] == WhatsAppOutboundStatus.ALREADY_SENT.value
        assert len(captured_requests) == 1
    finally:
        await _cleanup(
            business_ids=[biz_id] if biz_id is not None else [],
            event_ids=[inbound_wamid],
        )


@pytest.mark.asyncio
async def test_outbound_enforces_tenant_isolation_and_rejects_cross_tenant_token(
    monkeypatch,
):
    enc_key = _new_enc_key()
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", enc_key)

    send_calls = 0

    def _forbidden_handler(request: httpx.Request) -> httpx.Response:
        nonlocal send_calls
        send_calls += 1
        return httpx.Response(200, json={"messages": [{"id": "wamid.never"}]})

    meta_provider = MetaWhatsAppProvider(
        api_version="v27.0",
        encryption_key=enc_key,
        transport=httpx.MockTransport(_forbidden_handler),
    )

    biz_a_id: Optional[uuid.UUID] = None
    biz_b_id: Optional[uuid.UUID] = None
    async with async_session_factory() as db:
        biz_a = await business_repository.create_business(
            db, name="Tenant A Out", slug=f"ta-out-{uuid.uuid4().hex[:8]}"
        )
        biz_b = await business_repository.create_business(
            db, name="Tenant B Out", slug=f"tb-out-{uuid.uuid4().hex[:8]}"
        )
        conv_a = await conversation_repository.create_conversation(
            db,
            business_id=biz_a.id,
            channel=ConversationChannel.WHATSAPP.value,
            external_contact_id="+923001112233",
        )
        msg_a = await message_repository.create_message(
            db,
            conversation_id=conv_a.id,
            business_id=biz_a.id,
            role=MessageRole.ASSISTANT.value,
            content="Tenant A reply",
            delivery_status=MessageDeliveryStatus.PENDING.value,
        )
        # Bind a token ciphertext bound to Tenant B onto Tenant A integration directly
        integ_a = await whatsapp_integration_repository.upsert_for_business(
            db,
            business_id=biz_a.id,
            phone_number_id=f"pn_{uuid.uuid4().hex[:12]}",
            access_token="EAAG_valid_initially",
            encryption_key=enc_key,
        )
        integ_a.encrypted_access_token = encrypt_secret(
            "EAAG_encrypted_for_wrong_tenant_b",
            business_id=biz_b.id,
            encryption_key=enc_key,
        )
        await db.commit()
        biz_a_id = biz_a.id
        biz_b_id = biz_b.id
        msg_a_id = msg_a.id

    try:
        # 1. Cross-tenant worker invocation cannot see Tenant A's message
        wrong_tenant = await send_whatsapp_outbound_message(
            {
                "session_factory": async_session_factory,
                "messaging_provider": meta_provider,
                "lock_factory": lambda key: _FakeHeldLock(key),
            },
            str(biz_b_id),
            str(msg_a_id),
        )
        assert wrong_tenant["status"] == WhatsAppOutboundStatus.NOT_FOUND.value
        assert send_calls == 0

        # 2. Cross-tenant ciphertext fails decryption cleanly -> marked failed, zero HTTP calls
        bad_token_res = await send_whatsapp_outbound_message(
            {
                "session_factory": async_session_factory,
                "messaging_provider": meta_provider,
                "lock_factory": lambda key: _FakeHeldLock(key),
            },
            str(biz_a_id),
            str(msg_a_id),
        )
        assert bad_token_res["status"] == WhatsAppOutboundStatus.FAILED_PERMANENT.value
        assert send_calls == 0
        async with async_session_factory() as db:
            refreshed = await message_repository.get_by_id(db, msg_a_id, business_id=biz_a_id)
            assert refreshed is not None
            assert refreshed.delivery_status == MessageDeliveryStatus.FAILED.value
    finally:
        await _cleanup(
            business_ids=[bid for bid in (biz_a_id, biz_b_id) if bid is not None]
        )


# ---------------------------------------------------------------------------
# 2. Safe Pre-Submission Retries, Retry-After, and Permanent Rejections
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_outbound_pre_submission_retries_respect_retry_after_and_revert_to_pending(
    monkeypatch,
):
    enc_key = _new_enc_key()
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", enc_key)

    attempts = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ConnectTimeout("TCP connect timed out", request=request)
        if attempts == 2:
            raise httpx.ConnectError("Connection refused", request=request)
        if attempts == 3:
            return httpx.Response(
                429,
                headers={"Retry-After": "17"},
                json={"error": {"code": 130429, "type": "OAuthException"}},
            )
        return httpx.Response(200, json={"messages": [{"id": "wamid.recovered.after.retries"}]})

    meta_provider = MetaWhatsAppProvider(
        api_version="v27.0",
        encryption_key=enc_key,
        transport=httpx.MockTransport(_handler),
    )

    biz_id: Optional[uuid.UUID] = None
    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db, name="PreSubmit Retry", slug=f"presub-{uuid.uuid4().hex[:8]}"
        )
        await whatsapp_integration_repository.upsert_for_business(
            db,
            business_id=biz.id,
            phone_number_id=f"pn_{uuid.uuid4().hex[:12]}",
            access_token="EAAG_retry_token",
            encryption_key=enc_key,
        )
        conv = await conversation_repository.create_conversation(
            db,
            business_id=biz.id,
            channel=ConversationChannel.WHATSAPP.value,
            external_contact_id="+923001234567",
        )
        msg = await message_repository.create_message(
            db,
            conversation_id=conv.id,
            business_id=biz.id,
            role=MessageRole.ASSISTANT.value,
            content="Please reply to confirm.",
            delivery_status=MessageDeliveryStatus.PENDING.value,
        )
        await db.commit()
        biz_id = biz.id
        msg_id = msg.id

    try:
        # Try 1 (ConnectTimeout) -> reverted to pending + ARQ Retry
        with pytest.raises(Retry):
            await send_whatsapp_outbound_message(
                {
                    "session_factory": async_session_factory,
                    "messaging_provider": meta_provider,
                    "lock_factory": lambda key: _FakeHeldLock(key),
                    "job_try": 1,
                },
                str(biz_id),
                str(msg_id),
            )
        async with async_session_factory() as db:
            m = await message_repository.get_by_id(db, msg_id, business_id=biz_id)
            assert m is not None and m.delivery_status == MessageDeliveryStatus.PENDING.value

        # Try 2 (ConnectError) -> reverted to pending + ARQ Retry
        with pytest.raises(Retry):
            await send_whatsapp_outbound_message(
                {
                    "session_factory": async_session_factory,
                    "messaging_provider": meta_provider,
                    "lock_factory": lambda key: _FakeHeldLock(key),
                    "job_try": 1,
                },
                str(biz_id),
                str(msg_id),
            )

        # Try 3 (HTTP 429 Retry-After: 17) -> Retry defer >= 17s (17000ms)
        with pytest.raises(Retry) as exc_info:
            await send_whatsapp_outbound_message(
                {
                    "session_factory": async_session_factory,
                    "messaging_provider": meta_provider,
                    "lock_factory": lambda key: _FakeHeldLock(key),
                    "job_try": 1,
                },
                str(biz_id),
                str(msg_id),
            )
        assert exc_info.value.defer_score == 17000

        # Try 4 -> succeeds cleanly and persists wamid
        ok = await send_whatsapp_outbound_message(
            {
                "session_factory": async_session_factory,
                "messaging_provider": meta_provider,
                "lock_factory": lambda key: _FakeHeldLock(key),
                "job_try": 2,
            },
            str(biz_id),
            str(msg_id),
        )
        assert ok["status"] == WhatsAppOutboundStatus.SENT.value
        assert ok["external_message_id"] == "wamid.recovered.after.retries"
    finally:
        await _cleanup(business_ids=[biz_id] if biz_id is not None else [])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case_name,status_code,body_json",
    [
        ("auth_401", 401, {"error": {"code": 190, "type": "OAuthException"}}),
        ("perm_403", 403, {"error": {"code": 131030, "type": "OAuthException"}}),
        ("rejected_400", 400, {"error": {"code": 131026, "type": "OAuthException"}}),
    ],
)
async def test_outbound_permanent_provider_rejections_mark_failed_without_retry(
    monkeypatch,
    case_name: str,
    status_code: int,
    body_json: dict[str, Any],
):
    enc_key = _new_enc_key()
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", enc_key)

    send_calls = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal send_calls
        send_calls += 1
        return httpx.Response(status_code, json=body_json)

    meta_provider = MetaWhatsAppProvider(
        api_version="v27.0",
        encryption_key=enc_key,
        transport=httpx.MockTransport(_handler),
    )

    biz_id: Optional[uuid.UUID] = None
    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db, name=f"Perm {case_name}", slug=f"perm-{case_name}-{uuid.uuid4().hex[:8]}"
        )
        await whatsapp_integration_repository.upsert_for_business(
            db,
            business_id=biz.id,
            phone_number_id=f"pn_{uuid.uuid4().hex[:12]}",
            access_token="EAAG_perm_token",
            encryption_key=enc_key,
        )
        conv = await conversation_repository.create_conversation(
            db,
            business_id=biz.id,
            channel=ConversationChannel.WHATSAPP.value,
            external_contact_id="+923001234567",
        )
        msg = await message_repository.create_message(
            db,
            conversation_id=conv.id,
            business_id=biz.id,
            role=MessageRole.ASSISTANT.value,
            content="Rejection test reply",
            delivery_status=MessageDeliveryStatus.PENDING.value,
        )
        await db.commit()
        biz_id = biz.id
        msg_id = msg.id

    try:
        res = await send_whatsapp_outbound_message(
            {
                "session_factory": async_session_factory,
                "messaging_provider": meta_provider,
                "lock_factory": lambda key: _FakeHeldLock(key),
                "job_try": 1,
            },
            str(biz_id),
            str(msg_id),
        )
        assert res["status"] == WhatsAppOutboundStatus.FAILED_PERMANENT.value
        assert send_calls == 1

        async with async_session_factory() as db:
            m = await message_repository.get_by_id(db, msg_id, business_id=biz_id)
            assert m is not None
            assert m.delivery_status == MessageDeliveryStatus.FAILED.value

        # Cron recovery must NOT re-enqueue failed messages
        cron_jobs: list[str] = []

        class _CronPool:
            async def enqueue_job(self, fn, bid, mid, _job_id=None, **kwargs):
                cron_jobs.append(mid)
                return _job_id

        await recover_pending_whatsapp_outbound_messages(
            {
                "session_factory": async_session_factory,
                "arq_pool": _CronPool(),
                "whatsapp_outbound_pending_stale_seconds": 0,
            }
        )
        assert str(msg_id) not in cron_jobs
    finally:
        await _cleanup(business_ids=[biz_id] if biz_id is not None else [])


# ---------------------------------------------------------------------------
# 3. Ambiguous Outcomes & DB Failure After Meta Acceptance (ZERO Blind Resends)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ambiguous_mode",
    [
        "read_timeout",
        "write_timeout",
        "read_error",
        "remote_protocol_error",
        "http_502",
        "malformed_200",
        "unexpected_runtime_error",
    ],
)
async def test_outbound_ambiguous_outcomes_transition_to_ambiguous_and_never_resend(
    monkeypatch,
    ambiguous_mode: str,
):
    enc_key = _new_enc_key()
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", enc_key)

    send_calls = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal send_calls
        send_calls += 1
        if ambiguous_mode == "read_timeout":
            raise httpx.ReadTimeout("Timed out reading Meta response", request=request)
        if ambiguous_mode == "write_timeout":
            raise httpx.WriteTimeout("Timed out writing request", request=request)
        if ambiguous_mode == "read_error":
            raise httpx.ReadError("Socket closed mid-response", request=request)
        if ambiguous_mode == "remote_protocol_error":
            raise httpx.RemoteProtocolError("Protocol error after send", request=request)
        if ambiguous_mode == "http_502":
            return httpx.Response(502, json={"error": {"message": "Bad gateway"}})
        if ambiguous_mode == "malformed_200":
            return httpx.Response(200, json={"unexpected": "missing_messages"})
        raise RuntimeError("Unexpected low-level socket bug")

    meta_provider = MetaWhatsAppProvider(
        api_version="v27.0",
        encryption_key=enc_key,
        transport=httpx.MockTransport(_handler),
    )

    biz_id: Optional[uuid.UUID] = None
    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db,
            name=f"Amb {ambiguous_mode}",
            slug=f"amb-{ambiguous_mode}-{uuid.uuid4().hex[:8]}",
        )
        await whatsapp_integration_repository.upsert_for_business(
            db,
            business_id=biz.id,
            phone_number_id=f"pn_{uuid.uuid4().hex[:12]}",
            access_token="EAAG_amb_token",
            encryption_key=enc_key,
        )
        conv = await conversation_repository.create_conversation(
            db,
            business_id=biz.id,
            channel=ConversationChannel.WHATSAPP.value,
            external_contact_id="+923001234567",
        )
        msg = await message_repository.create_message(
            db,
            conversation_id=conv.id,
            business_id=biz.id,
            role=MessageRole.ASSISTANT.value,
            content="Ambiguous test message",
            delivery_status=MessageDeliveryStatus.PENDING.value,
        )
        await db.commit()
        biz_id = biz.id
        msg_id = msg.id

    try:
        # Ambiguous failure does NOT raise ARQ Retry and marks 'ambiguous'
        res = await send_whatsapp_outbound_message(
            {
                "session_factory": async_session_factory,
                "messaging_provider": meta_provider,
                "lock_factory": lambda key: _FakeHeldLock(key),
                "job_try": 1,
            },
            str(biz_id),
            str(msg_id),
        )
        assert res["status"] == WhatsAppOutboundStatus.AMBIGUOUS.value
        assert send_calls == 1

        async with async_session_factory() as db:
            m = await message_repository.get_by_id(db, msg_id, business_id=biz_id)
            assert m is not None
            assert m.delivery_status == MessageDeliveryStatus.AMBIGUOUS.value

        # Re-running worker or running recovery cron NEVER resends an ambiguous message
        replay = await send_whatsapp_outbound_message(
            {
                "session_factory": async_session_factory,
                "messaging_provider": meta_provider,
                "lock_factory": lambda key: _FakeHeldLock(key),
            },
            str(biz_id),
            str(msg_id),
        )
        assert replay["status"] == WhatsAppOutboundStatus.AMBIGUOUS.value
        assert send_calls == 1
    finally:
        await _cleanup(business_ids=[biz_id] if biz_id is not None else [])


@pytest.mark.asyncio
async def test_outbound_db_failure_after_meta_acceptance_preserves_ambiguous_and_never_resends(
    monkeypatch,
):
    enc_key = _new_enc_key()
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", enc_key)

    send_calls = 0
    accepted_wamid = f"wamid.db_fail.{uuid.uuid4().hex}"

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal send_calls
        send_calls += 1
        return httpx.Response(200, json={"messages": [{"id": accepted_wamid}]})

    meta_provider = MetaWhatsAppProvider(
        api_version="v27.0",
        encryption_key=enc_key,
        transport=httpx.MockTransport(_handler),
    )

    biz_id: Optional[uuid.UUID] = None
    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db, name="PostSend DB Fail", slug=f"psdf-{uuid.uuid4().hex[:8]}"
        )
        await whatsapp_integration_repository.upsert_for_business(
            db,
            business_id=biz.id,
            phone_number_id=f"pn_{uuid.uuid4().hex[:12]}",
            access_token="EAAG_psdf_token",
            encryption_key=enc_key,
        )
        conv = await conversation_repository.create_conversation(
            db,
            business_id=biz.id,
            channel=ConversationChannel.WHATSAPP.value,
            external_contact_id="+923001234567",
        )
        msg = await message_repository.create_message(
            db,
            conversation_id=conv.id,
            business_id=biz.id,
            role=MessageRole.ASSISTANT.value,
            content="Meta accepted me, DB write fails",
            delivery_status=MessageDeliveryStatus.PENDING.value,
        )
        await db.commit()
        biz_id = biz.id
        msg_id = msg.id

    async def _failing_mark_sent(*args, **kwargs):
        raise RuntimeError("Simulated DB connection loss while saving wamid")

    monkeypatch.setattr(message_repository, "mark_outbound_sent", _failing_mark_sent)

    try:
        res = await send_whatsapp_outbound_message(
            {
                "session_factory": async_session_factory,
                "messaging_provider": meta_provider,
                "lock_factory": lambda key: _FakeHeldLock(key),
                "job_try": 1,
            },
            str(biz_id),
            str(msg_id),
        )
        assert res["status"] == WhatsAppOutboundStatus.AMBIGUOUS.value
        assert res["external_message_id"] == accepted_wamid
        assert send_calls == 1

        async with async_session_factory() as db:
            m = await message_repository.get_by_id(db, msg_id, business_id=biz_id)
            assert m is not None
            assert m.delivery_status == MessageDeliveryStatus.AMBIGUOUS.value
            assert m.external_message_id == accepted_wamid

        # Subsequent worker retry must NOT resend
        replay = await send_whatsapp_outbound_message(
            {
                "session_factory": async_session_factory,
                "messaging_provider": meta_provider,
                "lock_factory": lambda key: _FakeHeldLock(key),
            },
            str(biz_id),
            str(msg_id),
        )
        assert replay["status"] == WhatsAppOutboundStatus.AMBIGUOUS.value
        assert send_calls == 1
    finally:
        await _cleanup(business_ids=[biz_id] if biz_id is not None else [])


# ---------------------------------------------------------------------------
# 4. Crash Recovery: Stale `sending` -> `ambiguous` & Pending Sweeper
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_outbound_recovery_moves_stale_sending_to_ambiguous_and_recovers_pending(
    monkeypatch,
):
    enc_key = _new_enc_key()
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", enc_key)

    now = datetime.now(timezone.utc)
    biz_id: Optional[uuid.UUID] = None
    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db, name="Crash Recovery Biz", slug=f"crash-rec-{uuid.uuid4().hex[:8]}"
        )
        await whatsapp_integration_repository.upsert_for_business(
            db,
            business_id=biz.id,
            phone_number_id=f"pn_{uuid.uuid4().hex[:12]}",
            access_token="EAAG_crash_token",
            encryption_key=enc_key,
        )
        wa_conv = await conversation_repository.create_conversation(
            db,
            business_id=biz.id,
            channel=ConversationChannel.WHATSAPP.value,
            external_contact_id="+923001234567",
        )
        web_conv = await conversation_repository.create_conversation(
            db,
            business_id=biz.id,
            channel=ConversationChannel.WEB.value,
        )

        # 1. Stale SENDING (crashed worker between commit and/or HTTP call) -> MUST become 'ambiguous'
        stale_sending = await message_repository.create_message(
            db,
            conversation_id=wa_conv.id,
            business_id=biz.id,
            role=MessageRole.ASSISTANT.value,
            content="Crashed mid-send",
            delivery_status=MessageDeliveryStatus.SENDING.value,
        )
        stale_sending.delivery_status_updated_at = now - timedelta(seconds=180)

        # 2. Fresh SENDING (in-flight right now) -> untouched
        active_sending = await message_repository.create_message(
            db,
            conversation_id=wa_conv.id,
            business_id=biz.id,
            role=MessageRole.ASSISTANT.value,
            content="Actively sending right now",
            delivery_status=MessageDeliveryStatus.SENDING.value,
        )
        active_sending.delivery_status_updated_at = now - timedelta(seconds=10)

        # 3. Stale PENDING (missed enqueue after DB commit) -> recovered deterministically
        stale_pending = await message_repository.create_message(
            db,
            conversation_id=wa_conv.id,
            business_id=biz.id,
            role=MessageRole.ASSISTANT.value,
            content="Missed initial enqueue",
            delivery_status=MessageDeliveryStatus.PENDING.value,
        )
        stale_pending.delivery_status_updated_at = now - timedelta(seconds=60)

        # 4. Too-recent PENDING -> skipped to avoid racing normal enqueue
        recent_pending = await message_repository.create_message(
            db,
            conversation_id=wa_conv.id,
            business_id=biz.id,
            role=MessageRole.ASSISTANT.value,
            content="Just created",
            delivery_status=MessageDeliveryStatus.PENDING.value,
        )
        recent_pending.delivery_status_updated_at = now - timedelta(seconds=5)

        # 5. Web-channel assistant message -> ignored
        web_msg = await message_repository.create_message(
            db,
            conversation_id=web_conv.id,
            business_id=biz.id,
            role=MessageRole.ASSISTANT.value,
            content="Web chat reply",
            delivery_status=MessageDeliveryStatus.PENDING.value,
        )
        web_msg.delivery_status_updated_at = now - timedelta(seconds=120)

        await db.commit()
        biz_id = biz.id
        stale_sending_id = stale_sending.id
        active_sending_id = active_sending.id
        stale_pending_id = stale_pending.id
        recent_pending_id = recent_pending.id
        web_msg_id = web_msg.id
        expected_job_id = build_whatsapp_outbound_job_id(
            stale_pending_id,
            delivery_status_updated_at=stale_pending.delivery_status_updated_at,
        )

    try:
        class _DedupPool:
            def __init__(self) -> None:
                self.seen: set[str] = set()
                self.jobs: list[tuple[str, tuple, Optional[str]]] = []

            async def enqueue_job(
                self, fn: str, *args, _job_id: Optional[str] = None, **kwargs
            ):
                if _job_id in self.seen:
                    return None
                if _job_id is not None:
                    self.seen.add(_job_id)
                self.jobs.append((fn, args, _job_id))
                return _job_id

        pool = _DedupPool()
        summary = await recover_pending_whatsapp_outbound_messages(
            {
                "session_factory": async_session_factory,
                "arq_pool": pool,
                "now": now,
                "whatsapp_outbound_batch_size": 50,
            }
        )
        assert summary["status"] == "completed"
        assert summary["stale_sending_marked_ambiguous"] >= 1
        assert summary["enqueued"] >= 1
        assert (
            WHATSAPP_OUTBOUND_TASK_NAME,
            (str(biz_id), str(stale_pending_id)),
            expected_job_id,
        ) in pool.jobs

        queued_msg_ids = {args[1] for _, args, _ in pool.jobs}
        assert str(stale_sending_id) not in queued_msg_ids
        assert str(active_sending_id) not in queued_msg_ids
        assert str(recent_pending_id) not in queued_msg_ids
        assert str(web_msg_id) not in queued_msg_ids

        # Repeat sweep deduplicates via deterministic _job_id (within recent_pending grace window)
        pool.jobs.clear()
        summary2 = await recover_pending_whatsapp_outbound_messages(
            {
                "session_factory": async_session_factory,
                "arq_pool": pool,
                "now": now + timedelta(seconds=10),
                "whatsapp_outbound_batch_size": 50,
            }
        )
        assert summary2["stale_sending_marked_ambiguous"] == 0
        assert summary2["enqueued"] == 0
        assert summary2["deduplicated"] >= 1
        assert pool.jobs == []

        async with async_session_factory() as db:
            ss = await message_repository.get_by_id(db, stale_sending_id, business_id=biz_id)
            acs = await message_repository.get_by_id(db, active_sending_id, business_id=biz_id)
            assert ss is not None and ss.delivery_status == MessageDeliveryStatus.AMBIGUOUS.value
            assert acs is not None and acs.delivery_status == MessageDeliveryStatus.SENDING.value
    finally:
        await _cleanup(business_ids=[biz_id] if biz_id is not None else [])


# ---------------------------------------------------------------------------
# 5. Monotonic Delivery-Status Webhook Progression, Regression Guard & Ambiguous Resolution
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_webhook_delivery_status_progression_out_of_order_and_ambiguous_resolution(
    async_client: AsyncClient,
    monkeypatch,
):
    enc_key = _new_enc_key()
    app_secret = "wa_stage5_status_secret"
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", enc_key)
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", app_secret)

    phone_id = f"pn_{uuid.uuid4().hex[:12]}"
    wamid_sent = f"wamid.prog.{uuid.uuid4().hex}"
    wamid_amb_matched = f"wamid.ambm.{uuid.uuid4().hex}"
    created_events: list[str] = []

    biz_id: Optional[uuid.UUID] = None
    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db, name="Status Prog Biz", slug=f"stat-{uuid.uuid4().hex[:8]}"
        )
        await whatsapp_integration_repository.upsert_for_business(
            db,
            business_id=biz.id,
            phone_number_id=phone_id,
            access_token="EAAG_stat_token",
            encryption_key=enc_key,
        )
        conv = await conversation_repository.create_conversation(
            db,
            business_id=biz.id,
            channel=ConversationChannel.WHATSAPP.value,
            external_contact_id="+923001234567",
        )
        msg_normal = await message_repository.create_message(
            db,
            conversation_id=conv.id,
            business_id=biz.id,
            role=MessageRole.ASSISTANT.value,
            content="Normal sent message",
            external_message_id=wamid_sent,
            delivery_status=MessageDeliveryStatus.SENT.value,
        )
        msg_amb_matched = await message_repository.create_message(
            db,
            conversation_id=conv.id,
            business_id=biz.id,
            role=MessageRole.ASSISTANT.value,
            content="Ambiguous but matched wamid",
            external_message_id=wamid_amb_matched,
            delivery_status=MessageDeliveryStatus.AMBIGUOUS.value,
        )
        msg_amb_unmatched = await message_repository.create_message(
            db,
            conversation_id=conv.id,
            business_id=biz.id,
            role=MessageRole.ASSISTANT.value,
            content="Ambiguous without wamid",
            delivery_status=MessageDeliveryStatus.AMBIGUOUS.value,
        )
        await db.commit()
        biz_id = biz.id
        normal_id = msg_normal.id
        amb_matched_id = msg_amb_matched.id
        amb_unmatched_id = msg_amb_unmatched.id

    async def _post_status(wamid: str, status_val: str, ts: int) -> None:
        created_events.append(f"status:{wamid}:{status_val}")
        body = {
            "object": "whatsapp_business_account",
            "entry": [
                {
                    "id": "WABA",
                    "changes": [
                        {
                            "field": "messages",
                            "value": {
                                "messaging_product": "whatsapp",
                                "metadata": {
                                    "display_phone_number": "15550100001",
                                    "phone_number_id": phone_id,
                                },
                                "statuses": [
                                    {
                                        "id": wamid,
                                        "status": status_val,
                                        "timestamp": str(ts),
                                        "recipient_id": "923001234567",
                                    }
                                ],
                            },
                        }
                    ],
                }
            ],
        }
        raw = json.dumps(body).encode("utf-8")
        res = await async_client.post(
            "/api/v1/webhooks/whatsapp",
            content=raw,
            headers={
                "Content-Type": "application/json",
                WHATSAPP_SIGNATURE_HEADER: _sign_payload(raw, app_secret),
            },
        )
        assert res.status_code == 200, res.text

    try:
        # 1. Monotonic forward progression: sent -> delivered -> read
        await _post_status(wamid_sent, "delivered", 1733550100)
        await _post_status(wamid_sent, "read", 1733550200)

        # 2. Delayed 'sent' and delayed 'failed' (even with newer timestamp) must NOT regress 'read'
        await _post_status(wamid_sent, "sent", 1733550300)
        await _post_status(wamid_sent, "failed", 1733550400)

        # 3. Matched ambiguous message advances cleanly to 'delivered'; unmatched stays 'ambiguous'
        await _post_status(wamid_amb_matched, "delivered", 1733550500)

        async with async_session_factory() as db:
            n = await message_repository.get_by_id(db, normal_id, business_id=biz_id)
            am = await message_repository.get_by_id(db, amb_matched_id, business_id=biz_id)
            au = await message_repository.get_by_id(db, amb_unmatched_id, business_id=biz_id)
            assert n is not None and n.delivery_status == MessageDeliveryStatus.READ.value
            assert am is not None and am.delivery_status == MessageDeliveryStatus.DELIVERED.value
            assert au is not None and au.delivery_status == MessageDeliveryStatus.AMBIGUOUS.value
    finally:
        await _cleanup(
            business_ids=[biz_id] if biz_id is not None else [],
            event_ids=created_events,
        )
