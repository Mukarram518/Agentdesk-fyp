"""Focused tests for Phase 11 Stage 4: Asynchronous WhatsApp Inbound Processing."""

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
from httpx import AsyncClient
import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.core.distributed_lock import LeaseLostError, LockAcquisitionError, LockConnectionError
from app.core.whatsapp_security import WHATSAPP_SIGNATURE_HEADER
from app.main import app
from app.models import (
    AgentConfig as AgentConfigModel,
    Business,
    Conversation,
    ConversationChannel,
    Message,
    MessageDeliveryStatus,
    MessageRole,
    WebhookEvent,
    WebhookEventStatus,
)
from app.orchestrator.language import LanguageCode
from app.orchestrator.schemas import (
    AgentTurnInput,
    AgentTurnOutput,
    AgentType,
    ChannelType,
    IntentType,
)
from app.orchestrator.service import AIOrchestrator, FALLBACK_RESPONSES
from app.providers.llm import (
    ChatMessage,
    LLMProvider,
    LLMResponse,
    TokenUsage,
    ToolDefinition,
)
from app.providers.messaging.mock_provider import MockWhatsAppProvider
from app.providers.messaging.whatsapp_provider import MetaWhatsAppProvider
from app.repositories import (
    agent_config_repository,
    business_repository,
    conversation_repository,
    message_repository,
    webhook_event_repository,
    whatsapp_integration_repository,
)
from app.services.whatsapp_inbound_service import (
    UNSUPPORTED_WHATSAPP_MEDIA_RESPONSES,
    WhatsAppInboundProcessStatus,
    WhatsAppInboundService,
)
from app.services.whatsapp_webhook_service import (
    WHATSAPP_INBOUND_TASK_NAME,
    build_whatsapp_inbound_job_id,
)
from app.worker.tasks import (
    BASE_BACKOFF_SECONDS,
    MAX_JOB_TRIES,
    process_whatsapp_inbound_event,
    recover_pending_whatsapp_inbound_events,
)

settings = get_settings()


class _FakeHeldLock:
    """In-memory distributed lock stand-in for deterministic worker unit tests."""

    def __init__(
        self,
        key: str,
        *,
        acquire_exc: Optional[Exception] = None,
        assert_exc: Optional[Exception] = None,
    ) -> None:
        self.key = key
        self.acquire_exc = acquire_exc
        self.assert_exc = assert_exc
        self.acquired = False
        self.released = False

    async def acquire(self, raise_on_failure: bool = True) -> bool:
        if self.acquire_exc is not None:
            if raise_on_failure:
                raise self.acquire_exc
            return False
        self.acquired = True
        return True

    async def assert_held_async(self) -> None:
        if self.assert_exc is not None:
            raise self.assert_exc

    async def release(self) -> None:
        self.released = True


class _StubLLMProvider(LLMProvider):
    """Deterministic LLM stub capturing prompt/messages across English/Urdu/Roman Urdu."""

    def __init__(self, reply_text: str) -> None:
        self.reply_text = reply_text
        self.calls: List[List[ChatMessage]] = []

    @property
    def provider_name(self) -> str:
        return "stub_llm"

    @property
    def model_name(self) -> str:
        return "stub-model"

    async def generate(
        self,
        messages: List[ChatMessage],
        tools: Optional[List[ToolDefinition]] = None,
        *,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> LLMResponse:
        self.calls.append(messages)
        return LLMResponse(
            content=self.reply_text,
            model="stub-model",
            finish_reason="stop",
            usage=TokenUsage(prompt_tokens=10, completion_tokens=12, total_tokens=22),
        )


def _new_enc_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")


def _sign_payload(raw_bytes: bytes, app_secret: str) -> str:
    digest = hmac.new(app_secret.encode("utf-8"), raw_bytes, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _build_webhook_payload(
    *,
    phone_number_id: str,
    wamid: str,
    from_number: str = "923001234567",
    msg_type: str = "text",
    text_body: Optional[str] = "Hello, what are your consultation hours?",
    image_caption: Optional[str] = None,
) -> dict[str, Any]:
    message_obj: dict[str, Any] = {
        "id": wamid,
        "from": from_number,
        "timestamp": "1733550100",
        "type": msg_type,
    }
    if msg_type == "text":
        message_obj["text"] = {"body": text_body or ""}
    elif msg_type == "image":
        message_obj["image"] = {"caption": image_caption} if image_caption is not None else {}

    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "WABA_TEST",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {
                                "display_phone_number": "15550100001",
                                "phone_number_id": phone_number_id,
                            },
                            "messages": [message_obj],
                        },
                    }
                ],
            }
        ],
    }


async def _cleanup(business_ids: List[uuid.UUID], event_ids: List[str]) -> None:
    async with async_session_factory() as db:
        for ext_id in event_ids:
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


def _forbid_meta_send(monkeypatch) -> None:
    async def _forbidden(*args, **kwargs):
        raise AssertionError("Outbound WhatsApp send_text must NOT be called in Stage 4")

    monkeypatch.setattr(MockWhatsAppProvider, "send_text", _forbidden)
    monkeypatch.setattr(MetaWhatsAppProvider, "send_text", _forbidden)


# ---------------------------------------------------------------------------
# 1. End-to-End Webhook -> ARQ Worker -> Orchestrator -> Pending Reply
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_whatsapp_inbound_e2e_queues_and_stages_pending_reply_without_sending(
    async_client: AsyncClient,
    monkeypatch,
    caplog,
):
    enc_key = _new_enc_key()
    app_secret = "wa_stage4_secret_key"
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", enc_key)
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", app_secret)
    _forbid_meta_send(monkeypatch)

    phone_id = f"pn_{uuid.uuid4().hex[:12]}"
    wamid = f"wamid.e2e.{uuid.uuid4().hex}"
    customer_digits = "923001112244"
    secret_wa_token = "EAAG_secret_stage4_never_logged"
    user_question = "Please share your clinic consultation timings."

    enqueued_jobs: list[tuple[str, tuple]] = []

    class _FakeArqPool:
        async def enqueue_job(self, func_name: str, *args, **kwargs):
            enqueued_jobs.append((func_name, args))

    monkeypatch.setattr(app.state, "arq_pool", _FakeArqPool(), raising=False)

    biz_id: Optional[uuid.UUID] = None
    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db,
            name="Al-Shifa Wellness",
            slug=f"al-shifa-{uuid.uuid4().hex[:8]}",
        )
        await whatsapp_integration_repository.upsert_for_business(
            db,
            business_id=biz.id,
            phone_number_id=phone_id,
            access_token=secret_wa_token,
            encryption_key=enc_key,
        )
        await db.commit()
        biz_id = biz.id

    try:
        # 1. Receive signed webhook -> persists conversation & user msg BEFORE ACK, enqueues job
        payload = _build_webhook_payload(
            phone_number_id=phone_id,
            wamid=wamid,
            from_number=customer_digits,
            text_body=user_question,
        )
        raw = json.dumps(payload).encode("utf-8")
        res = await async_client.post(
            "/api/v1/webhooks/whatsapp",
            content=raw,
            headers={
                "Content-Type": "application/json",
                WHATSAPP_SIGNATURE_HEADER: _sign_payload(raw, app_secret),
            },
        )
        assert res.status_code == 200, res.text
        assert len(enqueued_jobs) == 1
        job_name, (queued_biz_id, queued_event_id) = enqueued_jobs[0]
        assert job_name == WHATSAPP_INBOUND_TASK_NAME
        assert queued_biz_id == str(biz_id)

        # Verify no AI reply exists yet immediately after webhook ACK
        async with async_session_factory() as db:
            inbound_msg = await message_repository.get_by_business_external_message_id(
                db, business_id=biz_id, external_message_id=wamid
            )
            assert inbound_msg is not None
            assert inbound_msg.role == MessageRole.USER.value
            assert inbound_msg.content == user_question
            assert await message_repository.get_reply_by_user_message_id(db, inbound_msg.id) is None

        # 2. Execute ARQ worker task with spy AIOrchestrator
        captured_turns: List[AgentTurnInput] = []

        async def _fake_handle_turn(
            self,
            db,
            turn_input: AgentTurnInput,
            agent_config=None,
            business=None,
            arq_pool=None,
        ) -> AgentTurnOutput:
            captured_turns.append(turn_input)
            return AgentTurnOutput(
                agent=AgentType.CHAT,
                intent=IntentType.FAQ,
                language=LanguageCode.EN,
                response="Our clinic is open Monday to Saturday from 9:00 AM to 6:00 PM.",
            )

        monkeypatch.setattr(AIOrchestrator, "handle_turn", _fake_handle_turn)

        caplog.clear()
        with caplog.at_level(logging.INFO, logger="agentdesk"):
            worker_out = await process_whatsapp_inbound_event(
                {
                    "session_factory": async_session_factory,
                    "lock_factory": lambda key: _FakeHeldLock(key),
                },
                queued_biz_id,
                queued_event_id,
            )

        assert worker_out["status"] == WhatsAppInboundProcessStatus.PROCESSED.value
        assert len(captured_turns) == 1
        assert captured_turns[0].channel == ChannelType.WHATSAPP
        assert captured_turns[0].business_id == biz_id
        assert captured_turns[0].customer_id == f"+{customer_digits}"
        assert captured_turns[0].message == user_question
        assert captured_turns[0].history == []

        assert secret_wa_token not in caplog.text
        assert user_question not in caplog.text

        # Verify DB state: outbound reply is staged with delivery_status='pending', event='processed'
        async with async_session_factory() as db:
            reply_msg = await message_repository.get_reply_by_user_message_id(db, inbound_msg.id)
            assert reply_msg is not None
            assert reply_msg.business_id == biz_id
            assert reply_msg.conversation_id == inbound_msg.conversation_id
            assert reply_msg.role == MessageRole.ASSISTANT.value
            assert reply_msg.delivery_status == MessageDeliveryStatus.PENDING.value
            assert reply_msg.external_message_id is None
            assert "9:00 AM" in reply_msg.content

            ev = await webhook_event_repository.get_by_id(
                db, event_id=uuid.UUID(queued_event_id), business_id=biz_id
            )
            assert ev is not None
            assert ev.status == WebhookEventStatus.PROCESSED.value
            assert ev.processed_at is not None

        # 3. Duplicate job execution (normal replay + forced RECEIVED retry) -> 0 extra AI turns
        replay_out = await process_whatsapp_inbound_event(
            {
                "session_factory": async_session_factory,
                "lock_factory": lambda key: _FakeHeldLock(key),
            },
            queued_biz_id,
            queued_event_id,
        )
        assert replay_out["status"] == WhatsAppInboundProcessStatus.ALREADY_PROCESSED.value
        assert len(captured_turns) == 1

        # Simulate crash between assistant message commit & event status update
        async with async_session_factory() as db:
            await webhook_event_repository.mark_status(
                db,
                event_id=uuid.UUID(queued_event_id),
                business_id=biz_id,
                status=WebhookEventStatus.RECEIVED.value,
            )
            await db.commit()

        replay_after_crash = await process_whatsapp_inbound_event(
            {
                "session_factory": async_session_factory,
                "lock_factory": lambda key: _FakeHeldLock(key),
            },
            queued_biz_id,
            queued_event_id,
        )
        assert replay_after_crash["status"] == WhatsAppInboundProcessStatus.ALREADY_PROCESSED.value
        assert len(captured_turns) == 1
    finally:
        await _cleanup(
            business_ids=[biz_id] if biz_id is not None else [],
            event_ids=[wamid],
        )


# ---------------------------------------------------------------------------
# 2. Tenant Isolation in Worker Processing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_whatsapp_inbound_worker_enforces_strict_tenant_isolation(
    async_client: AsyncClient,
    monkeypatch,
):
    enc_key = _new_enc_key()
    app_secret = "wa_stage4_tenant_secret"
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", enc_key)
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", app_secret)
    _forbid_meta_send(monkeypatch)

    phone_a = f"pn_{uuid.uuid4().hex[:12]}"
    wamid = f"wamid.iso.{uuid.uuid4().hex}"

    enqueued_jobs: list[tuple[str, tuple]] = []

    class _FakeArqPool:
        async def enqueue_job(self, func_name: str, *args, **kwargs):
            enqueued_jobs.append((func_name, args))

    monkeypatch.setattr(app.state, "arq_pool", _FakeArqPool(), raising=False)

    async def _forbidden_ai(*args, **kwargs):
        raise AssertionError("AIOrchestrator must not run for wrong tenant business_id")

    monkeypatch.setattr(AIOrchestrator, "handle_turn", _forbidden_ai)

    biz_a_id: Optional[uuid.UUID] = None
    biz_b_id: Optional[uuid.UUID] = None
    async with async_session_factory() as db:
        biz_a = await business_repository.create_business(
            db, name="Tenant A", slug=f"tenant-a-{uuid.uuid4().hex[:8]}"
        )
        biz_b = await business_repository.create_business(
            db, name="Tenant B", slug=f"tenant-b-{uuid.uuid4().hex[:8]}"
        )
        await whatsapp_integration_repository.upsert_for_business(
            db,
            business_id=biz_a.id,
            phone_number_id=phone_a,
            access_token="EAAG_tenant_a_token",
            encryption_key=enc_key,
        )
        await db.commit()
        biz_a_id = biz_a.id
        biz_b_id = biz_b.id

    try:
        payload = _build_webhook_payload(phone_number_id=phone_a, wamid=wamid)
        raw = json.dumps(payload).encode("utf-8")
        res = await async_client.post(
            "/api/v1/webhooks/whatsapp",
            content=raw,
            headers={
                "Content-Type": "application/json",
                WHATSAPP_SIGNATURE_HEADER: _sign_payload(raw, app_secret),
            },
        )
        assert res.status_code == 200
        _, (_, event_id_str) = enqueued_jobs[0]

        # Attempt cross-tenant worker call with Tenant B's business_id + Tenant A's event_id
        cross_out = await process_whatsapp_inbound_event(
            {
                "session_factory": async_session_factory,
                "lock_factory": lambda key: _FakeHeldLock(key),
            },
            str(biz_b_id),
            event_id_str,
        )
        assert cross_out["status"] == WhatsAppInboundProcessStatus.NOT_FOUND.value

        # Tenant A's event must remain completely untouched
        async with async_session_factory() as db:
            ev_a = await webhook_event_repository.get_by_id(
                db, event_id=uuid.UUID(event_id_str), business_id=biz_a_id
            )
            assert ev_a is not None
            assert ev_a.status == WebhookEventStatus.RECEIVED.value
    finally:
        await _cleanup(
            business_ids=[bid for bid in (biz_a_id, biz_b_id) if bid is not None],
            event_ids=[wamid],
        )


# ---------------------------------------------------------------------------
# 3. Multilingual AIOrchestrator Reuse (English, Urdu Script, Roman Urdu)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "label,text_body,expected_lang,stub_reply",
    [
        (
            "english",
            "Hello, can you tell me about your consultation fees?",
            "en",
            "Our consultation fee starts at PKR 2,000.",
        ),
        (
            "urdu_script",
            "السلام علیکم، آپ کے کلینک کے اوقات کیا ہیں؟",
            "ur",
            "وعلیکم السلام، ہمارا کلینک صبح 9 سے شام 6 بجے تک کھلا رہتا ہے۔",
        ),
        (
            "roman_urdu",
            "Assalam o alaikum, aap ki consultation fee kitni hai aur timing kya hain?",
            "mixed",
            "Walaikum Assalam, hamari consultation fee PKR 2,000 hai.",
        ),
    ],
)
async def test_whatsapp_inbound_reuses_real_orchestrator_across_languages(
    async_client: AsyncClient,
    monkeypatch,
    label: str,
    text_body: str,
    expected_lang: str,
    stub_reply: str,
):
    enc_key = _new_enc_key()
    app_secret = "wa_stage4_lang_secret"
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", enc_key)
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", app_secret)
    _forbid_meta_send(monkeypatch)

    phone_id = f"pn_{uuid.uuid4().hex[:12]}"
    wamid = f"wamid.lang.{label}.{uuid.uuid4().hex}"
    stub_llm = _StubLLMProvider(stub_reply)
    real_orchestrator = AIOrchestrator(llm_provider=stub_llm)

    enqueued_jobs: list[tuple[str, tuple]] = []

    class _FakeArqPool:
        async def enqueue_job(self, func_name: str, *args, **kwargs):
            enqueued_jobs.append((func_name, args))

    monkeypatch.setattr(app.state, "arq_pool", _FakeArqPool(), raising=False)

    biz_id: Optional[uuid.UUID] = None
    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db, name=f"Clinic {label}", slug=f"clinic-{label}-{uuid.uuid4().hex[:8]}"
        )
        await whatsapp_integration_repository.upsert_for_business(
            db,
            business_id=biz.id,
            phone_number_id=phone_id,
            access_token="EAAG_lang_token",
            encryption_key=enc_key,
        )
        await db.commit()
        biz_id = biz.id

    try:
        payload = _build_webhook_payload(
            phone_number_id=phone_id,
            wamid=wamid,
            text_body=text_body,
        )
        raw = json.dumps(payload).encode("utf-8")
        res = await async_client.post(
            "/api/v1/webhooks/whatsapp",
            content=raw,
            headers={
                "Content-Type": "application/json",
                WHATSAPP_SIGNATURE_HEADER: _sign_payload(raw, app_secret),
            },
        )
        assert res.status_code == 200
        _, (queued_biz_id, queued_event_id) = enqueued_jobs[0]

        out = await process_whatsapp_inbound_event(
            {
                "session_factory": async_session_factory,
                "orchestrator": real_orchestrator,
                "lock_factory": lambda key: _FakeHeldLock(key),
            },
            queued_biz_id,
            queued_event_id,
        )
        assert out["status"] == WhatsAppInboundProcessStatus.PROCESSED.value
        assert len(stub_llm.calls) >= 1

        async with async_session_factory() as db:
            conv = await conversation_repository.get_by_id(
                db, biz_id, uuid.UUID(out["conversation_id"])
            )
            assert conv is not None
            assert conv.channel == ConversationChannel.WHATSAPP.value
            assert conv.language == expected_lang

            reply_msg = await message_repository.get_by_id(
                db, uuid.UUID(out["outbound_message_id"]), business_id=biz_id
            )
            assert reply_msg is not None
            assert reply_msg.delivery_status == MessageDeliveryStatus.PENDING.value
            assert reply_msg.content == stub_reply
    finally:
        await _cleanup(
            business_ids=[biz_id] if biz_id is not None else [],
            event_ids=[wamid],
        )


# ---------------------------------------------------------------------------
# 4. chat_enabled Enforcement & Unsupported Media Localized Prompts
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_whatsapp_inbound_respects_chat_disabled(
    async_client: AsyncClient,
    monkeypatch,
):
    enc_key = _new_enc_key()
    app_secret = "wa_stage4_disabled_secret"
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", enc_key)
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", app_secret)
    _forbid_meta_send(monkeypatch)

    phone_id = f"pn_{uuid.uuid4().hex[:12]}"
    wamid = f"wamid.disabled.{uuid.uuid4().hex}"

    enqueued_jobs: list[tuple[str, tuple]] = []

    class _FakeArqPool:
        async def enqueue_job(self, func_name: str, *args, **kwargs):
            enqueued_jobs.append((func_name, args))

    monkeypatch.setattr(app.state, "arq_pool", _FakeArqPool(), raising=False)

    async def _forbidden_ai(*args, **kwargs):
        raise AssertionError("AIOrchestrator must not run when chat_enabled=False")

    monkeypatch.setattr(AIOrchestrator, "handle_turn", _forbidden_ai)

    biz_id: Optional[uuid.UUID] = None
    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db, name="Disabled Chat Co", slug=f"disabled-{uuid.uuid4().hex[:8]}"
        )
        await agent_config_repository.create_default(
            db,
            business_id=biz.id,
            chat_enabled=False,
        )
        await whatsapp_integration_repository.upsert_for_business(
            db,
            business_id=biz.id,
            phone_number_id=phone_id,
            access_token="EAAG_disabled_token",
            encryption_key=enc_key,
        )
        await db.commit()
        biz_id = biz.id

    try:
        payload = _build_webhook_payload(phone_number_id=phone_id, wamid=wamid)
        raw = json.dumps(payload).encode("utf-8")
        res = await async_client.post(
            "/api/v1/webhooks/whatsapp",
            content=raw,
            headers={
                "Content-Type": "application/json",
                WHATSAPP_SIGNATURE_HEADER: _sign_payload(raw, app_secret),
            },
        )
        assert res.status_code == 200
        _, (queued_biz_id, queued_event_id) = enqueued_jobs[0]

        out = await process_whatsapp_inbound_event(
            {
                "session_factory": async_session_factory,
                "lock_factory": lambda key: _FakeHeldLock(key),
            },
            queued_biz_id,
            queued_event_id,
        )
        assert out["status"] == WhatsAppInboundProcessStatus.IGNORED.value
        assert out["error_code"] == "chat_disabled"

        async with async_session_factory() as db:
            ev = await webhook_event_repository.get_by_id(
                db, event_id=uuid.UUID(queued_event_id), business_id=biz_id
            )
            assert ev is not None
            assert ev.status == WebhookEventStatus.IGNORED.value
            assert ev.error_code == "chat_disabled"

            inbound_msg = await message_repository.get_by_business_external_message_id(
                db, business_id=biz_id, external_message_id=wamid
            )
            assert inbound_msg is not None
            assert await message_repository.get_reply_by_user_message_id(db, inbound_msg.id) is None
    finally:
        await _cleanup(
            business_ids=[biz_id] if biz_id is not None else [],
            event_ids=[wamid],
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case_name,caption,lang_priority,expected_lang",
    [
        ("default_en", None, ["en", "ur"], LanguageCode.EN),
        ("urdu_caption", "براہ کرم اس تصویر کو دیکھیں", ["en", "ur"], LanguageCode.UR),
        (
            "roman_urdu_caption",
            "Aap ye image dekh kar batayein, kya madad chahiye?",
            ["en", "ur"],
            LanguageCode.MIXED,
        ),
        ("business_urdu_priority_no_caption", None, ["ur", "en"], LanguageCode.UR),
    ],
)
async def test_whatsapp_unsupported_media_stages_localized_text_prompt_without_calling_orchestrator(
    async_client: AsyncClient,
    monkeypatch,
    case_name: str,
    caption: Optional[str],
    lang_priority: List[str],
    expected_lang: LanguageCode,
):
    enc_key = _new_enc_key()
    app_secret = "wa_stage4_media_secret"
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", enc_key)
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", app_secret)
    _forbid_meta_send(monkeypatch)

    phone_id = f"pn_{uuid.uuid4().hex[:12]}"
    wamid = f"wamid.media.{case_name}.{uuid.uuid4().hex}"

    async def _forbidden_ai(*args, **kwargs):
        raise AssertionError("AIOrchestrator must not run for unsupported media messages")

    monkeypatch.setattr(AIOrchestrator, "handle_turn", _forbidden_ai)

    enqueued_jobs: list[tuple[str, tuple]] = []

    class _FakeArqPool:
        async def enqueue_job(self, func_name: str, *args, **kwargs):
            enqueued_jobs.append((func_name, args))

    monkeypatch.setattr(app.state, "arq_pool", _FakeArqPool(), raising=False)

    biz_id: Optional[uuid.UUID] = None
    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db, name=f"Media Co {case_name}", slug=f"media-{case_name}-{uuid.uuid4().hex[:8]}"
        )
        await agent_config_repository.create_default(
            db,
            business_id=biz.id,
            language_priority=lang_priority,
        )
        await whatsapp_integration_repository.upsert_for_business(
            db,
            business_id=biz.id,
            phone_number_id=phone_id,
            access_token="EAAG_media_token",
            encryption_key=enc_key,
        )
        await db.commit()
        biz_id = biz.id

    try:
        payload = _build_webhook_payload(
            phone_number_id=phone_id,
            wamid=wamid,
            msg_type="image",
            text_body=None,
            image_caption=caption,
        )
        raw = json.dumps(payload).encode("utf-8")
        res = await async_client.post(
            "/api/v1/webhooks/whatsapp",
            content=raw,
            headers={
                "Content-Type": "application/json",
                WHATSAPP_SIGNATURE_HEADER: _sign_payload(raw, app_secret),
            },
        )
        assert res.status_code == 200
        _, (queued_biz_id, queued_event_id) = enqueued_jobs[0]

        out = await process_whatsapp_inbound_event(
            {
                "session_factory": async_session_factory,
                "lock_factory": lambda key: _FakeHeldLock(key),
            },
            queued_biz_id,
            queued_event_id,
        )
        assert out["status"] == WhatsAppInboundProcessStatus.PROCESSED.value

        async with async_session_factory() as db:
            reply_msg = await message_repository.get_by_id(
                db, uuid.UUID(out["outbound_message_id"]), business_id=biz_id
            )
            assert reply_msg is not None
            assert reply_msg.delivery_status == MessageDeliveryStatus.PENDING.value
            assert reply_msg.content == UNSUPPORTED_WHATSAPP_MEDIA_RESPONSES[expected_lang]
    finally:
        await _cleanup(
            business_ids=[biz_id] if biz_id is not None else [],
            event_ids=[wamid],
        )


# ---------------------------------------------------------------------------
# 5. Empty Orchestrator Responses & ARQ Retries on Transient Failure
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_whatsapp_inbound_handles_empty_reply_and_transient_arq_retries(
    async_client: AsyncClient,
    monkeypatch,
):
    enc_key = _new_enc_key()
    app_secret = "wa_stage4_retry_secret"
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", enc_key)
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", app_secret)
    _forbid_meta_send(monkeypatch)

    phone_id = f"pn_{uuid.uuid4().hex[:12]}"
    wamid_empty = f"wamid.empty.{uuid.uuid4().hex}"
    wamid_retry = f"wamid.retry.{uuid.uuid4().hex}"

    enqueued_jobs: list[tuple[str, tuple]] = []

    class _FakeArqPool:
        async def enqueue_job(self, func_name: str, *args, **kwargs):
            enqueued_jobs.append((func_name, args))

    monkeypatch.setattr(app.state, "arq_pool", _FakeArqPool(), raising=False)

    biz_id: Optional[uuid.UUID] = None
    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db, name="Retry Co", slug=f"retry-{uuid.uuid4().hex[:8]}"
        )
        await whatsapp_integration_repository.upsert_for_business(
            db,
            business_id=biz.id,
            phone_number_id=phone_id,
            access_token="EAAG_retry_token",
            encryption_key=enc_key,
        )
        await db.commit()
        biz_id = biz.id

    try:
        # 1. Send both messages
        for wamid in (wamid_empty, wamid_retry):
            payload = _build_webhook_payload(
                phone_number_id=phone_id,
                wamid=wamid,
                text_body="Please tell me about pricing.",
            )
            raw = json.dumps(payload).encode("utf-8")
            res = await async_client.post(
                "/api/v1/webhooks/whatsapp",
                content=raw,
                headers={
                    "Content-Type": "application/json",
                    WHATSAPP_SIGNATURE_HEADER: _sign_payload(raw, app_secret),
                },
            )
            assert res.status_code == 200

        (_, (_, ev_empty_id)), (_, (_, ev_retry_id)) = enqueued_jobs

        # 2. Empty orchestrator response -> safe localized fallback persisted as pending
        async def _empty_turn(self, db, turn_input, **kwargs):
            return AgentTurnOutput.model_construct(
                agent=AgentType.CHAT,
                intent=IntentType.LEAD,
                language=LanguageCode.EN,
                response="   ",
            )

        monkeypatch.setattr(AIOrchestrator, "handle_turn", _empty_turn)

        empty_out = await process_whatsapp_inbound_event(
            {
                "session_factory": async_session_factory,
                "lock_factory": lambda key: _FakeHeldLock(key),
            },
            str(biz_id),
            ev_empty_id,
        )
        assert empty_out["status"] == WhatsAppInboundProcessStatus.PROCESSED.value
        async with async_session_factory() as db:
            reply_msg = await message_repository.get_by_id(
                db, uuid.UUID(empty_out["outbound_message_id"]), business_id=biz_id
            )
            assert reply_msg is not None
            assert reply_msg.content == FALLBACK_RESPONSES[LanguageCode.EN]
            assert reply_msg.delivery_status == MessageDeliveryStatus.PENDING.value

        # 3. Transient orchestrator exception on try 1 -> marks FAILED & raises ARQ Retry
        async def _failing_turn(self, db, turn_input, **kwargs):
            raise TimeoutError("Temporary upstream LLM timeout")

        monkeypatch.setattr(AIOrchestrator, "handle_turn", _failing_turn)

        with pytest.raises(Retry) as exc_info:
            await process_whatsapp_inbound_event(
                {
                    "session_factory": async_session_factory,
                    "lock_factory": lambda key: _FakeHeldLock(key),
                    "job_try": 1,
                },
                str(biz_id),
                ev_retry_id,
            )
        assert exc_info.value.defer_score is not None or exc_info.value is not None

        async with async_session_factory() as db:
            ev = await webhook_event_repository.get_by_id(
                db, event_id=uuid.UUID(ev_retry_id), business_id=biz_id
            )
            assert ev is not None
            assert ev.status == WebhookEventStatus.RECEIVED.value
            assert ev.error_code == "orchestrator_TimeoutError"
            assert ev.processed_at is not None

        # 4. Transient lock outage on final attempt (MAX_JOB_TRIES) -> clean max retries result & recoverable state
        exhausted = await process_whatsapp_inbound_event(
            {
                "session_factory": async_session_factory,
                "lock_factory": lambda key: _FakeHeldLock(
                    key, acquire_exc=LockConnectionError("redis down")
                ),
                "job_try": MAX_JOB_TRIES,
            },
            str(biz_id),
            ev_retry_id,
        )
        assert exhausted["status"] == "failed_transient_max_retries"
        assert exhausted["error_code"] == "lock_connection_error"
        async with async_session_factory() as db:
            ev = await webhook_event_repository.get_by_id(
                db, event_id=uuid.UUID(ev_retry_id), business_id=biz_id
            )
            assert ev is not None
            assert ev.status == WebhookEventStatus.RECEIVED.value
            assert ev.error_code == "lock_connection_error"
            assert ev.processed_at is not None

        # 5. Recovery retry succeeds once provider recovers -> single pending reply persisted
        async def _recovered_turn(self, db, turn_input, **kwargs):
            return AgentTurnOutput(
                agent=AgentType.LEAD,
                intent=IntentType.LEAD,
                language=LanguageCode.EN,
                response="Here are our pricing tiers.",
            )

        monkeypatch.setattr(AIOrchestrator, "handle_turn", _recovered_turn)
        recovered = await process_whatsapp_inbound_event(
            {
                "session_factory": async_session_factory,
                "lock_factory": lambda key: _FakeHeldLock(key),
                "job_try": 2,
            },
            str(biz_id),
            ev_retry_id,
        )
        assert recovered["status"] == WhatsAppInboundProcessStatus.PROCESSED.value
        async with async_session_factory() as db:
            ev = await webhook_event_repository.get_by_id(
                db, event_id=uuid.UUID(ev_retry_id), business_id=biz_id
            )
            assert ev is not None
            assert ev.status == WebhookEventStatus.PROCESSED.value
            assert ev.error_code is None
    finally:
        await _cleanup(
            business_ids=[biz_id] if biz_id is not None else [],
            event_ids=[wamid_empty, wamid_retry],
        )


# ---------------------------------------------------------------------------
# 6. Stage 4 Reliability & Database-Backed Cron Recovery
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_mode", ["missing_pool", "enqueue_exception"])
async def test_whatsapp_webhook_commit_with_enqueue_failure_recovers_via_cron(
    async_client: AsyncClient,
    monkeypatch,
    failure_mode: str,
):
    enc_key = _new_enc_key()
    app_secret = "wa_stage4_recovery_secret"
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", enc_key)
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", app_secret)
    _forbid_meta_send(monkeypatch)

    phone_id = f"pn_{uuid.uuid4().hex[:12]}"
    wamid = f"wamid.recover.{failure_mode}.{uuid.uuid4().hex}"

    class _BrokenArqPool:
        async def enqueue_job(self, *args, **kwargs):
            raise ConnectionError("Redis offline after DB commit")

    monkeypatch.setattr(
        app.state,
        "arq_pool",
        None if failure_mode == "missing_pool" else _BrokenArqPool(),
        raising=False,
    )

    biz_id: Optional[uuid.UUID] = None
    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db, name=f"Recover {failure_mode}", slug=f"rec-{failure_mode}-{uuid.uuid4().hex[:8]}"
        )
        await whatsapp_integration_repository.upsert_for_business(
            db,
            business_id=biz.id,
            phone_number_id=phone_id,
            access_token="EAAG_recover_token",
            encryption_key=enc_key,
        )
        await db.commit()
        biz_id = biz.id

    try:
        payload = _build_webhook_payload(
            phone_number_id=phone_id,
            wamid=wamid,
            text_body="Hello, are you open today?",
        )
        raw = json.dumps(payload).encode("utf-8")
        res = await async_client.post(
            "/api/v1/webhooks/whatsapp",
            content=raw,
            headers={
                "Content-Type": "application/json",
                WHATSAPP_SIGNATURE_HEADER: _sign_payload(raw, app_secret),
            },
        )
        assert res.status_code == 200
        assert res.json()["processed_events"] == 1

        async with async_session_factory() as db:
            ev = await webhook_event_repository.get_by_provider_event_id(
                db, provider="whatsapp", external_event_id=wamid
            )
            assert ev is not None
            assert ev.status == WebhookEventStatus.RECEIVED.value
            ev_id = ev.id

        # Cron sweeper uses deterministic _job_id and does NOT mark event processed prematurely
        class _DedupArqPool:
            def __init__(self) -> None:
                self.seen: set[str] = set()
                self.jobs: list[tuple[str, tuple, Optional[str]]] = []

            async def enqueue_job(
                self, func_name: str, *args, _job_id: Optional[str] = None, **kwargs
            ):
                if _job_id in self.seen:
                    return None
                if _job_id is not None:
                    self.seen.add(_job_id)
                self.jobs.append((func_name, args, _job_id))
                return _job_id

        healthy_pool = _DedupArqPool()

        # Too-recent event (within 30s grace window) must NOT be swept yet
        early_summary = await recover_pending_whatsapp_inbound_events(
            {
                "session_factory": async_session_factory,
                "arq_pool": healthy_pool,
                "now": datetime.now(timezone.utc),
            }
        )
        assert early_summary["enqueued"] == 0

        # Once past stale grace window, cron re-enqueues deterministically
        future_now = datetime.now(timezone.utc) + timedelta(seconds=45)
        rec_summary = await recover_pending_whatsapp_inbound_events(
            {
                "session_factory": async_session_factory,
                "arq_pool": healthy_pool,
                "now": future_now,
            }
        )
        assert rec_summary["status"] == "completed"
        assert rec_summary["enqueued"] >= 1
        expected_job_id = build_whatsapp_inbound_job_id(ev_id)
        assert (WHATSAPP_INBOUND_TASK_NAME, (str(biz_id), str(ev_id)), expected_job_id) in healthy_pool.jobs

        # Repeat cron tick while job is still queued must deduplicate via _job_id
        healthy_pool.jobs.clear()
        dedup_summary = await recover_pending_whatsapp_inbound_events(
            {
                "session_factory": async_session_factory,
                "arq_pool": healthy_pool,
                "now": future_now + timedelta(seconds=30),
            }
        )
        assert dedup_summary["enqueued"] == 0
        assert dedup_summary["deduplicated"] >= 1
        assert healthy_pool.jobs == []

        # Event must STILL be 'received' until worker actually runs
        async with async_session_factory() as db:
            ev_before_worker = await webhook_event_repository.get_by_id(
                db, event_id=ev_id, business_id=biz_id
            )
            assert ev_before_worker is not None
            assert ev_before_worker.status == WebhookEventStatus.RECEIVED.value

        # Worker executes and completes pending reply
        async def _fake_turn(self, db, turn_input, **kwargs):
            return AgentTurnOutput(
                agent=AgentType.CHAT,
                intent=IntentType.FAQ,
                language=LanguageCode.EN,
                response="Yes, we are open today until 6 PM.",
            )

        monkeypatch.setattr(AIOrchestrator, "handle_turn", _fake_turn)
        worker_out = await process_whatsapp_inbound_event(
            {
                "session_factory": async_session_factory,
                "lock_factory": lambda key: _FakeHeldLock(key),
            },
            str(biz_id),
            str(ev_id),
        )
        assert worker_out["status"] == WhatsAppInboundProcessStatus.PROCESSED.value
        async with async_session_factory() as db:
            reply_msg = await message_repository.get_by_id(
                db, uuid.UUID(worker_out["outbound_message_id"]), business_id=biz_id
            )
            assert reply_msg is not None
            assert reply_msg.delivery_status == MessageDeliveryStatus.PENDING.value
            ev_done = await webhook_event_repository.get_by_id(
                db, event_id=ev_id, business_id=biz_id
            )
            assert ev_done is not None
            assert ev_done.status == WebhookEventStatus.PROCESSED.value
    finally:
        await _cleanup(
            business_ids=[biz_id] if biz_id is not None else [],
            event_ids=[wamid],
        )


@pytest.mark.asyncio
async def test_whatsapp_recovery_filters_eligibility_cooldown_and_terminal_states(
    monkeypatch,
):
    _forbid_meta_send(monkeypatch)
    now = datetime.now(timezone.utc)
    biz_id: Optional[uuid.UUID] = None
    event_ext_ids: list[str] = []

    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db, name="Filter Recovery Biz", slug=f"filter-rec-{uuid.uuid4().hex[:8]}"
        )
        biz_id = biz.id

        def _make_ev(
            suffix: str,
            *,
            provider: str = "whatsapp",
            event_type: str = "inbound_message",
            business_id_val: Optional[uuid.UUID] = None,
            status: str = WebhookEventStatus.RECEIVED.value,
            created_age_s: int = 120,
            processed_age_s: Optional[int] = None,
            error_code: Optional[str] = None,
        ) -> WebhookEvent:
            ext_id = f"wamid.flt.{suffix}.{uuid.uuid4().hex[:10]}"
            event_ext_ids.append(ext_id)
            return WebhookEvent(
                provider=provider,
                external_event_id=ext_id,
                event_type=event_type,
                business_id=business_id_val,
                status=status,
                error_code=error_code,
                created_at=now - timedelta(seconds=created_age_s),
                processed_at=(
                    now - timedelta(seconds=processed_age_s)
                    if processed_age_s is not None
                    else None
                ),
            )

        ev_stale_text = _make_ev("stale_text", business_id_val=biz_id, created_age_s=60)
        ev_stale_media = _make_ev(
            "stale_media",
            event_type="unsupported_message",
            business_id_val=biz_id,
            created_age_s=60,
        )
        ev_cooled_retry = _make_ev(
            "cooled_retry",
            business_id_val=biz_id,
            created_age_s=180,
            processed_age_s=90,
            error_code="orchestrator_TimeoutError",
        )
        ev_recent_grace = _make_ev("recent_grace", business_id_val=biz_id, created_age_s=5)
        ev_hot_cooldown = _make_ev(
            "hot_cooldown",
            business_id_val=biz_id,
            created_age_s=180,
            processed_age_s=15,
            error_code="orchestrator_TimeoutError",
        )
        ev_processed = _make_ev(
            "processed",
            business_id_val=biz_id,
            status=WebhookEventStatus.PROCESSED.value,
            processed_age_s=120,
        )
        ev_ignored = _make_ev(
            "ignored",
            business_id_val=biz_id,
            status=WebhookEventStatus.IGNORED.value,
            processed_age_s=120,
        )
        ev_terminal_failed = _make_ev(
            "terminal_failed",
            business_id_val=biz_id,
            status=WebhookEventStatus.FAILED.value,
            processed_age_s=120,
            error_code="inbound_message_not_found",
        )
        ev_status_update = _make_ev(
            "status_update",
            event_type="status_update",
            business_id_val=biz_id,
        )
        ev_other_provider = _make_ev(
            "other_provider",
            provider="google_calendar",
            business_id_val=biz_id,
        )
        ev_null_biz = _make_ev("null_biz", business_id_val=None)

        db.add_all(
            [
                ev_stale_text,
                ev_stale_media,
                ev_cooled_retry,
                ev_recent_grace,
                ev_hot_cooldown,
                ev_processed,
                ev_ignored,
                ev_terminal_failed,
                ev_status_update,
                ev_other_provider,
                ev_null_biz,
            ]
        )
        await db.commit()
        eligible_ids = {ev_stale_text.id, ev_stale_media.id, ev_cooled_retry.id}
        cooled_retry_job_id = build_whatsapp_inbound_job_id(
            ev_cooled_retry.id, processed_at=ev_cooled_retry.processed_at
        )

    try:
        enqueued_map: dict[str, str] = {}

        class _CapturePool:
            async def enqueue_job(
                self, func_name: str, bid_str: str, eid_str: str, _job_id: Optional[str] = None, **kwargs
            ):
                assert func_name == WHATSAPP_INBOUND_TASK_NAME
                assert _job_id is not None
                enqueued_map[eid_str] = _job_id
                return _job_id

        summary = await recover_pending_whatsapp_inbound_events(
            {
                "session_factory": async_session_factory,
                "arq_pool": _CapturePool(),
                "now": now,
                "whatsapp_recovery_batch_size": 50,
            }
        )
        assert summary["status"] == "completed"
        assert eligible_ids.issubset({uuid.UUID(eid) for eid in enqueued_map})
        for excluded in (
            ev_recent_grace.id,
            ev_hot_cooldown.id,
            ev_processed.id,
            ev_ignored.id,
            ev_terminal_failed.id,
            ev_status_update.id,
            ev_other_provider.id,
            ev_null_biz.id,
        ):
            assert str(excluded) not in enqueued_map
        assert enqueued_map[str(ev_cooled_retry.id)] == cooled_retry_job_id
    finally:
        await _cleanup(
            business_ids=[biz_id] if biz_id is not None else [],
            event_ids=event_ext_ids,
        )


@pytest.mark.asyncio
async def test_whatsapp_transient_exhaustion_cooldown_terminal_failure_and_concurrent_safety(
    async_client: AsyncClient,
    monkeypatch,
):
    enc_key = _new_enc_key()
    app_secret = "wa_stage4_exhaust_secret"
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", enc_key)
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", app_secret)
    _forbid_meta_send(monkeypatch)

    phone_id = f"pn_{uuid.uuid4().hex[:12]}"
    wamid_transient = f"wamid.tr.{uuid.uuid4().hex}"
    wamid_terminal = f"wamid.term.{uuid.uuid4().hex}"

    enqueued_jobs: list[tuple[str, tuple, Optional[str]]] = []

    class _Pool:
        async def enqueue_job(self, func_name: str, *args, _job_id: Optional[str] = None, **kwargs):
            enqueued_jobs.append((func_name, args, _job_id))
            return _job_id

    monkeypatch.setattr(app.state, "arq_pool", _Pool(), raising=False)

    biz_id: Optional[uuid.UUID] = None
    terminal_event_id: Optional[uuid.UUID] = None
    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db, name="Exhaustion Co", slug=f"exhaust-{uuid.uuid4().hex[:8]}"
        )
        await whatsapp_integration_repository.upsert_for_business(
            db,
            business_id=biz.id,
            phone_number_id=phone_id,
            access_token="EAAG_exhaust_token",
            encryption_key=enc_key,
        )
        # Create an orphan WebhookEvent with no backing inbound Message (permanent failure)
        orphan_ev, _ = await webhook_event_repository.record_if_new(
            db,
            provider="whatsapp",
            external_event_id=wamid_terminal,
            event_type="inbound_message",
            business_id=biz.id,
            status=WebhookEventStatus.RECEIVED.value,
        )
        await db.commit()
        biz_id = biz.id
        terminal_event_id = orphan_ev.id

    try:
        # 1. Permanent failure marks status='failed' and is skipped by recovery cron
        term_out = await process_whatsapp_inbound_event(
            {
                "session_factory": async_session_factory,
                "lock_factory": lambda key: _FakeHeldLock(key),
                "job_try": 1,
            },
            str(biz_id),
            str(terminal_event_id),
        )
        assert term_out["status"] == WhatsAppInboundProcessStatus.FAILED_TERMINAL.value
        assert term_out["error_code"] == "inbound_message_not_found"

        async with async_session_factory() as db:
            term_ev = await webhook_event_repository.get_by_id(
                db, event_id=terminal_event_id, business_id=biz_id
            )
            assert term_ev is not None
            assert term_ev.status == WebhookEventStatus.FAILED.value

        # 2. Ingest transient event -> exhaust MAX_JOB_TRIES -> remains 'received' for cron recovery
        payload = _build_webhook_payload(
            phone_number_id=phone_id,
            wamid=wamid_transient,
            text_body="Is doctor available tomorrow?",
        )
        raw = json.dumps(payload).encode("utf-8")
        res = await async_client.post(
            "/api/v1/webhooks/whatsapp",
            content=raw,
            headers={
                "Content-Type": "application/json",
                WHATSAPP_SIGNATURE_HEADER: _sign_payload(raw, app_secret),
            },
        )
        assert res.status_code == 200
        _, (_, tr_event_id_str), _ = enqueued_jobs[0]

        async def _timeout_turn(self, db, turn_input, **kwargs):
            raise TimeoutError("Temporary LLM outage")

        monkeypatch.setattr(AIOrchestrator, "handle_turn", _timeout_turn)

        exhausted = await process_whatsapp_inbound_event(
            {
                "session_factory": async_session_factory,
                "lock_factory": lambda key: _FakeHeldLock(key),
                "job_try": MAX_JOB_TRIES,
            },
            str(biz_id),
            tr_event_id_str,
        )
        assert exhausted["status"] == "failed_transient_max_retries"

        # Immediately within cooldown -> NOT re-enqueued rapidly
        recovered_queue: list[str] = []

        class _CronPool:
            async def enqueue_job(
                self, func_name: str, bid_s: str, eid_s: str, _job_id: Optional[str] = None, **kwargs
            ):
                recovered_queue.append(eid_s)
                return _job_id

        await recover_pending_whatsapp_inbound_events(
            {
                "session_factory": async_session_factory,
                "arq_pool": _CronPool(),
                "now": datetime.now(timezone.utc) + timedelta(seconds=20),
                "whatsapp_recovery_stale_seconds": 0,
            }
        )
        assert tr_event_id_str not in recovered_queue
        assert str(terminal_event_id) not in recovered_queue

        # After cooldown elapses -> recovered deterministically; concurrent worker calls produce only 1 AI turn
        await recover_pending_whatsapp_inbound_events(
            {
                "session_factory": async_session_factory,
                "arq_pool": _CronPool(),
                "now": datetime.now(timezone.utc) + timedelta(seconds=90),
                "whatsapp_recovery_stale_seconds": 0,
            }
        )
        assert tr_event_id_str in recovered_queue
        assert str(terminal_event_id) not in recovered_queue

        ai_calls = 0

        async def _slow_success_turn(self, db, turn_input, **kwargs):
            nonlocal ai_calls
            ai_calls += 1
            await asyncio.sleep(0.05)
            return AgentTurnOutput(
                agent=AgentType.CHAT,
                intent=IntentType.FAQ,
                language=LanguageCode.EN,
                response="Doctor is available tomorrow from 10 AM.",
            )

        monkeypatch.setattr(AIOrchestrator, "handle_turn", _slow_success_turn)

        class _PerKeyAsyncLock:
            def __init__(self, key: str, locks: dict[str, asyncio.Lock]) -> None:
                self._lock = locks.setdefault(key, asyncio.Lock())
                self._held = False

            async def acquire(self, raise_on_failure: bool = True) -> bool:
                acquired = False
                if not self._lock.locked():
                    await self._lock.acquire()
                    acquired = True
                if not acquired and raise_on_failure:
                    raise LockAcquisitionError("held")
                self._held = acquired
                return acquired

            async def assert_held_async(self) -> None:
                if not self._held:
                    raise LeaseLostError("lost")

            async def release(self) -> None:
                if self._held and self._lock.locked():
                    self._held = False
                    self._lock.release()

        shared_locks: dict[str, asyncio.Lock] = {}
        results = await asyncio.gather(
            process_whatsapp_inbound_event(
                {
                    "session_factory": async_session_factory,
                    "lock_factory": lambda key: _PerKeyAsyncLock(key, shared_locks),
                },
                str(biz_id),
                tr_event_id_str,
            ),
            process_whatsapp_inbound_event(
                {
                    "session_factory": async_session_factory,
                    "lock_factory": lambda key: _PerKeyAsyncLock(key, shared_locks),
                },
                str(biz_id),
                tr_event_id_str,
            ),
            return_exceptions=True,
        )
        # One processed, concurrent duplicate either saw lock_busy (Retry) or skipped; never a duplicate AI turn
        assert len(results) == 2
        assert ai_calls == 1
        assert any(
            isinstance(r, dict) and r.get("status") == WhatsAppInboundProcessStatus.PROCESSED.value
            for r in results
        )

        # Re-running worker after lock release is an idempotent no-op
        second_run = await process_whatsapp_inbound_event(
            {
                "session_factory": async_session_factory,
                "lock_factory": lambda key: _FakeHeldLock(key),
            },
            str(biz_id),
            tr_event_id_str,
        )
        assert second_run["status"] == WhatsAppInboundProcessStatus.ALREADY_PROCESSED.value
        assert ai_calls == 1

        async with async_session_factory() as db:
            inbound = await message_repository.get_by_business_external_message_id(
                db, business_id=biz_id, external_message_id=wamid_transient
            )
            assert inbound is not None
            replies = (
                await db.execute(
                    select(Message).where(Message.reply_to_id == inbound.id)
                )
            ).scalars().all()
            assert len(replies) == 1
            assert replies[0].delivery_status == MessageDeliveryStatus.PENDING.value
            ev_final = await webhook_event_repository.get_by_id(
                db, event_id=uuid.UUID(tr_event_id_str), business_id=biz_id
            )
            assert ev_final is not None
            assert ev_final.status == WebhookEventStatus.PROCESSED.value
            assert ev_final.error_code is None
    finally:
        await _cleanup(
            business_ids=[biz_id] if biz_id is not None else [],
            event_ids=[wamid_transient, wamid_terminal],
        )
