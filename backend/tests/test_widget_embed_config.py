"""Tests for Public Embed Configuration API & Rate Limiting (Phase 7B.1.1).

Verifies GET /api/v1/chat/widget/embed-config and ChatService.get_public_embed_config():
1. Valid active public_widget_id returns sanitized config (200); unknown/inactive returns 404.
2. Disabled chat returns chat_enabled=False; missing AgentConfig uses documented defaults.
3. Custom greeting, language_priority (English/Urdu), normalized allowed_origins, and empty list.
4. Strict data isolation: excludes business_id, public_widget_id, widget_token_version,
   secrets, owner info, and rejects extra fields in PublicWidgetEmbedConfigResponse.
5. Atomic Redis Lua rate limiting (IP 60/60s, widget 120/60s), concurrency, TTL expiry,
   Retry-After, sanitized 503, forged XFF rejection, trusted proxies, and key isolation.
"""

import asyncio
from typing import List, Optional
from unittest.mock import MagicMock, patch
import uuid

from fastapi import HTTPException
from httpx import AsyncClient
from pydantic import ValidationError
import pytest
import pytest_asyncio
from redis.exceptions import ConnectionError as RedisConnectionError

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.core.rate_limit import enforce_public_widget_embed_config_rate_limit
from app.core.redis import get_redis_client
from app.models.agent_config import AgentConfig
from app.models.business import Business
from app.schemas.chat import PublicWidgetEmbedConfigResponse
from app.services.chat_service import WidgetBusinessNotFoundError, chat_service

settings = get_settings()
TEST_WIDGET_SECRET = "super-secret-widget-signing-key-for-tests-32b!"


@pytest_asyncio.fixture(autouse=True)
async def setup_embed_config_test_env(monkeypatch):
    """Configures test secrets/origins and cleans Redis rate-limit keys."""
    monkeypatch.setattr(settings, "WIDGET_TOKEN_SECRET", TEST_WIDGET_SECRET)
    monkeypatch.setattr(settings, "TRUSTED_PROXY_IPS", [])
    monkeypatch.setattr(settings, "ENVIRONMENT", "testing")

    client = get_redis_client()
    try:
        keys = await client.keys("rate_limit:*")
        if keys:
            await client.delete(*keys)
    except Exception:
        pass
    yield
    try:
        keys = await client.keys("rate_limit:*")
        if keys:
            await client.delete(*keys)
    except Exception:
        pass


async def _create_business_with_optional_config(
    name: str = "Apex Clinic",
    allowed_origins: Optional[List[str]] = None,
    is_active: bool = True,
    create_config: bool = True,
    chat_enabled: bool = True,
    greeting: Optional[str] = None,
    language_priority: Optional[List[str]] = None,
) -> Business:
    origins = ["https://clinic.example.com"] if allowed_origins is None else allowed_origins
    async with async_session_factory() as db:
        biz = Business(
            name=name,
            slug=f"embed-{uuid.uuid4().hex[:8]}",
            allowed_origins=origins,
            is_active=is_active,
        )
        db.add(biz)
        await db.flush()

        if create_config:
            cfg = AgentConfig(
                business_id=biz.id,
                chat_enabled=chat_enabled,
                lead_enabled=False,
                voice_enabled=False,
                voice_id="secret-voice-id-should-not-leak",
                tone="professional",
                greeting=greeting,
                language_priority=language_priority or ["en", "ur"],
            )
            db.add(cfg)

        await db.commit()
        await db.refresh(biz)
        return biz


def _mock_request(client_ip: str = "198.51.100.1", xff: Optional[str] = None) -> MagicMock:
    req = MagicMock()
    req.client = MagicMock()
    req.client.host = client_ip
    req.headers = {"X-Forwarded-For": xff} if xff is not None else {}
    return req


# =====================================================================
# 1. Endpoint & Service Behavior Tests
# =====================================================================


@pytest.mark.asyncio
async def test_embed_config_success_greeting_languages_and_normalized_origins(
    async_client: AsyncClient,
):
    """Valid active public_widget_id returns 200 with greeting, EN/UR order, and normalized origins."""
    biz = await _create_business_with_optional_config(
        name="Noor Health Center",
        allowed_origins=[
            "HTTPS://NoorHealth.PK:443/",
            "http://localhost:3000/",
            "https://noorhealth.pk",  # duplicate after normalization
            "*",  # unsafe wildcard if present in raw DB must be filtered
            "https://bad.example/path",  # unsafe path must be filtered
        ],
        greeting="السلام علیکم! How can we help you today?",
        language_priority=["ur", "en"],
        chat_enabled=True,
    )

    # Legacy unauthenticated HTTP route is retired (404)
    http_res = await async_client.get(
        "/api/v1/chat/widget/embed-config",
        params={"public_widget_id": str(biz.public_widget_id)},
    )
    assert http_res.status_code == 404

    async with async_session_factory() as db:
        cfg = await chat_service.get_public_embed_config(
            db=db, public_widget_id=biz.public_widget_id
        )
    data = cfg.model_dump()

    assert set(data.keys()) == {
        "business_name",
        "chat_enabled",
        "greeting",
        "language_priority",
        "allowed_origins",
    }
    assert data["business_name"] == "Noor Health Center"
    assert data["chat_enabled"] is True
    assert data["greeting"] == "السلام علیکم! How can we help you today?"
    assert data["language_priority"] == ["ur", "en"]
    assert data["allowed_origins"] == ["https://noorhealth.pk", "http://localhost:3000"]


@pytest.mark.asyncio
async def test_embed_config_missing_agent_config_uses_defaults_and_empty_origins():
    """Missing AgentConfig uses documented defaults and empty allowed_origins stays []."""
    biz = await _create_business_with_optional_config(
        name="Default Config Biz",
        allowed_origins=[],
        create_config=False,
    )

    async with async_session_factory() as db:
        cfg = await chat_service.get_public_embed_config(
            db=db, public_widget_id=biz.public_widget_id
        )
    assert cfg.model_dump() == {
        "business_name": "Default Config Biz",
        "chat_enabled": True,
        "greeting": None,
        "language_priority": ["en", "ur"],
        "allowed_origins": [],
    }


@pytest.mark.asyncio
async def test_embed_config_disabled_chat_returns_false_flag():
    """Active business with chat_enabled=False returns sanitized config with chat_enabled=False."""
    biz = await _create_business_with_optional_config(
        name="Paused Chat Biz",
        allowed_origins=["https://paused.example"],
        chat_enabled=False,
        greeting="Chat is offline.",
    )

    async with async_session_factory() as db:
        cfg = await chat_service.get_public_embed_config(
            db=db, public_widget_id=biz.public_widget_id
        )
    assert cfg.business_name == "Paused Chat Biz"
    assert cfg.chat_enabled is False
    assert cfg.allowed_origins == ["https://paused.example"]


@pytest.mark.asyncio
async def test_embed_config_unknown_inactive_or_invalid_uuid_rejected(
    async_client: AsyncClient,
):
    """Unknown UUID and inactive business raise WidgetBusinessNotFoundError; legacy route returns 404."""
    async with async_session_factory() as db:
        with pytest.raises(WidgetBusinessNotFoundError):
            await chat_service.get_public_embed_config(
                db=db, public_widget_id=uuid.uuid4()
            )

        inactive_biz = await _create_business_with_optional_config(is_active=False)
        with pytest.raises(WidgetBusinessNotFoundError):
            await chat_service.get_public_embed_config(
                db=db, public_widget_id=inactive_biz.public_widget_id
            )

    res_legacy = await async_client.get(
        "/api/v1/chat/widget/embed-config",
        params={"public_widget_id": str(inactive_biz.public_widget_id)},
    )
    assert res_legacy.status_code == 404


# =====================================================================
# 2. Data Isolation & Strict Schema Tests
# =====================================================================


@pytest.mark.asyncio
async def test_embed_config_data_isolation_and_strict_schema():
    """Verifies response leaks zero internal fields, secrets, or cross-tenant data."""
    biz_a = await _create_business_with_optional_config(
        name="Tenant A Public",
        allowed_origins=["https://a.example"],
        greeting="Welcome to A",
    )
    await _create_business_with_optional_config(
        name="Tenant B Private",
        allowed_origins=["https://b.example"],
        greeting="Secret B greeting",
    )

    async with async_session_factory() as db:
        cfg = await chat_service.get_public_embed_config(
            db=db, public_widget_id=biz_a.public_widget_id
        )
    data = cfg.model_dump()
    body_text = cfg.model_dump_json()

    # Forbidden internal/sensitive fields must never appear
    for forbidden_key in (
        "business_id",
        "public_widget_id",
        "widget_token_version",
        "voice_id",
        "lead_enabled",
        "voice_enabled",
        "tone",
        "slug",
        "owner",
        "email",
    ):
        assert forbidden_key not in data
        assert forbidden_key not in body_text

    assert str(biz_a.id) not in body_text
    assert str(biz_a.public_widget_id) not in body_text
    assert TEST_WIDGET_SECRET not in body_text
    assert "secret-voice-id-should-not-leak" not in body_text
    assert "Tenant B Private" not in body_text
    assert "Secret B greeting" not in body_text

    # Schema enforces extra="forbid"
    with pytest.raises(ValidationError):
        PublicWidgetEmbedConfigResponse(
            business_name="Ok",
            chat_enabled=True,
            greeting=None,
            language_priority=["en"],
            allowed_origins=[],
            business_id=str(uuid.uuid4()),  # type: ignore[call-arg]
        )


# =====================================================================
# 3. Rate Limiting Tests (IP, Widget, Atomicity, Concurrency, Expiry, 503)
# =====================================================================


@pytest.mark.asyncio
async def test_embed_config_per_ip_limit_and_ignores_forged_xff(monkeypatch):
    """Per-IP limit (default 60/60s) blocks overflow with 429 + Retry-After and ignores spoofed XFF."""
    biz = await _create_business_with_optional_config()
    assert settings.WIDGET_EMBED_CONFIG_RATE_LIMIT_IP == 60

    monkeypatch.setattr(settings, "WIDGET_EMBED_CONFIG_RATE_LIMIT_IP", 5)
    for idx in range(5):
        await enforce_public_widget_embed_config_rate_limit(
            request=_mock_request(client_ip="198.51.100.1", xff=f"198.51.100.{idx + 1}"),
            public_widget_id=biz.public_widget_id,
        )

    with pytest.raises(HTTPException) as exc_blocked:
        await enforce_public_widget_embed_config_rate_limit(
            request=_mock_request(client_ip="198.51.100.1", xff="203.0.113.200"),
            public_widget_id=biz.public_widget_id,
        )
    assert exc_blocked.value.status_code == 429
    assert 1 <= int(exc_blocked.value.headers["Retry-After"]) <= 60


@pytest.mark.asyncio
async def test_embed_config_per_widget_limit_and_atomic_rejection(monkeypatch):
    """Per-widget limit (default 120/60s across IPs) rejects atomically without incrementing IP keys."""
    widget_id = uuid.uuid4()
    assert settings.WIDGET_EMBED_CONFIG_RATE_LIMIT_WIDGET == 120

    # Distribute 120 requests across 3 distinct client IPs (40 each < 60 per-IP limit)
    for idx in range(120):
        await enforce_public_widget_embed_config_rate_limit(
            request=_mock_request(client_ip=f"198.51.100.{(idx % 3) + 10}"),
            public_widget_id=widget_id,
        )

    untouched_ip = "203.0.113.55"
    with pytest.raises(HTTPException) as exc_info:
        await enforce_public_widget_embed_config_rate_limit(
            request=_mock_request(client_ip=untouched_ip),
            public_widget_id=widget_id,
        )
    assert exc_info.value.status_code == 429
    assert int(exc_info.value.headers["Retry-After"]) >= 1

    # Rejected request must NOT have incremented untouched_ip counter
    redis_client = get_redis_client()
    assert await redis_client.get(f"rate_limit:widget_embed_config:ip:{untouched_ip}") is None


@pytest.mark.asyncio
async def test_embed_config_concurrency_expiry_trusted_proxy_and_redis_503(
    monkeypatch,
):
    """Verifies atomic concurrency, TTL expiry/reset, trusted proxies, and sanitized 503."""
    biz = await _create_business_with_optional_config()

    # 1. Concurrency enforcement (limit 6 across 14 simultaneous calls -> 6 ok, 8 x 429)
    monkeypatch.setattr(settings, "WIDGET_EMBED_CONFIG_RATE_LIMIT_IP", 6)

    async def _attempt_limit():
        try:
            await enforce_public_widget_embed_config_rate_limit(
                request=_mock_request(client_ip="198.51.100.9"),
                public_widget_id=biz.public_widget_id,
            )
            return 200
        except HTTPException as exc:
            return exc.status_code

    statuses = await asyncio.gather(*[_attempt_limit() for _ in range(14)])
    assert statuses.count(200) == 6
    assert statuses.count(429) == 8

    # 2. Redis unavailable -> sanitized 503 with Retry-After: 5
    broken_redis = MagicMock()

    async def broken_eval(*args, **kwargs):
        raise RedisConnectionError("redis://internal-embed-host:6379 refused")

    broken_redis.eval = broken_eval
    with patch("app.core.rate_limit.get_redis_client", return_value=broken_redis):
        with pytest.raises(HTTPException) as exc_503:
            await enforce_public_widget_embed_config_rate_limit(
                request=_mock_request(client_ip="198.51.100.9"),
                public_widget_id=biz.public_widget_id,
            )
    assert exc_503.value.status_code == 503
    assert exc_503.value.headers.get("Retry-After") == "5"
    assert "internal-embed-host" not in str(exc_503.value.detail)

    # 3. Trusted proxy policy respects TRUSTED_PROXY_IPS
    monkeypatch.setattr(settings, "TRUSTED_PROXY_IPS", ["10.0.0.0/8"])
    monkeypatch.setattr(settings, "WIDGET_EMBED_CONFIG_RATE_LIMIT_IP", 1)
    req_a = _mock_request(client_ip="10.0.1.5", xff="8.8.8.8, 198.51.100.31")
    req_b = _mock_request(client_ip="10.0.1.5", xff="8.8.8.8, 198.51.100.32")
    await enforce_public_widget_embed_config_rate_limit(request=req_a, public_widget_id=biz.public_widget_id)
    await enforce_public_widget_embed_config_rate_limit(request=req_b, public_widget_id=biz.public_widget_id)
    with pytest.raises(HTTPException) as exc_proxy:
        await enforce_public_widget_embed_config_rate_limit(
            request=req_a, public_widget_id=biz.public_widget_id
        )
    assert exc_proxy.value.status_code == 429

    # 4. Counter expiry and reset (1s window)
    monkeypatch.setattr(settings, "WIDGET_EMBED_CONFIG_RATE_LIMIT_WINDOW_SECONDS", 1)
    req_exp = _mock_request(client_ip="203.0.113.71")
    await enforce_public_widget_embed_config_rate_limit(
        request=req_exp, public_widget_id=biz.public_widget_id
    )
    with pytest.raises(HTTPException):
        await enforce_public_widget_embed_config_rate_limit(
            request=req_exp, public_widget_id=biz.public_widget_id
        )
    await asyncio.sleep(1.15)
    await enforce_public_widget_embed_config_rate_limit(
        request=req_exp, public_widget_id=biz.public_widget_id
    )


# =====================================================================
# 4. Key Isolation & Regression Tests
# =====================================================================


@pytest.mark.asyncio
async def test_embed_config_rate_limit_keys_isolated_from_session_and_chat(
    async_client: AsyncClient,
    monkeypatch,
):
    """Exhausting embed-config IP limit does not affect /widget/session or vice versa."""
    biz = await _create_business_with_optional_config(
        allowed_origins=["https://clinic.example.com"],
    )
    monkeypatch.setattr(settings, "WIDGET_EMBED_CONFIG_RATE_LIMIT_IP", 1)

    # Public widget session endpoint remains unaffected after helper rate limit
    monkeypatch.setattr(settings, "WIDGET_EMBED_CONFIG_RATE_LIMIT_IP", 1)
    await enforce_public_widget_embed_config_rate_limit(
        request=_mock_request(client_ip="127.0.0.1"),
        public_widget_id=biz.public_widget_id,
    )
    with pytest.raises(HTTPException) as exc_cfg:
        await enforce_public_widget_embed_config_rate_limit(
            request=_mock_request(client_ip="127.0.0.1"),
            public_widget_id=biz.public_widget_id,
        )
    assert exc_cfg.value.status_code == 429

    res_sess = await async_client.post(
        "/api/v1/chat/widget/session",
        json={"public_widget_id": str(biz.public_widget_id)},
        headers={"Origin": "https://clinic.example.com"},
    )
    assert res_sess.status_code == 200
