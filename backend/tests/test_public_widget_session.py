"""Tests for Public Widget Session Exchange & Rate Limiting (Phase 7A.2.3).

Verifies POST /api/v1/chat/widget/session and ChatService.create_public_widget_session():
1. Valid public_widget_id + allowed Origin issues origin-bound, versioned public JWT.
2. Unknown/inactive businesses return 404; disabled chat, empty/disallowed origins return 403.
3. Strict Origin header validation (missing, empty, null, malformed, Referer-only return 403).
4. Atomic Redis Lua rate limiting (per-IP, per-widget, atomic TTL expiry, concurrency, fail-closed 503).
5. Anti-spoofing client IP extraction (ignores X-Forwarded-For without TRUSTED_PROXY_IPS).
6. End-to-end compatibility with /api/v1/chat/messages, rotation revocation, and origin removal.
"""

import asyncio
import base64
from datetime import datetime, timedelta, timezone
import json
from typing import List, Optional
from unittest.mock import MagicMock, patch
import uuid

from fastapi import HTTPException
from httpx import AsyncClient
import pytest
import pytest_asyncio
from redis.exceptions import ConnectionError as RedisConnectionError

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.core.rate_limit import (
    enforce_public_widget_session_rate_limit,
    get_trusted_client_ip,
)
from app.core.redis import get_redis_client
from app.core.widget_auth import verify_widget_token
from app.models.agent_config import AgentConfig
from app.models.business import Business
from app.repositories.business_repository import business_repository

settings = get_settings()
TEST_WIDGET_SECRET = "super-secret-widget-signing-key-for-tests-32b!"


@pytest_asyncio.fixture(autouse=True)
async def setup_widget_secret_and_redis(monkeypatch):
    """Configures test signing secret and cleans widget rate-limit/lock keys."""
    monkeypatch.setattr(settings, "WIDGET_TOKEN_SECRET", TEST_WIDGET_SECRET)
    monkeypatch.setattr(settings, "TRUSTED_PROXY_IPS", [])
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


async def _create_widget_business(
    allowed_origins: Optional[List[str]] = None,
    is_active: bool = True,
    chat_enabled: bool = True,
    widget_token_version: int = 1,
) -> Business:
    """Persists a Business (and optional AgentConfig) for public session tests."""
    origins = ["https://client.example.com"] if allowed_origins is None else allowed_origins
    async with async_session_factory() as db:
        biz = Business(
            name="Session Widget Biz",
            slug=f"sess-biz-{uuid.uuid4().hex[:8]}",
            allowed_origins=origins,
            is_active=is_active,
            widget_token_version=widget_token_version,
        )
        db.add(biz)
        await db.flush()

        cfg = AgentConfig(
            business_id=biz.id,
            chat_enabled=chat_enabled,
        )
        db.add(cfg)
        await db.commit()
        await db.refresh(biz)
        return biz


def _decode_jwt_payload_dict(token: str) -> dict:
    """Decodes JWT payload segment for raw claim inspection."""
    payload_b64 = token.split(".")[1]
    padded = payload_b64 + ("=" * ((4 - len(payload_b64) % 4) % 4))
    return json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))


# =====================================================================
# 1. Session Creation & JWT Claim Guarantees
# =====================================================================


@pytest.mark.asyncio
async def test_public_widget_session_success_claims_and_expiry(async_client: AsyncClient):
    """Valid public_widget_id + allowed Origin returns 200 with public, origin-bound JWT."""
    biz = await _create_widget_business(
        allowed_origins=["https://client.example.com"],
        widget_token_version=3,
    )

    before = datetime.now(timezone.utc)
    res = await async_client.post(
        "/api/v1/chat/widget/session",
        json={"public_widget_id": str(biz.public_widget_id)},
        headers={"Origin": "HTTPS://Client.Example.COM:443/"},
    )
    assert res.status_code == 200
    data = res.json()
    assert set(data.keys()) == {"token", "expires_at"}
    assert TEST_WIDGET_SECRET not in res.text

    payload = verify_widget_token(data["token"], secret=TEST_WIDGET_SECRET)
    assert payload.business_id == biz.id
    assert payload.is_preview is False
    assert payload.origin == "https://client.example.com"
    assert payload.token_version == 3
    assert payload.user_id is None

    raw_claims = _decode_jwt_payload_dict(data["token"])
    assert "user_id" not in raw_claims
    assert "is_preview" not in raw_claims or raw_claims["is_preview"] is False

    exp_dt = datetime.fromisoformat(data["expires_at"].replace("Z", "+00:00"))
    expected_minutes = settings.WIDGET_TOKEN_EXPIRE_MINUTES or 15
    assert abs((exp_dt - payload.expires_at).total_seconds()) <= 1.0
    assert abs((exp_dt - (before + timedelta(minutes=expected_minutes))).total_seconds()) <= 5.0


# =====================================================================
# 2. Business Eligibility & Configuration Checks
# =====================================================================


@pytest.mark.asyncio
async def test_public_widget_session_unknown_or_inactive_returns_404(async_client: AsyncClient):
    """Unknown public_widget_id and inactive businesses both return HTTP 404."""
    res_unknown = await async_client.post(
        "/api/v1/chat/widget/session",
        json={"public_widget_id": str(uuid.uuid4())},
        headers={"Origin": "https://client.example.com"},
    )
    assert res_unknown.status_code == 404

    inactive_biz = await _create_widget_business(is_active=False)
    res_inactive = await async_client.post(
        "/api/v1/chat/widget/session",
        json={"public_widget_id": str(inactive_biz.public_widget_id)},
        headers={"Origin": "https://client.example.com"},
    )
    assert res_inactive.status_code == 404


@pytest.mark.asyncio
async def test_public_widget_session_empty_or_disallowed_origins_return_403(
    async_client: AsyncClient,
):
    """Empty allowed_origins and non-matching Origins return HTTP 403."""
    empty_biz = await _create_widget_business(allowed_origins=[])
    res_empty = await async_client.post(
        "/api/v1/chat/widget/session",
        json={"public_widget_id": str(empty_biz.public_widget_id)},
        headers={"Origin": "https://client.example.com"},
    )
    assert res_empty.status_code == 403

    restricted_biz = await _create_widget_business(allowed_origins=["https://allowed.example.com"])
    res_disallowed = await async_client.post(
        "/api/v1/chat/widget/session",
        json={"public_widget_id": str(restricted_biz.public_widget_id)},
        headers={"Origin": "https://evil-allowed.example.com"},
    )
    assert res_disallowed.status_code == 403


@pytest.mark.asyncio
async def test_public_widget_session_disabled_chat_returns_403(async_client: AsyncClient):
    """Businesses with chat_enabled=False cannot mint public widget sessions (403)."""
    disabled_biz = await _create_widget_business(chat_enabled=False)
    res = await async_client.post(
        "/api/v1/chat/widget/session",
        json={"public_widget_id": str(disabled_biz.public_widget_id)},
        headers={"Origin": "https://client.example.com"},
    )
    assert res.status_code == 403
    assert "disabled" in res.json()["detail"].lower()


# =====================================================================
# 3. Strict Origin Header Validation
# =====================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Origin": ""},
        {"Origin": "   "},
        {"Origin": "null"},
        {"Origin": "*"},
        {"Origin": "not-a-valid-origin"},
        {"Origin": "https://client.example.com/widget"},
        {"Origin": "ftp://client.example.com"},
        {"Referer": "https://client.example.com/page"},
    ],
)
async def test_public_widget_session_invalid_or_missing_origin_returns_403(
    async_client: AsyncClient,
    headers: dict,
):
    """Missing, empty, null, wildcard, malformed, and Referer-only requests fail closed with 403."""
    biz = await _create_widget_business()
    res = await async_client.post(
        "/api/v1/chat/widget/session",
        json={"public_widget_id": str(biz.public_widget_id)},
        headers=headers,
    )
    assert res.status_code == 403
    assert "origin" in res.json()["detail"].lower()


@pytest.mark.asyncio
async def test_public_widget_session_rejects_injected_business_or_user_id(
    async_client: AsyncClient,
):
    """Request body rejects extra fields like business_id or user_id with HTTP 422."""
    biz = await _create_widget_business()

    res_biz = await async_client.post(
        "/api/v1/chat/widget/session",
        json={
            "public_widget_id": str(biz.public_widget_id),
            "business_id": str(uuid.uuid4()),
        },
        headers={"Origin": "https://client.example.com"},
    )
    assert res_biz.status_code == 422

    res_user = await async_client.post(
        "/api/v1/chat/widget/session",
        json={
            "public_widget_id": str(biz.public_widget_id),
            "user_id": str(uuid.uuid4()),
        },
        headers={"Origin": "https://client.example.com"},
    )
    assert res_user.status_code == 422


# =====================================================================
# 4. Atomic Redis Rate Limiting & Anti-Spoofing Tests
# =====================================================================


@pytest.mark.asyncio
async def test_public_widget_session_per_ip_limit_enforced_and_ignores_spoofed_xff(
    async_client: AsyncClient,
):
    """Per-IP limit rejects request N+1 with 429 + Retry-After and ignores X-Forwarded-For by default."""
    biz = await _create_widget_business()
    ip_limit = settings.WIDGET_SESSION_RATE_LIMIT_IP
    assert ip_limit == 10

    for idx in range(ip_limit):
        res = await async_client.post(
            "/api/v1/chat/widget/session",
            json={"public_widget_id": str(biz.public_widget_id)},
            headers={
                "Origin": "https://client.example.com",
                # Attacker attempts to spoof different XFF per request
                "X-Forwarded-For": f"198.51.100.{idx + 1}",
            },
        )
        assert res.status_code == 200, f"Expected 200 on request {idx + 1}, got {res.text}"

    # 11th request from same peer IP must return 429 with Retry-After even with another spoofed XFF
    blocked = await async_client.post(
        "/api/v1/chat/widget/session",
        json={"public_widget_id": str(biz.public_widget_id)},
        headers={
            "Origin": "https://client.example.com",
            "X-Forwarded-For": "203.0.113.99",
        },
    )
    assert blocked.status_code == 429
    assert "retry-after" in {k.lower() for k in blocked.headers.keys()}
    retry_after = int(blocked.headers["Retry-After"])
    assert 1 <= retry_after <= settings.WIDGET_SESSION_RATE_LIMIT_WINDOW_SECONDS

    # Verify Redis keys have positive atomic TTLs set
    redis_client = get_redis_client()
    ip_ttl = await redis_client.ttl("rate_limit:widget_session:ip:127.0.0.1")
    widget_ttl = await redis_client.ttl(f"rate_limit:widget_session:widget:{biz.public_widget_id}")
    assert 1 <= ip_ttl <= settings.WIDGET_SESSION_RATE_LIMIT_WINDOW_SECONDS
    assert 1 <= widget_ttl <= settings.WIDGET_SESSION_RATE_LIMIT_WINDOW_SECONDS


@pytest.mark.asyncio
async def test_public_widget_session_per_widget_limit_enforced(monkeypatch):
    """Per-widget limit (30/min across distinct client IPs) blocks the 31st request with 429."""
    widget_id = uuid.uuid4()
    widget_limit = settings.WIDGET_SESSION_RATE_LIMIT_WIDGET
    assert widget_limit == 30

    # Distribute 30 requests across 5 distinct client IPs (6 each < 10 per-IP limit)
    for idx in range(widget_limit):
        req = MagicMock()
        req.client = MagicMock()
        req.client.host = f"192.0.2.{(idx % 5) + 10}"
        req.headers = {}
        await enforce_public_widget_session_rate_limit(request=req, public_widget_id=widget_id)

    # 31st request from a brand-new IP still exceeds the per-widget cap (30) -> 429
    req_over = MagicMock()
    req_over.client = MagicMock()
    req_over.client.host = "192.0.2.250"
    req_over.headers = {}
    with pytest.raises(HTTPException) as exc_info:
        await enforce_public_widget_session_rate_limit(request=req_over, public_widget_id=widget_id)
    assert exc_info.value.status_code == 429
    assert exc_info.value.headers is not None
    assert int(exc_info.value.headers["Retry-After"]) >= 1


@pytest.mark.asyncio
async def test_public_widget_session_redis_counter_expires_and_resets(
    async_client: AsyncClient,
    monkeypatch,
):
    """Redis counters expire after the configured window so subsequent requests succeed."""
    biz = await _create_widget_business()
    monkeypatch.setattr(settings, "WIDGET_SESSION_RATE_LIMIT_IP", 2)
    monkeypatch.setattr(settings, "WIDGET_SESSION_RATE_LIMIT_WINDOW_SECONDS", 1)

    for _ in range(2):
        res = await async_client.post(
            "/api/v1/chat/widget/session",
            json={"public_widget_id": str(biz.public_widget_id)},
            headers={"Origin": "https://client.example.com"},
        )
        assert res.status_code == 200

    res_limited = await async_client.post(
        "/api/v1/chat/widget/session",
        json={"public_widget_id": str(biz.public_widget_id)},
        headers={"Origin": "https://client.example.com"},
    )
    assert res_limited.status_code == 429

    # Wait for atomic 1s TTL expiration in Redis
    await asyncio.sleep(1.15)

    res_after_expiry = await async_client.post(
        "/api/v1/chat/widget/session",
        json={"public_widget_id": str(biz.public_widget_id)},
        headers={"Origin": "https://client.example.com"},
    )
    assert res_after_expiry.status_code == 200


@pytest.mark.asyncio
async def test_public_widget_session_concurrent_requests_cannot_bypass_limit(
    async_client: AsyncClient,
):
    """20 concurrent session requests from one IP yield strictly 10 successes and 10 HTTP 429s."""
    biz = await _create_widget_business()

    async def hit_session():
        return await async_client.post(
            "/api/v1/chat/widget/session",
            json={"public_widget_id": str(biz.public_widget_id)},
            headers={"Origin": "https://client.example.com"},
        )

    responses = await asyncio.gather(*[hit_session() for _ in range(20)])
    statuses = [r.status_code for r in responses]
    assert statuses.count(200) == settings.WIDGET_SESSION_RATE_LIMIT_IP
    assert statuses.count(429) == 20 - settings.WIDGET_SESSION_RATE_LIMIT_IP


@pytest.mark.asyncio
async def test_public_widget_session_redis_failure_returns_sanitized_503(
    async_client: AsyncClient,
):
    """If Redis is unavailable, endpoint fails closed with sanitized HTTP 503."""
    biz = await _create_widget_business()
    broken_redis = MagicMock()
    secret_detail = "redis://secret-host:6379/0 connection refused"

    async def broken_eval(*args, **kwargs):
        raise RedisConnectionError(secret_detail)

    broken_redis.eval = broken_eval

    with patch("app.core.rate_limit.get_redis_client", return_value=broken_redis):
        res = await async_client.post(
            "/api/v1/chat/widget/session",
            json={"public_widget_id": str(biz.public_widget_id)},
            headers={"Origin": "https://client.example.com"},
        )

    assert res.status_code == 503
    assert res.headers.get("Retry-After") == "5"
    assert "secret-host" not in res.text
    assert "connection refused" not in res.text.lower()


def test_trusted_proxy_ip_extraction_policy(monkeypatch):
    """Verifies X-Forwarded-For is ignored unless direct peer matches TRUSTED_PROXY_IPS."""
    req = MagicMock()
    req.client = MagicMock()
    req.client.host = "203.0.113.5"
    req.headers = {"X-Forwarded-For": "198.51.100.20"}

    # Default empty trusted proxies -> ignores X-Forwarded-For
    monkeypatch.setattr(settings, "TRUSTED_PROXY_IPS", [])
    assert get_trusted_client_ip(req) == "203.0.113.5"

    # Non-matching proxy -> ignores X-Forwarded-For
    monkeypatch.setattr(settings, "TRUSTED_PROXY_IPS", ["10.0.0.0/8"])
    assert get_trusted_client_ip(req) == "203.0.113.5"

    # Matching trusted proxy resolves right-to-left skipping trusted hops
    req_proxy = MagicMock()
    req_proxy.client = MagicMock()
    req_proxy.client.host = "10.0.1.4"
    req_proxy.headers = {"X-Forwarded-For": "8.8.8.8, 198.51.100.77, 10.0.1.2"}
    assert get_trusted_client_ip(req_proxy) == "198.51.100.77"


# =====================================================================
# 5. Compatibility & End-to-End Flow with Chat Endpoint
# =====================================================================


@pytest.mark.asyncio
async def test_public_session_token_works_end_to_end_and_honors_rotation_and_origin_removal(
    async_client: AsyncClient,
):
    """Exchanged token authenticates against /chat/messages and stops working on rotation or origin removal."""
    biz = await _create_widget_business(allowed_origins=["https://client.example.com"])

    # 1. Exchange public_widget_id for session JWT
    sess_res = await async_client.post(
        "/api/v1/chat/widget/session",
        json={"public_widget_id": str(biz.public_widget_id)},
        headers={"Origin": "https://client.example.com"},
    )
    assert sess_res.status_code == 200
    token = sess_res.json()["token"]

    # 2. Authenticate chat turn with exchanged token
    chat_res = await async_client.post(
        "/api/v1/chat/messages",
        json={"message": "Hello from session exchange", "request_id": str(uuid.uuid4())},
        headers={"X-Widget-Token": token, "Origin": "https://client.example.com"},
    )
    assert chat_res.status_code == 200
    assert chat_res.json()["message"]["role"] == "assistant"

    # 3. Rotate public_widget_id -> old token gets 401 on chat and old public_widget_id gets 404 on session
    async with async_session_factory() as db:
        rotated = await business_repository.rotate_public_widget_id(db, business_id=biz.id)
        await db.commit()
        assert rotated is not None

    res_revoked_chat = await async_client.post(
        "/api/v1/chat/messages",
        json={"message": "After rotation", "request_id": str(uuid.uuid4())},
        headers={"X-Widget-Token": token, "Origin": "https://client.example.com"},
    )
    assert res_revoked_chat.status_code == 401

    res_old_widget = await async_client.post(
        "/api/v1/chat/widget/session",
        json={"public_widget_id": str(biz.public_widget_id)},
        headers={"Origin": "https://client.example.com"},
    )
    assert res_old_widget.status_code == 404

    # 4. Exchange with new public_widget_id succeeds, then removing origin blocks token on chat (403)
    res_new_sess = await async_client.post(
        "/api/v1/chat/widget/session",
        json={"public_widget_id": str(rotated.public_widget_id)},
        headers={"Origin": "https://client.example.com"},
    )
    assert res_new_sess.status_code == 200
    new_token = res_new_sess.json()["token"]

    async with async_session_factory() as db:
        await business_repository.update_allowed_origins(
            db, business_id=biz.id, allowed_origins=[]
        )
        await db.commit()

    res_removed_origin = await async_client.post(
        "/api/v1/chat/messages",
        json={"message": "After origin removal", "request_id": str(uuid.uuid4())},
        headers={"X-Widget-Token": new_token, "Origin": "https://client.example.com"},
    )
    assert res_removed_origin.status_code == 403


@pytest.mark.asyncio
async def test_production_origin_policy_rejects_stale_http_origins_without_affecting_other_businesses(
    async_client: AsyncClient,
    monkeypatch,
):
    """Production enforces HTTPS for public widget sessions/messages even with stale localhost HTTP origins."""
    biz_a = await _create_widget_business(
        allowed_origins=["http://127.0.0.1:4100", "https://biz-a.example.com"]
    )
    biz_b = await _create_widget_business(
        allowed_origins=["https://biz-b.example.com"]
    )

    # 1. Development environment permits configured localhost HTTP origin end-to-end
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    dev_session = await async_client.post(
        "/api/v1/chat/widget/session",
        json={"public_widget_id": str(biz_a.public_widget_id)},
        headers={"Origin": "http://127.0.0.1:4100"},
    )
    assert dev_session.status_code == 200
    stale_http_token = dev_session.json()["token"]

    dev_chat = await async_client.post(
        "/api/v1/chat/messages",
        json={"message": "Dev localhost chat", "request_id": str(uuid.uuid4())},
        headers={"X-Widget-Token": stale_http_token, "Origin": "http://127.0.0.1:4100"},
    )
    assert dev_chat.status_code == 200

    # 2. Production environment rejects stale HTTP origin on both session exchange and verified widget messages
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    prod_http_session = await async_client.post(
        "/api/v1/chat/widget/session",
        json={"public_widget_id": str(biz_a.public_widget_id)},
        headers={"Origin": "http://127.0.0.1:4100"},
    )
    assert prod_http_session.status_code == 403

    prod_http_chat = await async_client.post(
        "/api/v1/chat/messages",
        json={"message": "Prod stale localhost token", "request_id": str(uuid.uuid4())},
        headers={"X-Widget-Token": stale_http_token, "Origin": "http://127.0.0.1:4100"},
    )
    assert prod_http_chat.status_code == 403

    # 3. Approved HTTPS origins continue working for both businesses
    prod_a_https_session = await async_client.post(
        "/api/v1/chat/widget/session",
        json={"public_widget_id": str(biz_a.public_widget_id)},
        headers={"Origin": "https://biz-a.example.com"},
    )
    assert prod_a_https_session.status_code == 200
    prod_a_https_chat = await async_client.post(
        "/api/v1/chat/messages",
        json={"message": "Prod HTTPS biz A", "request_id": str(uuid.uuid4())},
        headers={
            "X-Widget-Token": prod_a_https_session.json()["token"],
            "Origin": "https://biz-a.example.com",
        },
    )
    assert prod_a_https_chat.status_code == 200

    prod_b_https_session = await async_client.post(
        "/api/v1/chat/widget/session",
        json={"public_widget_id": str(biz_b.public_widget_id)},
        headers={"Origin": "https://biz-b.example.com"},
    )
    assert prod_b_https_session.status_code == 200
    prod_b_https_chat = await async_client.post(
        "/api/v1/chat/messages",
        json={"message": "Prod HTTPS biz B", "request_id": str(uuid.uuid4())},
        headers={
            "X-Widget-Token": prod_b_https_session.json()["token"],
            "Origin": "https://biz-b.example.com",
        },
    )
    assert prod_b_https_chat.status_code == 200
