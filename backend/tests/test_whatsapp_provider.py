"""Focused unit and transport tests for Phase 11 Stage 2: WhatsApp Provider Layer."""

import base64
import json
import logging
import os
import uuid

import httpx
from pydantic import SecretStr
import pytest

from app.core.config import Settings
from app.core.encryption import encrypt_secret
from app.providers.messaging import (
    META_GRAPH_API_BASE_URL,
    MetaWhatsAppProvider,
    MessagingAuthenticationError,
    MessagingConfigurationError,
    MessagingPermissionError,
    MessagingRateLimitError,
    MessagingResponseError,
    MessagingTimeoutError,
    MessagingUnavailableError,
    MessagingValidationError,
    MockWhatsAppProvider,
    WhatsAppCredentials,
    WhatsAppSendTextRequest,
    clear_whatsapp_provider_cache,
    get_messaging_provider,
    get_whatsapp_provider,
    normalize_whatsapp_recipient,
    sanitize_messaging_error_message,
)


def _gen_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")


def _make_credentials(
    *,
    business_id: uuid.UUID,
    encryption_key: str,
    access_token: str = "EAAG_super_secret_meta_access_token_12345",
    phone_number_id: str = "555123456789012",
) -> WhatsAppCredentials:
    encrypted = encrypt_secret(
        access_token,
        business_id=business_id,
        encryption_key=encryption_key,
    )
    return WhatsAppCredentials(
        business_id=business_id,
        phone_number_id=phone_number_id,
        encrypted_access_token=encrypted,
    )


class TestWhatsAppProviderFactory:
    def test_factory_defaults_to_mock_and_caches(self):
        clear_whatsapp_provider_cache()
        try:
            p1 = get_messaging_provider()
            p2 = get_whatsapp_provider()
            p3 = get_messaging_provider(force_reload=True)

            assert isinstance(p1, MockWhatsAppProvider)
            assert p1 is p2
            assert p3 is not p1
        finally:
            clear_whatsapp_provider_cache()

    def test_factory_selects_meta_using_stage1_settings(self):
        clear_whatsapp_provider_cache()
        try:
            key = _gen_key()
            cfg = Settings(
                _env_file=None,
                ENVIRONMENT="development",
                WHATSAPP_PROVIDER="meta",
                ENCRYPTION_KEY=SecretStr(key),
            )
            provider = get_whatsapp_provider(settings=cfg)
            assert isinstance(provider, MetaWhatsAppProvider)
            assert provider._api_version == "v27.0"
            assert provider._timeout_seconds == 10.0

            custom_cfg = Settings(
                _env_file=None,
                ENVIRONMENT="development",
                WHATSAPP_PROVIDER="meta",
                WHATSAPP_API_VERSION="v28.0",
                WHATSAPP_TIMEOUT_SECONDS=15.0,
                ENCRYPTION_KEY=SecretStr(key),
            )
            custom_provider = get_whatsapp_provider(settings=custom_cfg)
            assert isinstance(custom_provider, MetaWhatsAppProvider)
            assert custom_provider._api_version == "v28.0"
            assert custom_provider._timeout_seconds == 15.0
        finally:
            clear_whatsapp_provider_cache()

    def test_factory_and_meta_provider_reject_invalid_config(self):
        with pytest.raises(MessagingConfigurationError):
            get_messaging_provider("twilio")
        with pytest.raises(MessagingConfigurationError):
            get_messaging_provider("   ")
        with pytest.raises(MessagingConfigurationError):
            MetaWhatsAppProvider(api_version="27.0")
        with pytest.raises(MessagingConfigurationError):
            MetaWhatsAppProvider(api_version="v27.0/../bad")
        with pytest.raises(MessagingConfigurationError):
            MetaWhatsAppProvider(timeout_seconds=0)
        with pytest.raises(MessagingConfigurationError):
            MetaWhatsAppProvider(timeout_seconds=61.0)


class TestMockWhatsAppProvider:
    @pytest.mark.asyncio
    async def test_mock_provider_send_records_sanitized_message_and_normalizes_phone(self):
        key = _gen_key()
        biz_id = uuid.uuid4()
        secret_token = "EAAG_mock_secret_token_never_store"
        creds = _make_credentials(
            business_id=biz_id,
            encryption_key=key,
            access_token=secret_token,
            phone_number_id="100200300400",
        )
        provider = MockWhatsAppProvider()

        result = await provider.send_text(
            WhatsAppSendTextRequest(
                credentials=creds,
                recipient_phone="+92 (300) 123-4567",
                text_body="  Assalam o Alaikum! Your appointment is confirmed.  ",
                reply_to_message_id="wamid.inbound.1",
            )
        )

        assert result.provider == "mock"
        assert result.message_id.startswith("wamid.mock.")
        assert result.recipient_phone == "923001234567"
        assert result.phone_number_id == "100200300400"
        assert len(provider.sent_messages) == 1
        recorded = provider.sent_messages[0]
        assert recorded.business_id == biz_id
        assert recorded.reply_to_message_id == "wamid.inbound.1"
        assert recorded.text_body == "Assalam o Alaikum! Your appointment is confirmed."
        assert secret_token not in repr(recorded)
        assert secret_token not in repr(creds)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("failure_mode", "exc_cls"),
        [
            ("auth", MessagingAuthenticationError),
            ("permission", MessagingPermissionError),
            ("rate_limit", MessagingRateLimitError),
            ("timeout", MessagingTimeoutError),
            ("unavailable", MessagingUnavailableError),
            ("validation", MessagingValidationError),
            ("response", MessagingResponseError),
        ],
    )
    async def test_mock_provider_failure_modes(self, failure_mode, exc_cls):
        creds = _make_credentials(business_id=uuid.uuid4(), encryption_key=_gen_key())
        provider = MockWhatsAppProvider(failure_mode=failure_mode, retry_after=30.0)
        with pytest.raises(exc_cls) as exc_info:
            await provider.send_text(
                WhatsAppSendTextRequest(
                    credentials=creds,
                    recipient_phone="+923001234567",
                    text_body="Hello",
                )
            )
        if failure_mode == "rate_limit":
            assert exc_info.value.retry_after == 30.0


class TestWhatsAppValidationAndRedaction:
    def test_recipient_and_request_validation(self):
        creds = _make_credentials(business_id=uuid.uuid4(), encryption_key=_gen_key())

        assert normalize_whatsapp_recipient("+92 300-1112233") == "923001112233"
        assert normalize_whatsapp_recipient("15551234567") == "15551234567"

        for bad_phone in ("", "   ", "abc", "+123", "1" * 20):
            with pytest.raises(MessagingValidationError):
                WhatsAppSendTextRequest(
                    credentials=creds,
                    recipient_phone=bad_phone,
                    text_body="Hi",
                )

        for bad_body in ("", "   ", "a" * 4097):
            with pytest.raises(MessagingValidationError):
                WhatsAppSendTextRequest(
                    credentials=creds,
                    recipient_phone="+923001234567",
                    text_body=bad_body,
                )

        with pytest.raises(MessagingValidationError):
            WhatsAppSendTextRequest(
                credentials=creds,
                recipient_phone="+923001234567",
                text_body="Hi",
                reply_to_message_id="   ",
            )

    def test_sanitize_messaging_error_message_redacts_secrets(self):
        raw = (
            "Failed with Authorization Bearer EAAGsecret9876543210, "
            "access_token=EAAGanother1234567, app_secret=mysecretval, "
            "cipher=v1:ABCDEFGHIJKLMNOPQRSTUVWXYZ012345"
        )
        clean = sanitize_messaging_error_message(raw)
        assert "EAAGsecret9876543210" not in clean
        assert "EAAGanother1234567" not in clean
        assert "mysecretval" not in clean
        assert "ABCDEFGHIJKLMNOPQRSTUVWXYZ012345" not in clean


class TestMetaWhatsAppProvider:
    @pytest.mark.asyncio
    async def test_meta_send_text_success_verifies_version_endpoint_headers_and_payload(self):
        key = _gen_key()
        biz_id = uuid.uuid4()
        plain_token = "EAAG_live_or_test_meta_token_998877"
        phone_number_id = "612345678901234"
        creds = _make_credentials(
            business_id=biz_id,
            encryption_key=key,
            access_token=plain_token,
            phone_number_id=phone_number_id,
        )

        captured_requests = []

        async def _handler(request: httpx.Request) -> httpx.Response:
            captured_requests.append(request)
            return httpx.Response(
                200,
                json={
                    "messaging_product": "whatsapp",
                    "contacts": [{"input": "923001234567", "wa_id": "923001234567"}],
                    "messages": [{"id": "wamid.HBgMOTIzMDAxMjM0NTY3FQIAERgSQkZFRDAw"}],
                },
            )

        provider = MetaWhatsAppProvider(
            api_version="v27.0",
            timeout_seconds=10.0,
            encryption_key=key,
            transport=httpx.MockTransport(_handler),
        )

        result = await provider.send_text(
            WhatsAppSendTextRequest(
                credentials=creds,
                recipient_phone="+92 300 1234567",
                text_body="وعلیکم السلام! آپ کی اپائنٹمنٹ کنفرم ہو گئی ہے۔",
                preview_url=False,
                reply_to_message_id="wamid.inbound.abc",
            )
        )

        assert result.provider == "meta"
        assert result.message_id == "wamid.HBgMOTIzMDAxMjM0NTY3FQIAERgSQkZFRDAw"
        assert result.recipient_phone == "923001234567"
        assert result.phone_number_id == phone_number_id

        assert len(captured_requests) == 1
        req = captured_requests[0]
        assert req.method == "POST"
        assert str(req.url) == f"{META_GRAPH_API_BASE_URL}/v27.0/{phone_number_id}/messages"
        assert req.headers["Authorization"] == f"Bearer {plain_token}"
        assert req.headers["Content-Type"] == "application/json"

        sent_payload = json.loads(req.content.decode("utf-8"))
        assert sent_payload == {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": "923001234567",
            "type": "text",
            "text": {
                "preview_url": False,
                "body": "وعلیکم السلام! آپ کی اپائنٹمنٹ کنفرم ہو گئی ہے۔",
            },
            "context": {"message_id": "wamid.inbound.abc"},
        }

    @pytest.mark.asyncio
    async def test_meta_decryption_errors_fail_closed_before_http(self):
        key = _gen_key()
        biz_a = uuid.uuid4()
        biz_b = uuid.uuid4()
        creds_for_a = _make_credentials(business_id=biz_a, encryption_key=key)

        async def _unexpected_http(_: httpx.Request) -> httpx.Response:
            raise AssertionError("HTTP request should not be sent when decryption fails")

        # Missing encryption key
        no_key_provider = MetaWhatsAppProvider(
            encryption_key=None,
            transport=httpx.MockTransport(_unexpected_http),
        )
        # Ensure global settings do not supply a key
        with pytest.MonkeyPatch.context() as mp:
            from app.core.config import get_settings

            mp.setattr(get_settings(), "ENCRYPTION_KEY", None)
            with pytest.raises(MessagingConfigurationError):
                await no_key_provider.send_text(
                    WhatsAppSendTextRequest(
                        credentials=creds_for_a,
                        recipient_phone="+923001234567",
                        text_body="Hello",
                    )
                )

        # Cross-tenant AAD mismatch
        wrong_tenant_creds = WhatsAppCredentials(
            business_id=biz_b,
            phone_number_id="612345678901234",
            encrypted_access_token=creds_for_a.encrypted_access_token,
        )
        provider = MetaWhatsAppProvider(
            encryption_key=key,
            transport=httpx.MockTransport(_unexpected_http),
        )
        with pytest.raises(MessagingAuthenticationError):
            await provider.send_text(
                WhatsAppSendTextRequest(
                    credentials=wrong_tenant_creds,
                    recipient_phone="+923001234567",
                    text_body="Hello",
                )
            )

    @pytest.mark.asyncio
    async def test_meta_http_errors_and_secret_redaction_in_logs_and_exceptions(self, caplog):
        key = _gen_key()
        biz_id = uuid.uuid4()
        plain_token = "EAAG_very_sensitive_meta_token_xyz"
        creds = _make_credentials(
            business_id=biz_id,
            encryption_key=key,
            access_token=plain_token,
        )

        error_cases = [
            (
                401,
                {"error": {"message": f"Invalid OAuth access token {plain_token}", "type": "OAuthException", "code": 190}},
                {},
                MessagingAuthenticationError,
            ),
            (
                400,
                {"error": {"message": "Expired session", "type": "OAuthException", "code": 190, "error_subcode": 463}},
                {},
                MessagingAuthenticationError,
            ),
            (
                403,
                {"error": {"message": "Recipient phone number not in allowed list", "type": "OAuthException", "code": 131030}},
                {},
                MessagingPermissionError,
            ),
            (
                429,
                {"error": {"message": "Throughput limit exceeded", "type": "OAuthException", "code": 130429}},
                {"Retry-After": "12"},
                MessagingRateLimitError,
            ),
            (
                503,
                {"error": {"message": f"Upstream failure echoing Bearer {plain_token}", "type": "ServerError", "code": 2}},
                {},
                MessagingUnavailableError,
            ),
            (
                400,
                {"error": {"message": f"Bad request body {plain_token}", "type": "GraphMethodException", "code": 100}},
                {},
                MessagingResponseError,
            ),
        ]

        for status_code, body, headers, expected_exc in error_cases:
            async def _handler(_: httpx.Request, _sc=status_code, _b=body, _h=headers) -> httpx.Response:
                return httpx.Response(_sc, json=_b, headers=_h)

            provider = MetaWhatsAppProvider(
                encryption_key=key,
                transport=httpx.MockTransport(_handler),
            )

            caplog.clear()
            with caplog.at_level(logging.WARNING, logger="agentdesk"):
                with pytest.raises(expected_exc) as exc_info:
                    await provider.send_text(
                        WhatsAppSendTextRequest(
                            credentials=creds,
                            recipient_phone="+923001234567",
                            text_body="Hello",
                        )
                    )

            if expected_exc is MessagingRateLimitError:
                assert exc_info.value.retry_after == 12.0

            assert plain_token not in str(exc_info.value)
            assert plain_token not in exc_info.value.message
            assert creds.encrypted_access_token not in str(exc_info.value)
            assert plain_token not in caplog.text
            assert creds.encrypted_access_token not in caplog.text
            assert key not in caplog.text

    @pytest.mark.asyncio
    async def test_meta_network_timeout_and_malformed_json_errors(self, caplog):
        key = _gen_key()
        plain_token = "EAAG_secret_timeout_token_abc"
        creds = _make_credentials(
            business_id=uuid.uuid4(),
            encryption_key=key,
            access_token=plain_token,
        )

        # Timeout
        async def _timeout_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("timed out reading Meta response", request=request)

        timeout_provider = MetaWhatsAppProvider(
            encryption_key=key,
            timeout_seconds=5.0,
            transport=httpx.MockTransport(_timeout_handler),
        )
        with caplog.at_level(logging.WARNING, logger="agentdesk"):
            with pytest.raises(MessagingTimeoutError) as exc_info:
                await timeout_provider.send_text(
                    WhatsAppSendTextRequest(
                        credentials=creds,
                        recipient_phone="+923001234567",
                        text_body="Hello",
                    )
                )
        assert exc_info.value.timeout_seconds == 5.0
        assert plain_token not in caplog.text

        # Network error
        async def _net_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection reset", request=request)

        net_provider = MetaWhatsAppProvider(
            encryption_key=key,
            transport=httpx.MockTransport(_net_handler),
        )
        with pytest.raises(MessagingUnavailableError):
            await net_provider.send_text(
                WhatsAppSendTextRequest(
                    credentials=creds,
                    recipient_phone="+923001234567",
                    text_body="Hello",
                )
            )

        # Malformed 200 responses
        for bad_response in (
            httpx.Response(200, text="not-json"),
            httpx.Response(200, json={"messages": []}),
            httpx.Response(200, json={"messages": [{"id": "   "}]}),
        ):
            async def _bad_handler(_: httpx.Request, _resp=bad_response) -> httpx.Response:
                return _resp

            bad_provider = MetaWhatsAppProvider(
                encryption_key=key,
                transport=httpx.MockTransport(_bad_handler),
            )
            with pytest.raises(MessagingResponseError):
                await bad_provider.send_text(
                    WhatsAppSendTextRequest(
                        credentials=creds,
                        recipient_phone="+923001234567",
                        text_body="Hello",
                    )
                )
