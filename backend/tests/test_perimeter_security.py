"""Phase 16 Stage 1 tests: production config validation, SecretStr, security headers, CSRF, body limits, safe errors, and log redaction."""

import base64
import logging
import os
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr, ValidationError
import pytest

from app.core.config import Settings, get_settings, unwrap_secret
from app.core.exceptions import ConfigurationError
from app.core.logging import (
    SensitiveDataRedactionFilter,
    redact_sensitive_text,
)
from app.main import app
from app.providers.llm.groq_provider import GroqProvider
from app.services.auth_service import auth_service
from tests.conftest import verify_test_user_email

VALID_TEST_FERNET_KEY = base64.urlsafe_b64encode(b"k" * 32).decode("ascii")
VALID_SIGNING_SECRET = "prod-signing-secret-0123456789abcdef-long"


def _valid_production_kwargs() -> dict:
    return {
        "_env_file": None,
        "ENVIRONMENT": "production",
        "DEBUG": False,
        "SESSION_COOKIE_SECURE": True,
        "POSTGRES_PASSWORD": "StrongDbPassword!987654",
        "FRONTEND_URL": "https://app.agentdesk.example",
        "CORS_ORIGINS": ["https://app.agentdesk.example"],
        "GOOGLE_REDIRECT_URI": "https://api.agentdesk.example/api/v1/auth/google/callback",
        "GOOGLE_CALENDAR_REDIRECT_URI": "https://api.agentdesk.example/api/v1/integrations/google-calendar/callback",
        "WIDGET_TOKEN_SECRET": VALID_SIGNING_SECRET,
        "INTERNAL_WIDGET_CONFIG_SECRET": VALID_SIGNING_SECRET,
        "BOOKING_CONFIRMATION_HMAC_SECRET": VALID_SIGNING_SECRET,
        "VOICE_WS_TOKEN_SECRET": "prod-voice-ws-secret-0123456789abcdef-long",
        "ENCRYPTION_KEY": VALID_TEST_FERNET_KEY,
    }


def test_production_settings_validation_rejects_insecure_configs_without_exposing_secrets():
    """Production Settings fails fast on insecure flags/defaults/missing secrets without leaking values."""
    valid = Settings(**_valid_production_kwargs())
    assert valid.DEBUG is False
    assert valid.SESSION_COOKIE_SECURE is True

    # 1. DEBUG=True rejected
    bad_debug = _valid_production_kwargs()
    bad_debug["DEBUG"] = True
    with pytest.raises(ValidationError, match="DEBUG must be False in production"):
        Settings(**bad_debug)

    # 2. SESSION_COOKIE_SECURE=False rejected
    bad_cookie = _valid_production_kwargs()
    bad_cookie["SESSION_COOKIE_SECURE"] = False
    with pytest.raises(ValidationError, match="SESSION_COOKIE_SECURE must be True in production"):
        Settings(**bad_cookie)

    # 3. Default / weak postgres password rejected without leaking value
    bad_pw = _valid_production_kwargs()
    bad_pw["POSTGRES_PASSWORD"] = "postgres"
    with pytest.raises(ValidationError, match="POSTGRES_PASSWORD"):
        Settings(**bad_pw)

    sentinel_db_pw = "SuperWeakSecretButSentinel"
    bad_db_url = _valid_production_kwargs()
    bad_db_url["DATABASE_URL"] = "postgresql+asyncpg://postgres:postgres@db.internal:5432/agentdesk"
    with pytest.raises(ValidationError) as db_exc:
        Settings(**bad_db_url)
    assert "DATABASE_URL" in str(db_exc.value)
    assert "db.internal" not in str(db_exc.value)

    # 4. Non-HTTPS or localhost FRONTEND_URL / CORS_ORIGINS / OAuth redirects rejected
    for field, val in (
        ("FRONTEND_URL", "http://app.agentdesk.example"),
        ("FRONTEND_URL", "https://localhost:3000"),
        ("CORS_ORIGINS", ["http://app.agentdesk.example"]),
        ("CORS_ORIGINS", ["*"]),
        ("CORS_ORIGINS", ["https://127.0.0.1:3000"]),
        ("GOOGLE_REDIRECT_URI", "http://api.agentdesk.example/cb"),
        ("GOOGLE_CALENDAR_REDIRECT_URI", "http://api.agentdesk.example/cal-cb"),
    ):
        cfg = _valid_production_kwargs()
        cfg[field] = val
        with pytest.raises(ValidationError):
            Settings(**cfg)

    # 5. Missing/short required secrets rejected without leaking provided secret
    short_secret = "too-short-leaked-sentinel-99"
    bad_widget = _valid_production_kwargs()
    bad_widget["WIDGET_TOKEN_SECRET"] = short_secret
    with pytest.raises(ValidationError) as secret_exc:
        Settings(**bad_widget)
    assert "WIDGET_TOKEN_SECRET" in str(secret_exc.value)
    assert short_secret not in str(secret_exc.value)
    assert VALID_TEST_FERNET_KEY not in str(secret_exc.value)
    assert sentinel_db_pw not in str(secret_exc.value)

    for missing_field in ("INTERNAL_WIDGET_CONFIG_SECRET", "BOOKING_CONFIRMATION_HMAC_SECRET", "ENCRYPTION_KEY"):
        cfg = _valid_production_kwargs()
        cfg[missing_field] = None
        with pytest.raises(ValidationError, match=missing_field):
            Settings(**cfg)

    # 6. Non-mock providers require their secrets in production
    for provider_field, provider_val, required_secret in (
        ("LLM_PROVIDER", "groq", "GROQ_API_KEY"),
        ("STT_PROVIDER", "deepgram", "DEEPGRAM_API_KEY"),
        ("TTS_PROVIDER", "elevenlabs", "ELEVENLABS_API_KEY"),
        ("CALENDAR_PROVIDER", "google", "GOOGLE_CLIENT_SECRET"),
        ("WHATSAPP_PROVIDER", "meta", "WHATSAPP_APP_SECRET"),
    ):
        cfg = _valid_production_kwargs()
        cfg[provider_field] = provider_val
        with pytest.raises(ValidationError, match=required_secret):
            Settings(**cfg)


def test_secretstr_fields_mask_values_and_unwrap_cleanly():
    """Sensitive fields use SecretStr, mask repr/str, and remain compatible with integrations."""
    raw_pg = "PgSecret!998877"
    raw_db = f"postgresql://user:{raw_pg}@db.example.com:5432/agentdesk"
    raw_redis = "redis://:RedisPass!4433@redis.example.com:6379/0"
    raw_groq = "gsk_super_secret_groq_key_123456"
    raw_google = "google_client_secret_987654"

    s = Settings(
        _env_file=None,
        ENVIRONMENT="development",
        POSTGRES_PASSWORD=raw_pg,
        DATABASE_URL=raw_db,
        TEST_DATABASE_URL="postgresql://user:testpass999@localhost:5434/agentdesk_test",
        REDIS_URL=raw_redis,
        WIDGET_TOKEN_SECRET=VALID_SIGNING_SECRET,
        GOOGLE_CLIENT_SECRET=raw_google,
        GROQ_API_KEY=raw_groq,
    )

    for field_name, secret_val in (
        ("POSTGRES_PASSWORD", raw_pg),
        ("DATABASE_URL", raw_db),
        ("REDIS_URL", raw_redis),
        ("WIDGET_TOKEN_SECRET", VALID_SIGNING_SECRET),
        ("GOOGLE_CLIENT_SECRET", raw_google),
        ("GROQ_API_KEY", raw_groq),
    ):
        field_obj = getattr(s, field_name)
        assert isinstance(field_obj, SecretStr)
        assert secret_val not in str(field_obj)
        assert secret_val not in repr(s)
        assert unwrap_secret(field_obj) == secret_val

    assert s.async_database_url.startswith("postgresql+asyncpg://")
    assert raw_pg in s.async_database_url
    assert s.sync_database_url.startswith("postgresql://")
    assert s.redis_connection_url == raw_redis

    # Provider reads SecretStr seamlessly
    groq_provider = GroqProvider(settings=s)
    assert groq_provider.provider_name == "groq"
    assert unwrap_secret(None) == ""
    assert unwrap_secret("  plain-str  ") == "plain-str"


@pytest.mark.asyncio
async def test_fastapi_security_headers_and_hsts_gating(async_client: AsyncClient, monkeypatch):
    """Verify baseline FastAPI security headers and production-only HSTS."""
    res = await async_client.get("/api/v1/auth/me")
    assert res.status_code == 401
    assert res.headers.get("x-content-type-options") == "nosniff"
    assert res.headers.get("referrer-policy") == "no-referrer"
    assert "microphone=()" in (res.headers.get("permissions-policy") or "")
    assert res.headers.get("x-frame-options") == "DENY"
    assert res.headers.get("content-security-policy") == "default-src 'none'; frame-ancestors 'none'"
    assert res.headers.get("cache-control") == "no-store"
    assert "strict-transport-security" not in res.headers

    # When ENVIRONMENT=production, HSTS header is emitted
    prod_stub = Settings(**_valid_production_kwargs())
    monkeypatch.setattr("app.core.security_middleware.get_settings", lambda: prod_stub)
    res_prod = await async_client.get("/health")
    assert res_prod.headers.get("strict-transport-security") == "max-age=31536000; includeSubDomains"
    assert res_prod.headers.get("x-content-type-options") == "nosniff"


@pytest.mark.asyncio
async def test_csrf_protection_for_cookie_mutations_and_exemptions(async_client: AsyncClient):
    """Verify cookie-authenticated mutations require trusted Origin + custom header while Bearer/webhooks/widgets keep working."""
    settings = get_settings()
    email = f"csrf_{uuid.uuid4().hex[:8]}@example.com"
    password = "StrongPassword123!"

    reg = await async_client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "full_name": "CSRF User"},
    )
    assert reg.status_code == 201
    await verify_test_user_email(email)
    login = await async_client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200
    cookie_token = login.cookies[settings.SESSION_COOKIE_NAME]
    async_client.cookies.clear()

    cookie_hdr = {settings.SESSION_COOKIE_NAME: cookie_token}

    # 1. Blocked: Cookie mutation without X-Requested-With or Origin (e.g. HTML form / script CSRF)
    res_no_hdr = await async_client.post(
        "/api/v1/businesses",
        json={"name": f"CSRF Block 1 {uuid.uuid4().hex[:6]}"},
        headers={"Cookie": f"{settings.SESSION_COOKIE_NAME}={cookie_token}"},
    )
    assert res_no_hdr.status_code == 403
    assert res_no_hdr.json()["detail"] == "CSRF validation failed."

    # 2. Blocked: Cookie + untrusted Origin even with X-Requested-With
    res_bad_origin = await async_client.post(
        "/api/v1/businesses",
        json={"name": f"CSRF Block 2 {uuid.uuid4().hex[:6]}"},
        headers={
            "Cookie": f"{settings.SESSION_COOKIE_NAME}={cookie_token}",
            "Origin": "https://evil-attacker.example",
            "X-Requested-With": "XMLHttpRequest",
        },
    )
    assert res_bad_origin.status_code == 403

    # 3. Blocked: Origin: null
    res_null_origin = await async_client.post(
        "/api/v1/businesses",
        json={"name": f"CSRF Block 3 {uuid.uuid4().hex[:6]}"},
        headers={
            "Cookie": f"{settings.SESSION_COOKIE_NAME}={cookie_token}",
            "Origin": "null",
            "X-Requested-With": "XMLHttpRequest",
        },
    )
    assert res_null_origin.status_code == 403

    # 4. Blocked: Sec-Fetch-Site: cross-site
    res_fetch_site = await async_client.post(
        "/api/v1/businesses",
        json={"name": f"CSRF Block 4 {uuid.uuid4().hex[:6]}"},
        headers={
            "Cookie": f"{settings.SESSION_COOKIE_NAME}={cookie_token}",
            "Origin": "http://localhost:3000",
            "Sec-Fetch-Site": "cross-site",
            "X-Requested-With": "XMLHttpRequest",
        },
    )
    assert res_fetch_site.status_code == 403

    # 5. Blocked: Cookie + trusted Origin WITHOUT X-Requested-With (blocks sibling-subdomain <form>/multipart CSRF)
    res_form_post = await async_client.post(
        "/api/v1/knowledge/files",
        files={"file": ("doc.pdf", b"%PDF-1.4\ntest", "application/pdf")},
        headers={
            "Cookie": f"{settings.SESSION_COOKIE_NAME}={cookie_token}",
            "Origin": "http://localhost:3000",
        },
    )
    assert res_form_post.status_code == 403

    # 6. Allowed: Cookie + trusted Origin + X-Requested-With succeeds
    res_ok = await async_client.post(
        "/api/v1/businesses",
        json={"name": f"CSRF Ok {uuid.uuid4().hex[:6]}"},
        headers={
            "Cookie": f"{settings.SESSION_COOKIE_NAME}={cookie_token}",
            "Origin": "http://localhost:3000",
            "X-Requested-With": "XMLHttpRequest",
        },
    )
    assert res_ok.status_code == 201

    # 7. Allowed: Bearer-only mutation (no session cookie) succeeds without Origin / X-Requested-With
    res_bearer = await async_client.patch(
        "/api/v1/businesses/current/widget",
        json={"allowed_origins": ["https://client.example"]},
        headers={"Authorization": f"Bearer {cookie_token}"},
    )
    assert res_bearer.status_code == 200

    # 8. Exempt: Cookie present on webhook endpoint still reaches webhook signature check (not blocked by CSRF)
    res_wh = await async_client.post(
        "/api/v1/webhooks/whatsapp",
        content=b"{}",
        headers={
            "Cookie": f"{settings.SESSION_COOKIE_NAME}={cookie_token}",
            "Content-Type": "application/json",
        },
    )
    assert res_wh.status_code != 403 or res_wh.json().get("detail") != "CSRF validation failed."
    assert len(cookie_hdr) == 1


@pytest.mark.asyncio
async def test_global_request_body_size_limit_and_exemptions(async_client: AsyncClient, monkeypatch):
    """Verify bounded global request size limit (413) while preserving upload & webhook routes."""
    settings = get_settings()
    monkeypatch.setattr(settings, "MAX_JSON_REQUEST_BODY_BYTES", 512)

    # 1. Oversized Content-Length rejected with 413 + security headers
    oversized = b'{"email": "' + (b"a" * 600) + b'@example.com", "password": "Password123!"}'
    res_413 = await async_client.post(
        "/api/v1/auth/login",
        content=oversized,
        headers={"Content-Type": "application/json"},
    )
    assert res_413.status_code == 413
    assert res_413.json()["detail"] == "Request payload is too large."
    assert res_413.headers.get("x-content-type-options") == "nosniff"

    # 2. Chunked streaming body without Content-Length also enforced cleanly
    async def _stream_oversized():
        yield b'{"email":"'
        yield b"b" * 700
        yield b'@example.com"}'

    res_chunked = await async_client.post(
        "/api/v1/auth/login",
        content=_stream_oversized(),
        headers={"Content-Type": "application/json"},
    )
    assert res_chunked.status_code == 413

    # 3. Malformed negative Content-Length rejected cleanly
    res_bad_cl = await async_client.post(
        "/api/v1/auth/login",
        content=b"{}",
        headers={"Content-Type": "application/json", "Content-Length": "not-a-number"},
    )
    assert res_bad_cl.status_code == 400

    # 4. Knowledge file upload uses multipart ceiling (6 MiB) rather than 512B JSON limit
    monkeypatch.setattr(settings, "MAX_UPLOAD_MULTIPART_BODY_BYTES", 8192)
    res_upload_unauth = await async_client.post(
        "/api/v1/knowledge/files",
        files={"file": ("big.pdf", b"%PDF-1.4\n" + (b"x" * 1024), "application/pdf")},
    )
    # Reaches auth dependency (401) rather than 413
    assert res_upload_unauth.status_code == 401

    # 5. WhatsApp webhook keeps its own 256 KB route limit instead of 512B global JSON limit
    res_wh_over_512 = await async_client.post(
        "/api/v1/webhooks/whatsapp",
        content=b'{"pad":"' + (b"z" * 1024) + b'"}',
        headers={"Content-Type": "application/json"},
    )
    assert res_wh_over_512.status_code != 413


@pytest.mark.asyncio
async def test_global_exception_handler_sanitizes_internal_details():
    """Verify unhandled Server/AgentDesk >=500 exceptions never leak stack traces, SQL, paths, or secrets."""
    secret_marker = "pg_password_secret_98765"
    sql_marker = "SELECT * FROM users WHERE password_hash"
    path_marker = os.path.join("srv", "secret_app", "internal.py")

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        with patch.object(
            auth_service,
            "login",
            new=AsyncMock(
                side_effect=RuntimeError(f"{sql_marker} {secret_marker} at {path_marker}")
            ),
        ):
            res_unhandled = await client.post(
                "/api/v1/auth/login",
                json={"email": "safe@example.com", "password": "Password123!"},
            )
        assert res_unhandled.status_code == 500
        assert res_unhandled.json() == {"detail": "Internal server error."}
        assert secret_marker not in res_unhandled.text
        assert sql_marker not in res_unhandled.text
        assert path_marker not in res_unhandled.text
        assert res_unhandled.headers.get("x-content-type-options") == "nosniff"

        with patch.object(
            auth_service,
            "login",
            new=AsyncMock(side_effect=ConfigurationError(f"Broken key {secret_marker}")),
        ):
            res_domain_500 = await client.post(
                "/api/v1/auth/login",
                json={"email": "safe@example.com", "password": "Password123!"},
            )
        assert res_domain_500.status_code == 500
        assert res_domain_500.json() == {"detail": "Internal server error."}
        assert secret_marker not in res_domain_500.text


@pytest.mark.asyncio
async def test_logging_redaction_and_google_oauth_no_raw_body_log(caplog, monkeypatch):
    """Verify centralized log redaction masks credentials/PII and OAuth fails without logging raw bodies."""
    sample_uuid = "550e8400-e29b-41d4-a716-446655440000"
    raw_msg = (
        f"req_id={sample_uuid} status=401 "
        "Authorization: Bearer super_secret_bearer_token_123 "
        "postgres://dbuser:SuperDbSecret@db.host:5434/agentdesk "
        "url=https://example.com/ws?token=ws_tok_abc123 "
        "api_key=gsk_testGroqSecretKey9999 "
        "jwt=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.signature12345 "
        "cipher=v1:ABCDEFGHIJKLMNOPQRSTUVWXYZ1234 "
        "email=customer@example.com phone=+923001234567"
    )
    redacted = redact_sensitive_text(raw_msg)
    assert sample_uuid in redacted
    assert "status=401" in redacted
    assert "5434" in redacted
    assert "super_secret_bearer_token_123" not in redacted
    assert "SuperDbSecret" not in redacted
    assert "ws_tok_abc123" not in redacted
    assert "gsk_testGroqSecretKey9999" not in redacted
    assert "signature12345" not in redacted
    assert "ABCDEFGHIJKLMNOPQRSTUVWXYZ1234" not in redacted
    assert "customer@example.com" not in redacted
    assert "+923001234567" not in redacted
    assert "[REDACTED_EMAIL]" in redacted
    assert "[REDACTED_PHONE]" in redacted

    # Verify filter works directly on LogRecord args
    flt = SensitiveDataRedactionFilter()
    rec = logging.LogRecord(
        name="agentdesk.test",
        level=logging.WARNING,
        pathname=__file__,
        lineno=1,
        msg="Bad token %s for client_secret=%s",
        args=("EAA1234567890abcdefghij", "my_google_secret_val"),
        exc_info=None,
    )
    assert flt.filter(rec) is True
    assert "EAA1234567890abcdefghij" not in rec.getMessage()
    assert "my_google_secret_val" not in rec.getMessage()

    # Verify AuthService.handle_google_callback never logs raw Google error body
    settings = get_settings()
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "test-client-id")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "raw-google-secret-value")

    mock_token_res = MagicMock()
    mock_token_res.status_code = 400
    mock_token_res.json.return_value = {
        "error": "invalid_grant",
        "error_description": "raw_sensitive_oauth_token_leak_body",
    }
    mock_token_res.text = '{"error":"invalid_grant","error_description":"raw_sensitive_oauth_token_leak_body"}'

    mock_client_instance = AsyncMock()
    mock_client_instance.__aenter__.return_value = mock_client_instance
    mock_client_instance.__aexit__.return_value = False
    mock_client_instance.post.return_value = mock_token_res

    with caplog.at_level(logging.WARNING, logger="agentdesk"):
        with patch("app.services.auth_service.httpx.AsyncClient", return_value=mock_client_instance):
            with pytest.raises(HTTPException) as exc_info:
                await auth_service.handle_google_callback(
                    db=AsyncMock(),
                    code="auth-code",
                    state="state-123",
                    expected_state="state-123",
                )
    assert exc_info.value.status_code == 400
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "invalid_grant" in logged
    assert "raw_sensitive_oauth_token_leak_body" not in logged
    assert "raw-google-secret-value" not in logged
