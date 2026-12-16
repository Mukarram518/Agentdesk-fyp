"""Focused API, security, and tenant isolation tests for Phase 11 Stage 6: Owner WhatsApp Integration APIs."""

import base64
import logging
import os
from typing import Optional, Tuple
import uuid

import httpx
from httpx import AsyncClient
from pydantic import SecretStr
import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.core.encryption import decrypt_secret
from app.models import (
    Business,
    BusinessMember,
    Conversation,
    ConversationChannel,
    MemberRole,
    Message,
    MessageDeliveryStatus,
    MessageRole,
    WebhookEvent,
    WebhookEventStatus,
    WhatsAppIntegration,
)
from app.providers.messaging.factory import clear_whatsapp_provider_cache
from app.providers.messaging.whatsapp_provider import MetaWhatsAppProvider
from app.repositories import (
    business_repository,
    conversation_repository,
    message_repository,
    webhook_event_repository,
    whatsapp_integration_repository,
)
from app.services.whatsapp_integration_service import whatsapp_integration_service
from tests.conftest import verify_test_user_email

settings = get_settings()


def _new_enc_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")


async def _create_user_and_token(
    async_client: AsyncClient,
    *,
    name: str,
) -> Tuple[uuid.UUID, str]:
    email = f"wa_owner_{uuid.uuid4().hex[:8]}@example.com"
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
    token = login.cookies[settings.SESSION_COOKIE_NAME]
    async_client.cookies.clear()
    return user_id, token


async def _create_owner_business(
    async_client: AsyncClient,
    *,
    owner_name: str,
    business_name: str,
) -> Tuple[uuid.UUID, str, uuid.UUID]:
    user_id, token = await _create_user_and_token(async_client, name=owner_name)
    res = await async_client.post(
        "/api/v1/businesses",
        headers={"Authorization": f"Bearer {token}"},
        json={"name": business_name},
    )
    assert res.status_code == 201, res.text
    biz_id = uuid.UUID(res.json()["id"])
    return user_id, token, biz_id


async def _cleanup(business_ids: list[uuid.UUID], event_ids: list[str] | None = None) -> None:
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
# 1. Owner Authorization & RBAC
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_whatsapp_integration_endpoints_require_authenticated_owner(
    async_client: AsyncClient,
):
    # Unauthenticated requests rejected with 401
    for method, path in (
        ("GET", "/api/v1/integrations/whatsapp/status"),
        ("POST", "/api/v1/integrations/whatsapp/connect"),
        ("POST", "/api/v1/integrations/whatsapp/disconnect"),
    ):
        res = await async_client.request(method, path)
        assert res.status_code == 401

    # Authenticated user with no active business -> 404
    _, lonely_token = await _create_user_and_token(async_client, name="No Biz User")
    lonely_status = await async_client.get(
        "/api/v1/integrations/whatsapp/status",
        headers={"Authorization": f"Bearer {lonely_token}"},
    )
    assert lonely_status.status_code == 404

    # Non-owner business member -> 403
    _, owner_token, biz_id = await _create_owner_business(
        async_client,
        owner_name="Owner One",
        business_name="RBAC Clinic",
    )
    member_id, member_token = await _create_user_and_token(
        async_client, name="Staff Member"
    )
    async with async_session_factory() as db:
        db.add(
            BusinessMember(
                business_id=biz_id,
                user_id=member_id,
                role=MemberRole.MEMBER.value,
            )
        )
        await db.commit()

    try:
        member_headers = {"Authorization": f"Bearer {member_token}"}
        assert (
            await async_client.get(
                "/api/v1/integrations/whatsapp/status",
                headers=member_headers,
            )
        ).status_code == 403
        assert (
            await async_client.post(
                "/api/v1/integrations/whatsapp/connect",
                headers=member_headers,
                json={
                    "phone_number_id": "109876543210",
                    "access_token": "EAAG_member_cannot_connect_token",
                },
            )
        ).status_code == 403
        assert (
            await async_client.post(
                "/api/v1/integrations/whatsapp/disconnect",
                headers=member_headers,
            )
        ).status_code == 403
        assert (
            await async_client.get(
                "/api/v1/integrations/whatsapp/status",
                headers={"Authorization": f"Bearer {owner_token}"},
            )
        ).status_code == 200
    finally:
        await _cleanup([biz_id])


# ---------------------------------------------------------------------------
# 2. Connect -> Status -> Disconnect Lifecycle, Encryption & Secret Protection
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_whatsapp_connect_status_disconnect_lifecycle_and_secret_protection(
    async_client: AsyncClient,
    monkeypatch,
    caplog,
):
    enc_key = _new_enc_key()
    app_secret = "wa_super_secret_app_secret_999"
    verify_token = "wa_super_secret_verify_token_999"
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", enc_key)
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", SecretStr(app_secret))
    monkeypatch.setattr(settings, "WHATSAPP_VERIFY_TOKEN", SecretStr(verify_token))
    monkeypatch.setattr(settings, "WHATSAPP_PROVIDER", "meta")
    clear_whatsapp_provider_cache()

    _, owner_token, biz_id = await _create_owner_business(
        async_client,
        owner_name="Alpha Owner",
        business_name="Alpha Dental",
    )
    headers = {"Authorization": f"Bearer {owner_token}"}
    phone_id = f"pn_{uuid.uuid4().hex[:12]}"
    waba_id = f"waba_{uuid.uuid4().hex[:10]}"
    raw_token = "EAAG_live_style_token_must_never_leak_12345"
    hist_wamid = f"wamid.hist.{uuid.uuid4().hex}"

    try:
        # 1. Initial status is disconnected and never leaks app secrets
        init_res = await async_client.get(
            "/api/v1/integrations/whatsapp/status",
            headers=headers,
        )
        assert init_res.status_code == 200, init_res.text
        init_body = init_res.json()
        assert init_body["connected"] is False
        assert init_body["is_enabled"] is False
        assert init_body["has_access_token"] is False
        assert init_body["whatsapp_provider"] == "meta"
        assert init_body["webhook_configured"] is True
        assert app_secret not in init_res.text
        assert verify_token not in init_res.text
        assert enc_key not in init_res.text

        # 2. Connect validates via read-only Meta Graph GET (no POST /messages), saves encrypted token
        meta_calls: list[tuple[str, str, Optional[str]]] = []

        def _meta_validation_handler(request: httpx.Request) -> httpx.Response:
            meta_calls.append(
                (request.method, str(request.url), request.headers.get("Authorization"))
            )
            assert request.method == "GET"
            assert "/messages" not in str(request.url)
            return httpx.Response(
                200,
                json={
                    "id": phone_id,
                    "display_phone_number": "+92 300 1234567",
                    "verified_name": "Alpha Dental",
                },
            )

        monkeypatch.setattr(
            whatsapp_integration_service,
            "provider_factory",
            lambda cfg: MetaWhatsAppProvider(
                api_version="v27.0",
                encryption_key=enc_key,
                transport=httpx.MockTransport(_meta_validation_handler),
            ),
        )

        caplog.clear()
        with caplog.at_level(logging.INFO, logger="agentdesk"):
            conn_res = await async_client.post(
                "/api/v1/integrations/whatsapp/connect",
                headers=headers,
                json={
                    "phone_number_id": phone_id,
                    "waba_id": waba_id,
                    "display_phone_number": "+92 300 1234567",
                    "access_token": raw_token,
                },
            )
        assert conn_res.status_code == 200, conn_res.text
        assert len(meta_calls) == 1
        assert meta_calls[0][0] == "GET"
        assert f"/v27.0/{phone_id}" in meta_calls[0][1]
        assert "fields=id" in meta_calls[0][1]
        assert meta_calls[0][2] == f"Bearer {raw_token}"
        conn_body = conn_res.json()
        assert conn_body["connected"] is True
        assert conn_body["is_enabled"] is True
        assert conn_body["has_access_token"] is True
        assert conn_body["phone_number_id"] == phone_id
        assert conn_body["waba_id"] == waba_id
        assert conn_body["display_phone_number"] == "+92 300 1234567"
        assert conn_body["whatsapp_provider"] == "meta"
        assert "access_token" not in conn_body
        assert "encrypted_access_token" not in conn_body
        assert raw_token not in conn_res.text
        assert raw_token not in caplog.text
        assert app_secret not in conn_res.text
        assert verify_token not in conn_res.text

        # Verify DB stores ciphertext bound to business_id, never plaintext
        async with async_session_factory() as db:
            row = (
                await db.execute(
                    select(WhatsAppIntegration).where(
                        WhatsAppIntegration.business_id == biz_id
                    )
                )
            ).scalar_one()
            assert row.encrypted_access_token is not None
            assert row.encrypted_access_token != raw_token
            assert row.encrypted_access_token.startswith("v1:")
            assert (
                decrypt_secret(
                    row.encrypted_access_token,
                    business_id=biz_id,
                    encryption_key=enc_key,
                )
                == raw_token
            )

            # Seed historical conversation, messages, and webhook event to verify preservation
            conv = await conversation_repository.create_conversation(
                db,
                business_id=biz_id,
                channel=ConversationChannel.WHATSAPP.value,
                external_contact_id="+923009991122",
            )
            msg = await message_repository.create_message(
                db,
                conversation_id=conv.id,
                business_id=biz_id,
                role=MessageRole.ASSISTANT.value,
                content="Historical WhatsApp reply",
                external_message_id=f"wamid.out.{uuid.uuid4().hex}",
                delivery_status=MessageDeliveryStatus.DELIVERED.value,
            )
            ev, _ = await webhook_event_repository.record_if_new(
                db,
                provider="whatsapp",
                external_event_id=hist_wamid,
                event_type="inbound_message",
                business_id=biz_id,
                status=WebhookEventStatus.PROCESSED.value,
            )
            await db.commit()
            conv_id = conv.id
            msg_id = msg.id
            ev_id = ev.id

        # 3. GET /status reflects connected metadata without any tokens
        status_res = await async_client.get(
            "/api/v1/integrations/whatsapp/status",
            headers=headers,
        )
        assert status_res.status_code == 200
        status_body = status_res.json()
        assert status_body["connected"] is True
        assert status_body["phone_number_id"] == phone_id
        assert status_body["waba_id"] == waba_id
        assert "access_token" not in status_body
        assert "encrypted_access_token" not in status_body
        assert raw_token not in status_res.text

        # 4. POST /disconnect disables integration, wipes stored token, preserves history
        disc_res = await async_client.post(
            "/api/v1/integrations/whatsapp/disconnect",
            headers=headers,
        )
        assert disc_res.status_code == 200, disc_res.text
        disc_body = disc_res.json()
        assert disc_body["connected"] is False
        assert disc_body["is_enabled"] is False
        assert disc_body["disconnected"] is True
        assert disc_body["has_access_token"] is False

        async with async_session_factory() as db:
            row_after = (
                await db.execute(
                    select(WhatsAppIntegration).where(
                        WhatsAppIntegration.business_id == biz_id
                    )
                )
            ).scalar_one()
            assert row_after.is_enabled is False
            assert row_after.encrypted_access_token is None
            assert row_after.connected_at is None

            # Outbound credentials & webhook lookup fail closed while disabled
            assert (
                await whatsapp_integration_repository.get_credentials_by_business_id(
                    db, business_id=biz_id, only_enabled=True
                )
            ) is None
            assert (
                await whatsapp_integration_repository.get_by_phone_number_id(
                    db, phone_number_id=phone_id, only_enabled=True
                )
            ) is None

            # Historical data remains intact
            assert await conversation_repository.get_by_id(db, biz_id, conv_id) is not None
            saved_msg = await message_repository.get_by_id(db, msg_id, business_id=biz_id)
            assert saved_msg is not None
            assert saved_msg.delivery_status == MessageDeliveryStatus.DELIVERED.value
            assert await webhook_event_repository.get_by_id(db, event_id=ev_id, business_id=biz_id) is not None

        # Idempotent repeat disconnect succeeds cleanly
        disc_again = await async_client.post(
            "/api/v1/integrations/whatsapp/disconnect",
            headers=headers,
        )
        assert disc_again.status_code == 200
        assert disc_again.json()["disconnected"] is True
    finally:
        clear_whatsapp_provider_cache()
        await _cleanup([biz_id], [hist_wamid])


# ---------------------------------------------------------------------------
# 3. Validation, Client Tampering, Provider Misconfiguration & Anti-Hijacking
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_whatsapp_connect_rejects_invalid_inputs_tampering_and_misconfig(
    async_client: AsyncClient,
    monkeypatch,
):
    enc_key = _new_enc_key()
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", enc_key)
    monkeypatch.setattr(settings, "WHATSAPP_PROVIDER", "mock")
    clear_whatsapp_provider_cache()

    _, owner_a_token, biz_a_id = await _create_owner_business(
        async_client,
        owner_name="Owner A",
        business_name="Business A",
    )
    _, owner_b_token, biz_b_id = await _create_owner_business(
        async_client,
        owner_name="Owner B",
        business_name="Business B",
    )
    headers_a = {"Authorization": f"Bearer {owner_a_token}"}
    headers_b = {"Authorization": f"Bearer {owner_b_token}"}

    try:
        # 1. Tampered frontend business_id or app secrets rejected (extra='forbid' -> 422)
        tampered = await async_client.post(
            "/api/v1/integrations/whatsapp/connect",
            headers=headers_a,
            json={
                "business_id": str(biz_b_id),
                "phone_number_id": "1234567890",
                "access_token": "EAAG_valid_token_string_12345",
            },
        )
        assert tampered.status_code == 422

        secret_tamper = await async_client.post(
            "/api/v1/integrations/whatsapp/connect",
            headers=headers_a,
            json={
                "phone_number_id": "1234567890",
                "access_token": "EAAG_valid_token_string_12345",
                "app_secret": "injected_secret",
            },
        )
        assert secret_tamper.status_code == 422

        # 2. Invalid phone_number_id, waba_id, display_phone_number, and access_token rejected (422)
        for bad_payload in (
            {"phone_number_id": "../bad", "access_token": "EAAG_valid_token_12345"},
            {"phone_number_id": "1234567890", "waba_id": "bad/id", "access_token": "EAAG_valid_token_12345"},
            {"phone_number_id": "1234567890", "display_phone_number": "not-a-phone", "access_token": "EAAG_valid_token_12345"},
            {"phone_number_id": "1234567890", "access_token": "short"},
            {"phone_number_id": "1234567890", "access_token": "EAAG token with spaces"},
        ):
            bad_res = await async_client.post(
                "/api/v1/integrations/whatsapp/connect",
                headers=headers_a,
                json=bad_payload,
            )
            assert bad_res.status_code == 422

        # 3. Missing ENCRYPTION_KEY fails closed with sanitized 503
        monkeypatch.setattr(settings, "ENCRYPTION_KEY", None)
        no_enc = await async_client.post(
            "/api/v1/integrations/whatsapp/connect",
            headers=headers_a,
            json={
                "phone_number_id": "1234567890",
                "access_token": "EAAG_secret_never_echoed_999",
            },
        )
        assert no_enc.status_code == 503
        assert "EAAG_secret_never_echoed_999" not in no_enc.text
        monkeypatch.setattr(settings, "ENCRYPTION_KEY", enc_key)

        # 4. Invalid WHATSAPP_PROVIDER fails closed via provider abstraction (503)
        monkeypatch.setattr(settings, "WHATSAPP_PROVIDER", "unsupported_provider")
        clear_whatsapp_provider_cache()
        bad_prov = await async_client.post(
            "/api/v1/integrations/whatsapp/connect",
            headers=headers_a,
            json={
                "phone_number_id": "1234567890",
                "access_token": "EAAG_secret_never_echoed_999",
            },
        )
        assert bad_prov.status_code == 503
        assert "EAAG_secret_never_echoed_999" not in bad_prov.text
        monkeypatch.setattr(settings, "WHATSAPP_PROVIDER", "mock")
        clear_whatsapp_provider_cache()

        # 5. Tenant A connects phone_shared; Tenant B attempting to hijack it gets 409 Conflict
        shared_phone_id = f"pn_{uuid.uuid4().hex[:12]}"
        ok_a = await async_client.post(
            "/api/v1/integrations/whatsapp/connect",
            headers=headers_a,
            json={
                "phone_number_id": shared_phone_id,
                "access_token": "EAAG_owner_a_secret_token_12345",
            },
        )
        assert ok_a.status_code == 200

        hijack_b = await async_client.post(
            "/api/v1/integrations/whatsapp/connect",
            headers=headers_b,
            json={
                "phone_number_id": shared_phone_id,
                "access_token": "EAAG_owner_b_hijack_token_12345",
            },
        )
        assert hijack_b.status_code == 409

        # Tenant B's status remains disconnected and disconnect does not affect Tenant A
        status_b = await async_client.get(
            "/api/v1/integrations/whatsapp/status",
            headers=headers_b,
        )
        assert status_b.status_code == 200
        assert status_b.json()["connected"] is False

        disc_b = await async_client.post(
            "/api/v1/integrations/whatsapp/disconnect",
            headers=headers_b,
        )
        assert disc_b.status_code == 200

        status_a = await async_client.get(
            "/api/v1/integrations/whatsapp/status",
            headers=headers_a,
        )
        assert status_a.status_code == 200
        assert status_a.json()["connected"] is True
        assert status_a.json()["phone_number_id"] == shared_phone_id
    finally:
        clear_whatsapp_provider_cache()
        await _cleanup([biz_a_id, biz_b_id])


# ---------------------------------------------------------------------------
# 4. Read-Only Meta Credential Validation Failure & Partial-State Safety Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case_name,meta_status,meta_json,raise_exc,expected_http",
    [
        (
            "expired_token_401",
            401,
            {"error": {"message": "Error validating access token", "type": "OAuthException", "code": 190}},
            None,
            401,
        ),
        (
            "insufficient_permissions_403",
            403,
            {"error": {"message": "Permissions error", "type": "OAuthException", "code": 200}},
            None,
            403,
        ),
        (
            "invalid_phone_id_400",
            400,
            {"error": {"message": "Object with ID does not exist", "type": "GraphMethodException", "code": 100}},
            None,
            400,
        ),
        (
            "mismatched_phone_id",
            200,
            {"id": "different_phone_id_9999", "display_phone_number": "+92 300 1234567"},
            None,
            400,
        ),
        (
            "mismatched_display_phone",
            200,
            {"id": "__TARGET_PHONE__", "display_phone_number": "+1 650 555 0000"},
            None,
            400,
        ),
        (
            "rate_limited_429",
            429,
            {"error": {"code": 4, "type": "OAuthException"}},
            None,
            429,
        ),
        (
            "meta_server_503",
            503,
            {"error": {"message": "Internal Meta outage SECRET_DETAIL"}},
            None,
            503,
        ),
        (
            "provider_timeout_504",
            0,
            None,
            "timeout",
            504,
        ),
    ],
)
async def test_whatsapp_meta_credential_validation_rejects_and_never_leaves_partial_connection(
    async_client: AsyncClient,
    monkeypatch,
    caplog,
    case_name: str,
    meta_status: int,
    meta_json: Optional[dict],
    raise_exc: Optional[str],
    expected_http: int,
):
    enc_key = _new_enc_key()
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", enc_key)
    monkeypatch.setattr(settings, "WHATSAPP_PROVIDER", "meta")
    clear_whatsapp_provider_cache()

    _, owner_token, biz_id = await _create_owner_business(
        async_client,
        owner_name=f"Owner {case_name}",
        business_name=f"Biz {case_name}",
    )
    headers = {"Authorization": f"Bearer {owner_token}"}
    phone_id = f"pn_{uuid.uuid4().hex[:12]}"
    secret_token = f"EAAG_secret_probe_{case_name}_never_leak"

    def _handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert "/messages" not in str(request.url)
        if raise_exc == "timeout":
            raise httpx.ReadTimeout("Meta Graph timed out", request=request)
        payload = dict(meta_json or {})
        if payload.get("id") == "__TARGET_PHONE__":
            payload["id"] = phone_id
        return httpx.Response(meta_status, json=payload)

    monkeypatch.setattr(
        whatsapp_integration_service,
        "provider_factory",
        lambda cfg: MetaWhatsAppProvider(
            api_version="v27.0",
            encryption_key=enc_key,
            transport=httpx.MockTransport(_handler),
        ),
    )

    try:
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="agentdesk"):
            res = await async_client.post(
                "/api/v1/integrations/whatsapp/connect",
                headers=headers,
                json={
                    "phone_number_id": phone_id,
                    "display_phone_number": "+92 300 1112233",
                    "access_token": secret_token,
                },
            )
        assert res.status_code == expected_http, res.text
        assert secret_token not in res.text
        assert secret_token not in caplog.text
        assert f"Bearer {secret_token}" not in caplog.text
        assert "SECRET_DETAIL" not in res.text

        # Zero partial connection row persisted
        async with async_session_factory() as db:
            row = (
                await db.execute(
                    select(WhatsAppIntegration).where(
                        WhatsAppIntegration.business_id == biz_id
                    )
                )
            ).scalar_one_or_none()
            assert row is None

        status_res = await async_client.get(
            "/api/v1/integrations/whatsapp/status",
            headers=headers,
        )
        assert status_res.status_code == 200
        assert status_res.json()["connected"] is False
        assert status_res.json()["has_access_token"] is False
    finally:
        clear_whatsapp_provider_cache()
        await _cleanup([biz_id])


@pytest.mark.asyncio
async def test_whatsapp_failed_reconnect_preserves_existing_connected_integration_and_enriches_display_phone(
    async_client: AsyncClient,
    monkeypatch,
):
    enc_key = _new_enc_key()
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", enc_key)
    monkeypatch.setattr(settings, "WHATSAPP_PROVIDER", "meta")
    clear_whatsapp_provider_cache()

    _, owner_token, biz_id = await _create_owner_business(
        async_client,
        owner_name="Reconnect Owner",
        business_name="Reconnect Clinic",
    )
    headers = {"Authorization": f"Bearer {owner_token}"}
    good_phone_id = f"pn_good_{uuid.uuid4().hex[:10]}"
    good_token = "EAAG_good_existing_token_12345"
    bad_phone_id = f"pn_bad_{uuid.uuid4().hex[:10]}"
    bad_token = "EAAG_bad_reconnect_token_12345"

    state = {"mode": "good"}

    def _handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        if state["mode"] == "good":
            return httpx.Response(
                200,
                json={
                    "id": good_phone_id,
                    "display_phone_number": "+92 300 5556677",
                    "verified_name": "Reconnect Clinic",
                },
            )
        return httpx.Response(
            401,
            json={"error": {"code": 190, "type": "OAuthException"}},
        )

    monkeypatch.setattr(
        whatsapp_integration_service,
        "provider_factory",
        lambda cfg: MetaWhatsAppProvider(
            api_version="v27.0",
            encryption_key=enc_key,
            transport=httpx.MockTransport(_handler),
        ),
    )

    try:
        # 1. Valid connect (omits display_phone_number; enriched safely from verified Meta record)
        ok_res = await async_client.post(
            "/api/v1/integrations/whatsapp/connect",
            headers=headers,
            json={
                "phone_number_id": good_phone_id,
                "access_token": good_token,
            },
        )
        assert ok_res.status_code == 200, ok_res.text
        assert ok_res.json()["display_phone_number"] == "+92 300 5556677"

        # 2. Failed reconnect with expired token must NOT alter or disable existing working credentials
        state["mode"] = "bad"
        fail_res = await async_client.post(
            "/api/v1/integrations/whatsapp/connect",
            headers=headers,
            json={
                "phone_number_id": bad_phone_id,
                "access_token": bad_token,
            },
        )
        assert fail_res.status_code == 401
        assert bad_token not in fail_res.text

        async with async_session_factory() as db:
            row = (
                await db.execute(
                    select(WhatsAppIntegration).where(
                        WhatsAppIntegration.business_id == biz_id
                    )
                )
            ).scalar_one()
            assert row.is_enabled is True
            assert row.phone_number_id == good_phone_id
            assert (
                decrypt_secret(
                    row.encrypted_access_token,
                    business_id=biz_id,
                    encryption_key=enc_key,
                )
                == good_token
            )
    finally:
        clear_whatsapp_provider_cache()
        await _cleanup([biz_id])


@pytest.mark.asyncio
async def test_whatsapp_integration_rate_limits_429_bucket_isolation_and_fail_closed_503(
    async_client: AsyncClient,
    monkeypatch,
):
    """Enforces owner WhatsApp API limits, isolates status vs mutation & tenants, preserves auth, and fails closed 503."""
    from unittest.mock import MagicMock, patch
    from redis.exceptions import ConnectionError as RedisConnectionError

    enc_key = _new_enc_key()
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", SecretStr(enc_key))
    monkeypatch.setattr(settings, "WHATSAPP_PROVIDER", "mock")
    monkeypatch.setattr(settings, "WHATSAPP_INTEGRATION_STATUS_RATE_LIMIT_USER", 2)
    monkeypatch.setattr(settings, "WHATSAPP_INTEGRATION_STATUS_RATE_LIMIT_BUSINESS", 10)
    monkeypatch.setattr(settings, "WHATSAPP_INTEGRATION_MUTATION_RATE_LIMIT_USER", 2)
    monkeypatch.setattr(settings, "WHATSAPP_INTEGRATION_MUTATION_RATE_LIMIT_BUSINESS", 10)
    monkeypatch.setattr(settings, "WHATSAPP_INTEGRATION_RATE_LIMIT_WINDOW_SECONDS", 60)
    clear_whatsapp_provider_cache()

    owner_a, token_a, biz_a = await _create_owner_business(
        async_client, owner_name="Rate Owner A", business_name="Rate Biz A"
    )
    owner_b, token_b, biz_b = await _create_owner_business(
        async_client, owner_name="Rate Owner B", business_name="Rate Biz B"
    )
    member_id, member_token = await _create_user_and_token(async_client, name="Non Owner")
    async with async_session_factory() as db:
        db.add(BusinessMember(business_id=biz_a, user_id=member_id, role=MemberRole.MEMBER.value))
        await db.commit()

    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}
    headers_member = {"Authorization": f"Bearer {member_token}"}

    try:
        # 1. Auth/RBAC still enforced first (401/403 unaffected)
        assert (await async_client.get("/api/v1/integrations/whatsapp/status")).status_code == 401
        assert (
            await async_client.post(
                "/api/v1/integrations/whatsapp/connect",
                headers=headers_member,
                json={"phone_number_id": "pn_forbidden", "access_token": "EAAG_forbidden"},
            )
        ).status_code == 403

        # 2. Status bucket allows 2, blocks 3rd with 429
        for _ in range(2):
            res_ok = await async_client.get("/api/v1/integrations/whatsapp/status", headers=headers_a)
            assert res_ok.status_code == 200
        res_status_429 = await async_client.get(
            "/api/v1/integrations/whatsapp/status", headers=headers_a
        )
        assert res_status_429.status_code == 429
        assert int(res_status_429.headers["Retry-After"]) >= 1

        # 3. Exhausting status must NOT starve mutation endpoints (connect + disconnect succeed)
        phone_a = f"pn_rl_a_{uuid.uuid4().hex[:8]}"
        res_conn = await async_client.post(
            "/api/v1/integrations/whatsapp/connect",
            headers=headers_a,
            json={"phone_number_id": phone_a, "access_token": "EAAG_valid_rate_test_token"},
        )
        assert res_conn.status_code == 200, res_conn.text

        res_disc = await async_client.post(
            "/api/v1/integrations/whatsapp/disconnect",
            headers=headers_a,
        )
        assert res_disc.status_code == 200

        # 3rd mutation for owner_a hits 429 and does NOT invoke service.connect
        with patch.object(
            whatsapp_integration_service,
            "connect",
            side_effect=AssertionError("connect service must not run when rate-limited"),
        ):
            res_mut_429 = await async_client.post(
                "/api/v1/integrations/whatsapp/connect",
                headers=headers_a,
                json={"phone_number_id": phone_a, "access_token": "EAAG_blocked_token"},
            )
        assert res_mut_429.status_code == 429
        assert int(res_mut_429.headers["Retry-After"]) >= 1
        assert "EAAG_blocked_token" not in res_mut_429.text

        # 4. Separate owner/business remains completely unaffected
        assert (
            await async_client.get("/api/v1/integrations/whatsapp/status", headers=headers_b)
        ).status_code == 200
        phone_b = f"pn_rl_b_{uuid.uuid4().hex[:8]}"
        assert (
            await async_client.post(
                "/api/v1/integrations/whatsapp/connect",
                headers=headers_b,
                json={"phone_number_id": phone_b, "access_token": "EAAG_valid_rate_test_b"},
            )
        ).status_code == 200

        # 5. Redis unavailable -> fail-closed sanitized 503 with Retry-After: 5
        broken_redis = MagicMock()

        async def _broken_eval(*args, **kwargs):
            raise RedisConnectionError("redis://internal-redis-secret:6379/0 unavailable")

        broken_redis.eval = _broken_eval
        with patch("app.core.rate_limit.get_redis_client", return_value=broken_redis):
            res_503 = await async_client.get(
                "/api/v1/integrations/whatsapp/status", headers=headers_b
            )
        assert res_503.status_code == 503
        assert res_503.headers.get("Retry-After") == "5"
        assert "internal-redis-secret" not in res_503.text
        assert "6379" not in res_503.text
    finally:
        clear_whatsapp_provider_cache()
        await _cleanup([biz_a, biz_b])


@pytest.mark.asyncio
async def test_whatsapp_mock_mode_full_e2e_without_meta_credentials_or_network_calls(
    async_client: AsyncClient,
    monkeypatch,
):
    """Verify WHATSAPP_PROVIDER=mock works end-to-end across connect, status, inbound/outbound ARQ, callbacks, and disconnect with zero Meta HTTP calls."""
    import hashlib
    import hmac
    import json
    from app.core.config import Settings
    from app.core.whatsapp_security import WHATSAPP_SIGNATURE_HEADER
    from app.main import app as fastapi_app
    from app.orchestrator.language import LanguageCode
    from app.orchestrator.schemas import AgentTurnOutput, AgentType, IntentType
    from app.orchestrator.service import AIOrchestrator
    from app.providers.messaging.factory import get_messaging_provider
    from app.providers.messaging.mock_provider import MockWhatsAppProvider
    from app.worker.tasks import (
        process_whatsapp_inbound_event,
        send_whatsapp_outbound_message,
    )

    enc_key = _new_enc_key()
    app_secret = "mock_mode_app_secret_987654321"
    verify_token = "mock_mode_verify_token_123456"
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", SecretStr(enc_key))
    monkeypatch.setattr(settings, "WHATSAPP_PROVIDER", "mock")
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", SecretStr(app_secret))
    monkeypatch.setattr(settings, "WHATSAPP_VERIFY_TOKEN", SecretStr(verify_token))
    clear_whatsapp_provider_cache()

    # Confirm development configuration with WHATSAPP_PROVIDER=mock also resolves MockWhatsAppProvider
    dev_mock_settings = Settings(
        _env_file=None,
        ENVIRONMENT="development",
        WHATSAPP_PROVIDER="mock",
        ENCRYPTION_KEY=SecretStr(enc_key),
    )
    resolved_dev_provider = get_messaging_provider(settings=dev_mock_settings)
    assert isinstance(resolved_dev_provider, MockWhatsAppProvider)

    # Guard: neither MetaWhatsAppProvider nor any external httpx requests may ever run in mock mode
    async def _forbid_meta(*args, **kwargs):
        raise AssertionError("Meta Cloud API must NEVER be called in mock mode")

    orig_httpx_request = httpx.AsyncClient.request

    async def _guard_external_http(client_self, method, url, *args, **kwargs):
        if client_self is not async_client or "graph.facebook.com" in str(url):
            raise AssertionError(
                f"External HTTP must NEVER be called in mock mode: {method} {url}"
            )
        return await orig_httpx_request(client_self, method, url, *args, **kwargs)

    monkeypatch.setattr(MetaWhatsAppProvider, "validate_credentials", _forbid_meta)
    monkeypatch.setattr(MetaWhatsAppProvider, "send_text", _forbid_meta)
    monkeypatch.setattr(httpx.AsyncClient, "request", _guard_external_http)

    enqueued_jobs: list[tuple[str, tuple, Optional[str]]] = []

    class _FakeArqPool:
        async def enqueue_job(self, task_name: str, *args, _job_id: Optional[str] = None, **kwargs):
            enqueued_jobs.append((task_name, args, _job_id))
            return _job_id

    fake_pool = _FakeArqPool()
    monkeypatch.setattr(fastapi_app.state, "arq_pool", fake_pool, raising=False)

    async def _fake_turn(self, db, turn_input, **kwargs):
        return AgentTurnOutput(
            agent=AgentType.CHAT,
            intent=IntentType.FAQ,
            language=LanguageCode.EN,
            response="Mock mode AI assistant reply: we are open 9 AM to 6 PM.",
        )

    monkeypatch.setattr(AIOrchestrator, "handle_turn", _fake_turn)

    owner_a, token_a, biz_a = await _create_owner_business(
        async_client, owner_name="Mock Owner A", business_name="Mock Biz A"
    )
    _, token_b, biz_b = await _create_owner_business(
        async_client, owner_name="Mock Owner B", business_name="Mock Biz B"
    )
    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}

    phone_id = f"mock_pn_{uuid.uuid4().hex[:10]}"
    waba_id = f"mock_waba_{uuid.uuid4().hex[:8]}"
    mock_token = "mock_local_whatsapp_token_abc123"
    inbound_wamid = f"wamid.mockin.{uuid.uuid4().hex[:12]}"
    created_events = [inbound_wamid]

    def _sign(raw: bytes) -> str:
        digest = hmac.new(app_secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
        return f"sha256={digest}"

    try:
        # 1. Connect & Status in mock mode without Meta credentials
        conn_res = await async_client.post(
            "/api/v1/integrations/whatsapp/connect",
            headers=headers_a,
            json={
                "phone_number_id": phone_id,
                "waba_id": waba_id,
                "display_phone_number": "+92 300 0001122",
                "access_token": mock_token,
            },
        )
        assert conn_res.status_code == 200, conn_res.text
        assert conn_res.json()["whatsapp_provider"] == "mock"
        assert mock_token not in conn_res.text

        status_res = await async_client.get("/api/v1/integrations/whatsapp/status", headers=headers_a)
        assert status_res.status_code == 200
        status_json = status_res.json()
        assert status_json["connected"] is True
        assert status_json["whatsapp_provider"] == "mock"
        assert status_json["webhook_configured"] is True
        assert mock_token not in status_res.text

        # Tenant isolation in mock mode: Biz B cannot hijack phone_number_id or view Biz A status
        hijack_res = await async_client.post(
            "/api/v1/integrations/whatsapp/connect",
            headers=headers_b,
            json={"phone_number_id": phone_id, "access_token": "mock_other_token_12345"},
        )
        assert hijack_res.status_code == 409

        # 2. Webhook GET challenge & signed POST inbound deduplication
        get_res = await async_client.get(
            "/api/v1/webhooks/whatsapp",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": verify_token,
                "hub.challenge": "mock_challenge_789",
            },
        )
        assert get_res.status_code == 200
        assert get_res.text == "mock_challenge_789"

        inbound_payload = {
            "object": "whatsapp_business_account",
            "entry": [
                {
                    "id": waba_id,
                    "changes": [
                        {
                            "field": "messages",
                            "value": {
                                "messaging_product": "whatsapp",
                                "metadata": {
                                    "display_phone_number": "+92 300 0001122",
                                    "phone_number_id": phone_id,
                                },
                                "contacts": [{"profile": {"name": "Ayesha"}, "wa_id": "923009998877"}],
                                "messages": [
                                    {
                                        "from": "923009998877",
                                        "id": inbound_wamid,
                                        "timestamp": "1733550000",
                                        "type": "text",
                                        "text": {"body": "What are your opening hours?"},
                                    }
                                ],
                            },
                        }
                    ],
                }
            ],
        }
        raw_in = json.dumps(inbound_payload).encode("utf-8")

        bad_sig_res = await async_client.post(
            "/api/v1/webhooks/whatsapp",
            content=raw_in,
            headers={"Content-Type": "application/json", WHATSAPP_SIGNATURE_HEADER: "sha256=" + ("0" * 64)},
        )
        assert bad_sig_res.status_code == 403

        post_res = await async_client.post(
            "/api/v1/webhooks/whatsapp",
            content=raw_in,
            headers={"Content-Type": "application/json", WHATSAPP_SIGNATURE_HEADER: _sign(raw_in)},
        )
        assert post_res.status_code == 200, post_res.text
        assert post_res.json()["processed_events"] == 1
        assert len(enqueued_jobs) == 1
        inbound_task, inbound_args, _ = enqueued_jobs[0]
        assert inbound_task == "process_whatsapp_inbound_event"

        # Replay duplicate delivery -> deduplicated
        dup_res = await async_client.post(
            "/api/v1/webhooks/whatsapp",
            content=raw_in,
            headers={"Content-Type": "application/json", WHATSAPP_SIGNATURE_HEADER: _sign(raw_in)},
        )
        assert dup_res.status_code == 200
        assert dup_res.json()["duplicate_events"] == 1

        # 3. ARQ inbound worker -> AIOrchestrator -> stages pending reply -> enqueues outbound
        enqueued_jobs.clear()
        in_worker_res = await process_whatsapp_inbound_event(
            {"session_factory": async_session_factory, "arq_pool": fake_pool},
            inbound_args[0],
            inbound_args[1],
        )
        assert in_worker_res["status"] == "processed"
        assert len(enqueued_jobs) == 1
        outbound_task, outbound_args, _ = enqueued_jobs[0]
        assert outbound_task == "send_whatsapp_outbound_message"

        # 4. ARQ outbound worker (no explicit messaging_provider -> resolves MockWhatsAppProvider)
        mock_provider = get_messaging_provider()
        assert isinstance(mock_provider, MockWhatsAppProvider)
        mock_provider.reset()

        out_worker_res = await send_whatsapp_outbound_message(
            {"session_factory": async_session_factory},
            outbound_args[0],
            outbound_args[1],
        )
        assert out_worker_res["status"] == "sent"
        outbound_wamid = out_worker_res["external_message_id"]
        assert isinstance(outbound_wamid, str) and outbound_wamid.startswith("wamid.mock.")
        assert len(mock_provider.sent_messages) == 1
        assert mock_provider.sent_messages[0].business_id == biz_a
        assert mock_provider.sent_messages[0].recipient_phone == "923009998877"

        # 5. Delivery status callbacks against mock wamid (delivered -> read -> out-of-order sent ignored)
        for st, ts in (("delivered", "1733550100"), ("read", "1733550200"), ("sent", "1733550300")):
            created_events.append(f"status:{outbound_wamid}:{st}")
            st_raw = json.dumps(
                {
                    "object": "whatsapp_business_account",
                    "entry": [
                        {
                            "id": waba_id,
                            "changes": [
                                {
                                    "field": "messages",
                                    "value": {
                                        "messaging_product": "whatsapp",
                                        "metadata": {"phone_number_id": phone_id},
                                        "statuses": [
                                            {
                                                "id": outbound_wamid,
                                                "status": st,
                                                "timestamp": ts,
                                                "recipient_id": "923009998877",
                                            }
                                        ],
                                    },
                                }
                            ],
                        }
                    ],
                }
            ).encode("utf-8")
            st_res = await async_client.post(
                "/api/v1/webhooks/whatsapp",
                content=st_raw,
                headers={"Content-Type": "application/json", WHATSAPP_SIGNATURE_HEADER: _sign(st_raw)},
            )
            assert st_res.status_code == 200

        # 6. Disconnect clears token while preserving local conversation, messages & status
        disc_res = await async_client.post(
            "/api/v1/integrations/whatsapp/disconnect", headers=headers_a
        )
        assert disc_res.status_code == 200
        assert disc_res.json()["disconnected"] is True

        async with async_session_factory() as db:
            conv_count = len(
                (
                    await db.execute(
                        select(Conversation).where(
                            Conversation.business_id == biz_a,
                            Conversation.channel == ConversationChannel.WHATSAPP.value,
                        )
                    )
                ).scalars().all()
            )
            assistant_msg = (
                await db.execute(
                    select(Message).where(
                        Message.business_id == biz_a,
                        Message.external_message_id == outbound_wamid,
                    )
                )
            ).scalar_one()
            assert conv_count == 1
            assert assistant_msg.delivery_status == MessageDeliveryStatus.READ.value
    finally:
        clear_whatsapp_provider_cache()
        await _cleanup([biz_a, biz_b], event_ids=created_events)

