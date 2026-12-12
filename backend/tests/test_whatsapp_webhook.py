"""Focused integration and security tests for Phase 11 Stage 3: WhatsApp Webhooks."""

import base64
import hashlib
import hmac
import json
import logging
import os
import uuid

from httpx import AsyncClient
from pydantic import SecretStr
import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.core.whatsapp_security import (
    MAX_WHATSAPP_WEBHOOK_PAYLOAD_BYTES,
    WHATSAPP_SIGNATURE_HEADER,
)
from app.main import app
from app.models import (
    Business,
    Conversation,
    ConversationChannel,
    Message,
    MessageDeliveryStatus,
    MessageRole,
    WebhookEvent,
    WebhookEventStatus,
)
from app.orchestrator.service import AIOrchestrator
from app.providers.messaging.mock_provider import MockWhatsAppProvider
from app.repositories import (
    business_repository,
    conversation_repository,
    message_repository,
    webhook_event_repository,
    whatsapp_integration_repository,
)
from app.services.whatsapp_webhook_service import (
    WHATSAPP_INBOUND_TASK_NAME,
    build_whatsapp_inbound_job_id,
)

settings = get_settings()


def _new_enc_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")


def _sign_payload(raw_bytes: bytes, app_secret: str) -> str:
    digest = hmac.new(
        app_secret.encode("utf-8"),
        raw_bytes,
        hashlib.sha256,
    ).hexdigest()
    return f"sha256={digest}"


def _configure_webhook_secrets(monkeypatch) -> tuple[str, str, str]:
    enc_key = _new_enc_key()
    app_secret = "test_meta_app_secret_do_not_expose_987654"
    verify_token = "test_meta_verify_token_do_not_expose_123456"
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", SecretStr(enc_key))
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", SecretStr(app_secret))
    monkeypatch.setattr(settings, "WHATSAPP_VERIFY_TOKEN", SecretStr(verify_token))
    return enc_key, app_secret, verify_token


def _build_text_webhook_dict(
    *,
    phone_number_id: str,
    wamid: str,
    from_phone: str = "923001112233",
    body: str = "Assalam o Alaikum, kya timing hai?",
    extra_root: dict | None = None,
) -> dict:
    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "WABA_123456",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {
                                "display_phone_number": "15550109999",
                                "phone_number_id": phone_number_id,
                            },
                            "contacts": [{"wa_id": from_phone, "profile": {"name": "Ali"}}],
                            "messages": [
                                {
                                    "id": wamid,
                                    "from": from_phone,
                                    "timestamp": "1733550000",
                                    "type": "text",
                                    "text": {"body": body},
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }
    if extra_root:
        payload.update(extra_root)
    return payload


async def _cleanup(*, business_ids: list[uuid.UUID], event_ids: list[str]) -> None:
    async with async_session_factory() as db:
        if event_ids:
            rows = (
                await db.execute(
                    select(WebhookEvent).where(
                        WebhookEvent.external_event_id.in_(event_ids)
                    )
                )
            ).scalars().all()
            for row in rows:
                await db.delete(row)
        for bid in business_ids:
            biz = await db.get(Business, bid)
            if biz is not None:
                await db.delete(biz)
        await db.commit()


# ---------------------------------------------------------------------------
# 1. GET Webhook Verification Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_whatsapp_webhook_verification_success_and_failures(
    async_client: AsyncClient,
    monkeypatch,
    caplog,
):
    _, _, verify_token = _configure_webhook_secrets(monkeypatch)
    challenge = "challenge_1158201444"

    # Success
    ok_res = await async_client.get(
        "/api/v1/webhooks/whatsapp",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": verify_token,
            "hub.challenge": challenge,
        },
    )
    assert ok_res.status_code == 200
    assert ok_res.text == challenge
    assert verify_token not in ok_res.text

    # Wrong verify token -> 403, challenge and token withheld
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="agentdesk"):
        bad_tok_res = await async_client.get(
            "/api/v1/webhooks/whatsapp",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": "wrong-token",
                "hub.challenge": challenge,
            },
        )
    assert bad_tok_res.status_code == 403
    assert challenge not in bad_tok_res.text
    assert verify_token not in bad_tok_res.text
    assert verify_token not in caplog.text

    # Invalid mode -> 403
    bad_mode_res = await async_client.get(
        "/api/v1/webhooks/whatsapp",
        params={
            "hub.mode": "unsubscribe",
            "hub.verify_token": verify_token,
            "hub.challenge": challenge,
        },
    )
    assert bad_mode_res.status_code == 403
    assert challenge not in bad_mode_res.text

    # Missing / blank query params -> 400
    for params in (
        {"hub.verify_token": verify_token, "hub.challenge": challenge},
        {"hub.mode": "subscribe", "hub.challenge": challenge},
        {"hub.mode": "subscribe", "hub.verify_token": verify_token},
        {"hub.mode": "subscribe", "hub.verify_token": verify_token, "hub.challenge": "   "},
    ):
        missing_res = await async_client.get("/api/v1/webhooks/whatsapp", params=params)
        assert missing_res.status_code == 400

    # Fail closed when verify token is unset -> 503
    monkeypatch.setattr(settings, "WHATSAPP_VERIFY_TOKEN", None)
    unconfigured_res = await async_client.get(
        "/api/v1/webhooks/whatsapp",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": verify_token,
            "hub.challenge": challenge,
        },
    )
    assert unconfigured_res.status_code == 503


# ---------------------------------------------------------------------------
# 2. POST Signature, Raw Bytes, Size Limit & JSON/Schema Validation Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_post_whatsapp_webhook_signature_and_payload_security(
    async_client: AsyncClient,
    monkeypatch,
    caplog,
):
    _, app_secret, _ = _configure_webhook_secrets(monkeypatch)
    wamid = f"wamid.sig.{uuid.uuid4().hex}"
    phone_id = f"phone_{uuid.uuid4().hex[:10]}"

    # Raw JSON bytes with deliberate extra whitespace to prove HMAC validates exact raw bytes
    payload_dict = _build_text_webhook_dict(phone_number_id=phone_id, wamid=wamid)
    pretty_raw_bytes = json.dumps(payload_dict, indent=4).encode("utf-8")
    compact_raw_bytes = json.dumps(payload_dict, separators=(",", ":")).encode("utf-8")
    assert pretty_raw_bytes != compact_raw_bytes

    try:
        # 1. Missing signature -> 401
        no_sig = await async_client.post(
            "/api/v1/webhooks/whatsapp",
            content=pretty_raw_bytes,
            headers={"Content-Type": "application/json"},
        )
        assert no_sig.status_code == 401

        # 2. Malformed signatures -> 403
        for bad_sig in (
            "invalid",
            "sha1=0123456789abcdef",
            "sha256=nothex",
            "sha256=" + ("a" * 63),
        ):
            bad_fmt = await async_client.post(
                "/api/v1/webhooks/whatsapp",
                content=pretty_raw_bytes,
                headers={
                    "Content-Type": "application/json",
                    WHATSAPP_SIGNATURE_HEADER: bad_sig,
                },
            )
            assert bad_fmt.status_code == 403

        # 3. Signature computed for compact JSON fails when pretty raw bytes are sent -> 403
        compact_sig = _sign_payload(compact_raw_bytes, app_secret)
        mismatch_res = await async_client.post(
            "/api/v1/webhooks/whatsapp",
            content=pretty_raw_bytes,
            headers={
                "Content-Type": "application/json",
                WHATSAPP_SIGNATURE_HEADER: compact_sig,
            },
        )
        assert mismatch_res.status_code == 403

        # 4. Valid signature over exact pretty raw bytes succeeds -> 200
        pretty_sig = _sign_payload(pretty_raw_bytes, app_secret)
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="agentdesk"):
            valid_res = await async_client.post(
                "/api/v1/webhooks/whatsapp",
                content=pretty_raw_bytes,
                headers={
                    "Content-Type": "application/json",
                    WHATSAPP_SIGNATURE_HEADER: pretty_sig,
                },
            )
        assert valid_res.status_code == 200, valid_res.text
        assert app_secret not in valid_res.text
        assert pretty_sig not in valid_res.text
        assert app_secret not in caplog.text
        assert pretty_sig not in caplog.text

        # 5. Oversized payload rejected with 413
        oversized = b"x" * (MAX_WHATSAPP_WEBHOOK_PAYLOAD_BYTES + 1)
        oversized_sig = _sign_payload(oversized, app_secret)
        too_big = await async_client.post(
            "/api/v1/webhooks/whatsapp",
            content=oversized,
            headers={
                "Content-Type": "application/json",
                WHATSAPP_SIGNATURE_HEADER: oversized_sig,
            },
        )
        assert too_big.status_code == 413

        # 6. Signed malformed JSON -> 400 without exposing raw body
        malformed = b'{"object": "whatsapp_business_account", "broken": '
        malformed_res = await async_client.post(
            "/api/v1/webhooks/whatsapp",
            content=malformed,
            headers={
                "Content-Type": "application/json",
                WHATSAPP_SIGNATURE_HEADER: _sign_payload(malformed, app_secret),
            },
        )
        assert malformed_res.status_code == 400
        assert "broken" not in malformed_res.text

        # 7. Signed invalid payload structure -> 422
        for invalid_obj in (
            {"object": "instagram", "entry": [{"id": "1", "changes": []}]},
            {"object": "whatsapp_business_account", "entry": []},
            {
                "object": "whatsapp_business_account",
                "entry": [{"id": "1", "changes": [{"field": "messages", "value": {"messages": []}}]}],
            },
        ):
            raw_invalid = json.dumps(invalid_obj).encode("utf-8")
            bad_struct = await async_client.post(
                "/api/v1/webhooks/whatsapp",
                content=raw_invalid,
                headers={
                    "Content-Type": "application/json",
                    WHATSAPP_SIGNATURE_HEADER: _sign_payload(raw_invalid, app_secret),
                },
            )
            assert bad_struct.status_code == 422

        # 8. Fail closed when WHATSAPP_APP_SECRET is unset -> 503
        monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", None)
        no_secret = await async_client.post(
            "/api/v1/webhooks/whatsapp",
            content=pretty_raw_bytes,
            headers={
                "Content-Type": "application/json",
                WHATSAPP_SIGNATURE_HEADER: pretty_sig,
            },
        )
        assert no_secret.status_code == 503
    finally:
        await _cleanup(business_ids=[], event_ids=[wamid])


# ---------------------------------------------------------------------------
# 3. Tenant Resolution, Deduplication, Event Classification & Zero AI Execution
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_post_whatsapp_webhook_tenant_resolution_dedup_and_classification(
    async_client: AsyncClient,
    monkeypatch,
    caplog,
):
    enc_key, app_secret, _ = _configure_webhook_secrets(monkeypatch)
    phone_a = f"pn_{uuid.uuid4().hex[:12]}"
    wamid_in = f"wamid.in.{uuid.uuid4().hex}"
    wamid_img = f"wamid.img.{uuid.uuid4().hex}"
    wamid_out = f"wamid.out.{uuid.uuid4().hex}"
    wamid_unknown = f"wamid.unk.{uuid.uuid4().hex}"
    created_events = [
        wamid_in,
        wamid_img,
        f"status:{wamid_out}:delivered",
        wamid_unknown,
    ]

    # Ensure orchestrator and outbound messaging provider are NEVER invoked in Stage 3
    async def _forbidden_orchestrator(*args, **kwargs):
        raise AssertionError("AIOrchestrator.handle_turn must not be called in Stage 3")

    async def _forbidden_send_text(*args, **kwargs):
        raise AssertionError("MessagingProvider.send_text must not be called in Stage 3")

    monkeypatch.setattr(AIOrchestrator, "handle_turn", _forbidden_orchestrator)
    monkeypatch.setattr(MockWhatsAppProvider, "send_text", _forbidden_send_text)

    class _FakeArqPool:
        def __init__(self) -> None:
            self.jobs: list[tuple[str, tuple, str | None]] = []
            self.seen_job_ids: set[str] = set()

        async def enqueue_job(self, func_name: str, *args, _job_id: str | None = None, **kwargs):
            if _job_id is not None:
                if _job_id in self.seen_job_ids:
                    return None
                self.seen_job_ids.add(_job_id)
            self.jobs.append((func_name, args, _job_id))
            return _job_id or "mock-job"

    fake_arq = _FakeArqPool()
    monkeypatch.setattr(app.state, "arq_pool", fake_arq, raising=False)

    biz_a_id: uuid.UUID | None = None
    biz_b_id: uuid.UUID | None = None
    conv_a_id: uuid.UUID | None = None
    wa_token = "EAAG_secret_business_a_token_never_log"

    async with async_session_factory() as db:
        biz_a = await business_repository.create_business(
            db,
            name="Clinic Alpha",
            slug=f"clinic-alpha-{uuid.uuid4().hex[:8]}",
        )
        biz_b = await business_repository.create_business(
            db,
            name="Clinic Beta",
            slug=f"clinic-beta-{uuid.uuid4().hex[:8]}",
        )
        await whatsapp_integration_repository.upsert_for_business(
            db,
            business_id=biz_a.id,
            phone_number_id=phone_a,
            access_token=wa_token,
            encryption_key=enc_key,
        )
        conv_a = await conversation_repository.create_conversation(
            db,
            business_id=biz_a.id,
            channel=ConversationChannel.WHATSAPP.value,
            external_contact_id="+923001112233",
        )
        outbound_msg = await message_repository.create_message(
            db,
            conversation_id=conv_a.id,
            business_id=biz_a.id,
            role=MessageRole.ASSISTANT.value,
            content="Your slot is reserved.",
            external_message_id=wamid_out,
            delivery_status=MessageDeliveryStatus.PENDING.value,
        )
        await db.commit()
        biz_a_id = biz_a.id
        biz_b_id = biz_b.id
        conv_a_id = conv_a.id
        outbound_msg_id = outbound_msg.id

    try:
        # 1. Forged payload business_id belonging to biz_b must be ignored; resolve via phone_a -> biz_a
        #    Also include unsupported image message and delivery status callback in one batch
        batch_payload = {
            "object": "whatsapp_business_account",
            "business_id": str(biz_b_id),
            "entry": [
                {
                    "id": "WABA_A",
                    "changes": [
                        {
                            "field": "messages",
                            "value": {
                                "messaging_product": "whatsapp",
                                "business_id": str(biz_b_id),
                                "metadata": {
                                    "display_phone_number": "15550100001",
                                    "phone_number_id": phone_a,
                                },
                                "messages": [
                                    {
                                        "id": wamid_in,
                                        "from": "923001112233",
                                        "timestamp": "1733550100",
                                        "type": "text",
                                        "text": {"body": "Hello Clinic Alpha"},
                                    },
                                    {
                                        "id": wamid_img,
                                        "from": "923001112233",
                                        "timestamp": "1733550105",
                                        "type": "image",
                                    },
                                ],
                                "statuses": [
                                    {
                                        "id": wamid_out,
                                        "status": "delivered",
                                        "timestamp": "1733550200",
                                        "recipient_id": "923001112233",
                                    }
                                ],
                            },
                        },
                        {
                            "field": "account_alerts",
                            "value": None,
                        },
                    ],
                }
            ],
        }
        raw_batch = json.dumps(batch_payload).encode("utf-8")
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="agentdesk"):
            first_res = await async_client.post(
                "/api/v1/webhooks/whatsapp",
                content=raw_batch,
                headers={
                    "Content-Type": "application/json",
                    WHATSAPP_SIGNATURE_HEADER: _sign_payload(raw_batch, app_secret),
                },
            )
        assert first_res.status_code == 200, first_res.text
        body_1 = first_res.json()
        assert body_1 == {
            "status": "ok",
            "processed_events": 3,
            "duplicate_events": 0,
            "inbound_message_events": 1,
            "status_events": 1,
            "ignored_events": 1,
        }
        assert wa_token not in first_res.text
        assert wa_token not in caplog.text
        assert "Hello Clinic Alpha" not in caplog.text

        # Verify persisted classification, inbound messages, conversation reuse, & enqueueing in PostgreSQL
        async with async_session_factory() as db:
            ev_in = await webhook_event_repository.get_by_provider_event_id(
                db, provider="whatsapp", external_event_id=wamid_in
            )
            ev_img = await webhook_event_repository.get_by_provider_event_id(
                db, provider="whatsapp", external_event_id=wamid_img
            )
            ev_status = await webhook_event_repository.get_by_provider_event_id(
                db, provider="whatsapp", external_event_id=f"status:{wamid_out}:delivered"
            )
            inbound_msg_in = await message_repository.get_by_business_external_message_id(
                db, business_id=biz_a_id, external_message_id=wamid_in
            )
            inbound_msg_img = await message_repository.get_by_business_external_message_id(
                db, business_id=biz_a_id, external_message_id=wamid_img
            )
            refreshed_out = await message_repository.get_by_id(
                db, outbound_msg_id, business_id=biz_a_id
            )
            assert ev_in is not None
            assert ev_in.business_id == biz_a_id
            assert ev_in.event_type == "inbound_message"
            assert ev_in.status == WebhookEventStatus.RECEIVED.value

            assert ev_img is not None
            assert ev_img.business_id == biz_a_id
            assert ev_img.event_type == "unsupported_message"
            assert ev_img.status == WebhookEventStatus.RECEIVED.value

            assert inbound_msg_in is not None
            assert inbound_msg_in.conversation_id == conv_a_id
            assert inbound_msg_in.business_id == biz_a_id
            assert inbound_msg_in.role == MessageRole.USER.value
            assert inbound_msg_in.content == "Hello Clinic Alpha"

            assert inbound_msg_img is not None
            assert inbound_msg_img.conversation_id == conv_a_id
            assert inbound_msg_img.business_id == biz_a_id
            assert inbound_msg_img.role == MessageRole.USER.value

            assert fake_arq.jobs == [
                (
                    WHATSAPP_INBOUND_TASK_NAME,
                    (str(biz_a_id), str(ev_in.id)),
                    build_whatsapp_inbound_job_id(ev_in.id),
                ),
                (
                    WHATSAPP_INBOUND_TASK_NAME,
                    (str(biz_a_id), str(ev_img.id)),
                    build_whatsapp_inbound_job_id(ev_img.id),
                ),
            ]

            assert ev_status is not None
            assert ev_status.business_id == biz_a_id
            assert ev_status.event_type == "status_update"
            assert ev_status.status == WebhookEventStatus.PROCESSED.value

            assert refreshed_out is not None
            assert refreshed_out.delivery_status == MessageDeliveryStatus.DELIVERED.value

        # 2. Duplicate delivery of exact same payload -> idempotent duplicate counts & no new jobs
        dup_res = await async_client.post(
            "/api/v1/webhooks/whatsapp",
            content=raw_batch,
            headers={
                "Content-Type": "application/json",
                WHATSAPP_SIGNATURE_HEADER: _sign_payload(raw_batch, app_secret),
            },
        )
        assert dup_res.status_code == 200
        assert dup_res.json() == {
            "status": "ok",
            "processed_events": 0,
            "duplicate_events": 3,
            "inbound_message_events": 0,
            "status_events": 0,
            "ignored_events": 1,
        }
        assert len(fake_arq.jobs) == 2

        # 3. Unknown phone_number_id -> safely ignored, no AI processing, no enqueue
        unknown_payload = _build_text_webhook_dict(
            phone_number_id="unknown_phone_999999",
            wamid=wamid_unknown,
        )
        raw_unknown = json.dumps(unknown_payload).encode("utf-8")
        unk_res = await async_client.post(
            "/api/v1/webhooks/whatsapp",
            content=raw_unknown,
            headers={
                "Content-Type": "application/json",
                WHATSAPP_SIGNATURE_HEADER: _sign_payload(raw_unknown, app_secret),
            },
        )
        assert unk_res.status_code == 200
        assert unk_res.json() == {
            "status": "ok",
            "processed_events": 0,
            "duplicate_events": 0,
            "inbound_message_events": 0,
            "status_events": 0,
            "ignored_events": 1,
        }
        assert len(fake_arq.jobs) == 2
        async with async_session_factory() as db:
            ev_unk = await webhook_event_repository.get_by_provider_event_id(
                db, provider="whatsapp", external_event_id=wamid_unknown
            )
            assert ev_unk is not None
            assert ev_unk.business_id is None
            assert ev_unk.status == WebhookEventStatus.IGNORED.value
            assert ev_unk.error_code == "unknown_phone_number_id"
    finally:
        await _cleanup(
            business_ids=[bid for bid in (biz_a_id, biz_b_id) if bid is not None],
            event_ids=created_events,
        )


@pytest.mark.asyncio
async def test_post_whatsapp_webhook_creates_active_conversation_and_commits_before_enqueue(
    async_client: AsyncClient,
    monkeypatch,
):
    enc_key, app_secret, _ = _configure_webhook_secrets(monkeypatch)
    phone_id = f"pn_{uuid.uuid4().hex[:12]}"
    wamid_1 = f"wamid.conv1.{uuid.uuid4().hex}"
    wamid_2 = f"wamid.conv2.{uuid.uuid4().hex}"
    customer_digits = "923009998877"

    commit_verified_events: list[tuple[str, bool, bool]] = []

    class _VerifyingArqPool:
        async def enqueue_job(
            self,
            func_name: str,
            business_id_str: str,
            event_id_str: str,
            _job_id: str | None = None,
            **kwargs,
        ):
            assert func_name == WHATSAPP_INBOUND_TASK_NAME
            async with async_session_factory() as observer_db:
                ev = await webhook_event_repository.get_by_id(
                    observer_db,
                    event_id=uuid.UUID(event_id_str),
                    business_id=uuid.UUID(business_id_str),
                )
                msg = (
                    await message_repository.get_by_business_external_message_id(
                        observer_db,
                        business_id=uuid.UUID(business_id_str),
                        external_message_id=ev.external_event_id,
                    )
                    if ev is not None
                    else None
                )
                commit_verified_events.append((event_id_str, ev is not None, msg is not None))

    monkeypatch.setattr(app.state, "arq_pool", _VerifyingArqPool(), raising=False)

    biz_id: uuid.UUID | None = None
    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db,
            name="Dental Care",
            slug=f"dental-care-{uuid.uuid4().hex[:8]}",
        )
        await whatsapp_integration_repository.upsert_for_business(
            db,
            business_id=biz.id,
            phone_number_id=phone_id,
            access_token="EAAG_test_token",
            encryption_key=enc_key,
        )
        await db.commit()
        biz_id = biz.id

    try:
        for idx, (wamid, text_body) in enumerate(
            [
                (wamid_1, "Assalam o alaikum, timings kya hain?"),
                (wamid_2, "Kal subah 10 baje ka slot hai?"),
            ],
            start=1,
        ):
            payload = _build_text_webhook_dict(
                phone_number_id=phone_id,
                wamid=wamid,
                from_phone=customer_digits,
                body=text_body,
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
            assert res.status_code == 200, f"turn {idx} failed: {res.text}"

        assert len(commit_verified_events) == 2
        assert all(ev_ok and msg_ok for _, ev_ok, msg_ok in commit_verified_events)

        async with async_session_factory() as db:
            convs = (
                await db.execute(
                    select(Conversation).where(
                        Conversation.business_id == biz_id,
                        Conversation.channel == ConversationChannel.WHATSAPP.value,
                        Conversation.external_contact_id == f"+{customer_digits}",
                    )
                )
            ).scalars().all()
            assert len(convs) == 1

            msgs = await message_repository.get_messages_for_conversation(
                db,
                conversation_id=convs[0].id,
                business_id=biz_id,
            )
            assert [m.external_message_id for m in msgs] == [wamid_1, wamid_2]
    finally:
        await _cleanup(
            business_ids=[biz_id] if biz_id is not None else [],
            event_ids=[wamid_1, wamid_2],
        )


@pytest.mark.asyncio
async def test_post_whatsapp_webhook_duplicate_requeues_only_unprocessed_received_events(
    async_client: AsyncClient,
    monkeypatch,
):
    enc_key, app_secret, _ = _configure_webhook_secrets(monkeypatch)
    phone_id = f"pn_{uuid.uuid4().hex[:12]}"
    wamid = f"wamid.duprecover.{uuid.uuid4().hex}"

    enqueued: list[tuple[str, tuple, str | None]] = []

    class _FailingThenHealthyPool:
        def __init__(self) -> None:
            self.fail = True

        async def enqueue_job(self, func_name: str, *args, _job_id: str | None = None, **kwargs):
            if self.fail:
                raise ConnectionError("Redis offline during initial delivery")
            enqueued.append((func_name, args, _job_id))
            return _job_id or "ok"

    pool = _FailingThenHealthyPool()
    monkeypatch.setattr(app.state, "arq_pool", pool, raising=False)

    biz_id: uuid.UUID | None = None
    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db,
            name="Retry Duplicate Biz",
            slug=f"retry-dup-{uuid.uuid4().hex[:8]}",
        )
        await whatsapp_integration_repository.upsert_for_business(
            db,
            business_id=biz.id,
            phone_number_id=phone_id,
            access_token="EAAG_test_token",
            encryption_key=enc_key,
        )
        await db.commit()
        biz_id = biz.id

    try:
        payload = _build_text_webhook_dict(
            phone_number_id=phone_id,
            wamid=wamid,
            body="Need appointment help",
        )
        raw = json.dumps(payload).encode("utf-8")
        sig = _sign_payload(raw, app_secret)

        # 1. Initial delivery: commit succeeds, enqueue_job fails -> returns 200 OK with event 'received'
        res1 = await async_client.post(
            "/api/v1/webhooks/whatsapp",
            content=raw,
            headers={"Content-Type": "application/json", WHATSAPP_SIGNATURE_HEADER: sig},
        )
        assert res1.status_code == 200
        assert res1.json()["processed_events"] == 1
        assert enqueued == []

        # 2. Redis recovers and Meta retries same webhook -> duplicate path re-enqueues eligible 'received' event
        pool.fail = False
        res2 = await async_client.post(
            "/api/v1/webhooks/whatsapp",
            content=raw,
            headers={"Content-Type": "application/json", WHATSAPP_SIGNATURE_HEADER: sig},
        )
        assert res2.status_code == 200
        assert res2.json()["duplicate_events"] == 1
        assert res2.json()["processed_events"] == 0
        assert len(enqueued) == 1

        async with async_session_factory() as db:
            ev = await webhook_event_repository.get_by_provider_event_id(
                db, provider="whatsapp", external_event_id=wamid
            )
            assert ev is not None
            assert enqueued[0] == (
                WHATSAPP_INBOUND_TASK_NAME,
                (str(biz_id), str(ev.id)),
                build_whatsapp_inbound_job_id(ev.id),
            )
            # Mark event processed; subsequent duplicate deliveries must NOT enqueue again
            await webhook_event_repository.mark_status(
                db,
                event_id=ev.id,
                business_id=biz_id,
                status=WebhookEventStatus.PROCESSED.value,
            )
            await db.commit()

        enqueued.clear()
        res3 = await async_client.post(
            "/api/v1/webhooks/whatsapp",
            content=raw,
            headers={"Content-Type": "application/json", WHATSAPP_SIGNATURE_HEADER: sig},
        )
        assert res3.status_code == 200
        assert enqueued == []
    finally:
        await _cleanup(
            business_ids=[biz_id] if biz_id is not None else [],
            event_ids=[wamid],
        )


@pytest.mark.asyncio
async def test_whatsapp_webhook_rate_limit_preserves_normal_delivery_429_and_fail_closed_503(
    async_client: AsyncClient,
    monkeypatch,
):
    """POST /webhooks/whatsapp preserves normal traffic under default limits, returns 429 on bursts, and fails closed 503."""
    from unittest.mock import MagicMock, patch
    from redis.exceptions import ConnectionError as RedisConnectionError

    assert settings.WHATSAPP_WEBHOOK_RATE_LIMIT_IP >= 100
    enc_key, app_secret, verify_token = _configure_webhook_secrets(monkeypatch)
    monkeypatch.setattr(settings, "WHATSAPP_WEBHOOK_RATE_LIMIT_IP", 3)
    monkeypatch.setattr(settings, "WHATSAPP_WEBHOOK_RATE_LIMIT_WINDOW_SECONDS", 60)

    phone_id = f"pn_rl_{uuid.uuid4().hex[:10]}"
    enqueued: list = []

    class _FakePool:
        async def enqueue_job(self, task_name, *args, _job_id=None, **kwargs):
            enqueued.append((task_name, args, _job_id))
            return object()

    monkeypatch.setattr(app.state, "arq_pool", _FakePool(), raising=False)

    biz_id = None
    event_ids: list[str] = []
    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db,
            name="Webhook Rate Limit Biz",
            slug=f"wh-rl-{uuid.uuid4().hex[:8]}",
        )
        await whatsapp_integration_repository.upsert_for_business(
            db,
            business_id=biz.id,
            phone_number_id=phone_id,
            access_token="EAAG_test_token",
            encryption_key=enc_key,
        )
        await db.commit()
        biz_id = biz.id

    try:
        for i in range(3):
            wamid = f"wamid.rl.{i}.{uuid.uuid4().hex[:10]}"
            event_ids.append(wamid)
            payload = _build_text_webhook_dict(
                phone_number_id=phone_id,
                wamid=wamid,
                body=f"Legitimate message {i}",
            )
            raw = json.dumps(payload).encode("utf-8")
            sig = _sign_payload(raw, app_secret)
            res = await async_client.post(
                "/api/v1/webhooks/whatsapp",
                content=raw,
                headers={"Content-Type": "application/json", WHATSAPP_SIGNATURE_HEADER: sig},
            )
            assert res.status_code == 200, res.text
            assert res.json()["processed_events"] == 1

        # 4th request exceeds test IP limit -> 429 with Retry-After, no DB/orchestrator processing
        wamid_4 = f"wamid.rl.4.{uuid.uuid4().hex[:10]}"
        raw_4 = json.dumps(
            _build_text_webhook_dict(phone_number_id=phone_id, wamid=wamid_4, body="Burst flood")
        ).encode("utf-8")
        sig_4 = _sign_payload(raw_4, app_secret)
        res_429 = await async_client.post(
            "/api/v1/webhooks/whatsapp",
            content=raw_4,
            headers={"Content-Type": "application/json", WHATSAPP_SIGNATURE_HEADER: sig_4},
        )
        assert res_429.status_code == 429
        assert int(res_429.headers["Retry-After"]) >= 1
        assert app_secret not in res_429.text

        # GET verification challenge must remain unaffected when POST budget is exhausted
        res_get = await async_client.get(
            "/api/v1/webhooks/whatsapp",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": verify_token,
                "hub.challenge": "challenge_ok_123",
            },
        )
        assert res_get.status_code == 200
        assert res_get.text == "challenge_ok_123"

        # Redis unavailability -> fail-closed sanitized 503 with Retry-After: 5
        broken_redis = MagicMock()

        async def _broken_eval(*args, **kwargs):
            raise RedisConnectionError("redis://internal-redis-secret:6379/0 unreachable")

        broken_redis.eval = _broken_eval
        with patch("app.core.rate_limit.get_redis_client", return_value=broken_redis):
            res_503 = await async_client.post(
                "/api/v1/webhooks/whatsapp",
                content=raw_4,
                headers={"Content-Type": "application/json", WHATSAPP_SIGNATURE_HEADER: sig_4},
            )
        assert res_503.status_code == 503
        assert res_503.headers.get("Retry-After") == "5"
        assert "internal-redis-secret" not in res_503.text
        assert "6379" not in res_503.text
    finally:
        await _cleanup(
            business_ids=[biz_id] if biz_id is not None else [],
            event_ids=event_ids,
        )
