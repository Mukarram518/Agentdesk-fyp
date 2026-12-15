"""Tests for Authenticated Internal Widget Embed Config & Rate Limiting (Phase 7B.1.4).

Verifies:
1. HMAC-SHA256 canonical signing parity with Node.js (shared fixed test vector),
   header presence, timestamp skew window (+/-60s), constant-time verification,
   wrong method/path/widget rejection, malformed nonce rejection, and missing secret -> 503.
2. Atomic Redis nonce replay protection (internal_widget_config:nonce:{nonce}, EX 120, NX),
   concurrent replay resistance, and fail-closed 503 on Redis unavailability.
3. Dedicated internal per-widget Redis rate limiter (120/60s default, Retry-After,
   concurrency, TTL expiry, Redis 503, no IP rate limit bucket, and complete isolation
   from public embed-config limits).
4. Dedicated GET /api/v1/internal/widget/embed-config endpoint behavior:
   include_in_schema=False, no public CORS reflection, 404 unknown/inactive,
   chat_enabled=False preserved, sanitized response without secrets or internal headers.
"""

import asyncio
import secrets
import time
from typing import Dict, List, Optional
from unittest.mock import patch
import uuid

from fastapi import HTTPException
from httpx import AsyncClient
from pydantic import SecretStr
import pytest
import pytest_asyncio
from redis.exceptions import ConnectionError as RedisConnectionError

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.core.internal_auth import (
    INTERNAL_NONCE_HEADER,
    INTERNAL_SIGNATURE_HEADER,
    INTERNAL_TIMESTAMP_HEADER,
    INTERNAL_WIDGET_EMBED_CONFIG_PATH,
    build_internal_embed_config_canonical_message,
    sign_internal_embed_config_request,
    verify_internal_widget_config_request,
)
from app.core.rate_limit import enforce_internal_widget_embed_config_rate_limit
from app.core.redis import get_redis_client
from app.main import app
from app.models.agent_config import AgentConfig
from app.models.business import Business

settings = get_settings()
TEST_INTERNAL_SECRET = "0123456789abcdef0123456789abcdef_test_secret"
TEST_VECTOR_WIDGET_ID = uuid.UUID("550e8400-e29b-41d4-a716-446655440000")
TEST_VECTOR_TIMESTAMP = "1700000000"
TEST_VECTOR_NONCE = "fixed_test_nonce_1234567890abcdef"
TEST_VECTOR_EXPECTED_SIG = (
    "04f4badc5a4eb9bd8674682d8d870dc6002ad6d505afe48addc49df8cbcfe28f"
)


@pytest_asyncio.fixture(autouse=True)
async def setup_internal_embed_test_env(monkeypatch):
    """Configures test internal HMAC secret and clears Redis rate-limit/nonce keys."""
    monkeypatch.setattr(
        settings, "INTERNAL_WIDGET_CONFIG_SECRET", SecretStr(TEST_INTERNAL_SECRET)
    )
    monkeypatch.setattr(settings, "TRUSTED_PROXY_IPS", [])
    monkeypatch.setattr(settings, "ENVIRONMENT", "testing")

    client = get_redis_client()
    for pattern in ("rate_limit:*", "internal_widget_config:nonce:*"):
        try:
            keys = await client.keys(pattern)
            if keys:
                await client.delete(*keys)
        except Exception:
            pass
    yield
    for pattern in ("rate_limit:*", "internal_widget_config:nonce:*"):
        try:
            keys = await client.keys(pattern)
            if keys:
                await client.delete(*keys)
        except Exception:
            pass


async def _create_business(
    name: str = "Apex Dental",
    allowed_origins: Optional[List[str]] = None,
    is_active: bool = True,
    create_config: bool = True,
    chat_enabled: bool = True,
    greeting: Optional[str] = "Welcome to Apex Dental!",
    language_priority: Optional[List[str]] = None,
) -> Business:
    origins = ["https://clinic.example.com"] if allowed_origins is None else allowed_origins
    async with async_session_factory() as db:
        biz = Business(
            name=name,
            slug=f"int-embed-{uuid.uuid4().hex[:8]}",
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
                voice_id="private-voice-id-must-not-leak",
                tone="helpful",
                greeting=greeting,
                language_priority=language_priority or ["en", "ur"],
            )
            db.add(cfg)

        await db.commit()
        await db.refresh(biz)
        return biz


def _signed_headers(
    public_widget_id: uuid.UUID,
    *,
    timestamp: Optional[int] = None,
    nonce: Optional[str] = None,
    secret: str = TEST_INTERNAL_SECRET,
    method: str = "GET",
    path: str = INTERNAL_WIDGET_EMBED_CONFIG_PATH,
) -> Dict[str, str]:
    ts = int(time.time()) if timestamp is None else int(timestamp)
    nonce_val = nonce if nonce is not None else secrets.token_urlsafe(24)
    sig = sign_internal_embed_config_request(
        secret=secret,
        public_widget_id=public_widget_id,
        timestamp=ts,
        nonce=nonce_val,
        method=method,
        path=path,
    )
    return {
        INTERNAL_TIMESTAMP_HEADER: str(ts),
        INTERNAL_NONCE_HEADER: nonce_val,
        INTERNAL_SIGNATURE_HEADER: sig,
    }


# =====================================================================
# 1. Internal HMAC Authentication & Replay Protection Tests
# =====================================================================


def test_shared_hmac_test_vector_matches_nodejs_digest():
    """Canonical signing format & digest must match Node.js crypto output bit-for-bit."""
    canonical = build_internal_embed_config_canonical_message(
        method="GET",
        path=INTERNAL_WIDGET_EMBED_CONFIG_PATH,
        public_widget_id=TEST_VECTOR_WIDGET_ID,
        timestamp=TEST_VECTOR_TIMESTAMP,
        nonce=TEST_VECTOR_NONCE,
    )
    assert canonical == (
        "v1\nGET\n/api/v1/internal/widget/embed-config\n"
        f"{TEST_VECTOR_WIDGET_ID}\n{TEST_VECTOR_TIMESTAMP}\n{TEST_VECTOR_NONCE}"
    )

    sig = sign_internal_embed_config_request(
        secret=TEST_INTERNAL_SECRET,
        public_widget_id=TEST_VECTOR_WIDGET_ID,
        timestamp=TEST_VECTOR_TIMESTAMP,
        nonce=TEST_VECTOR_NONCE,
    )
    assert sig == TEST_VECTOR_EXPECTED_SIG


@pytest.mark.asyncio
async def test_internal_auth_valid_and_boundary_timestamps(async_client: AsyncClient):
    """Valid signed request and +/-60s boundary timestamps succeed."""
    biz = await _create_business()
    headers = _signed_headers(biz.public_widget_id)

    res = await async_client.get(
        INTERNAL_WIDGET_EMBED_CONFIG_PATH,
        params={"public_widget_id": str(biz.public_widget_id)},
        headers=headers,
    )
    assert res.status_code == 200
    assert res.json()["business_name"] == "Apex Dental"

    # Boundary +/-60s succeeds at direct verifier level
    now_ts = 1700001000
    for skew in (-60, 60):
        nonce = secrets.token_urlsafe(24)
        sig = sign_internal_embed_config_request(
            secret=TEST_INTERNAL_SECRET,
            public_widget_id=biz.public_widget_id,
            timestamp=now_ts + skew,
            nonce=nonce,
        )
        await verify_internal_widget_config_request(
            public_widget_id=biz.public_widget_id,
            timestamp_header=str(now_ts + skew),
            nonce_header=nonce,
            signature_header=sig,
            now_epoch_seconds=now_ts,
        )


@pytest.mark.asyncio
async def test_internal_auth_rejects_invalid_missing_tampered_headers(
    async_client: AsyncClient,
):
    """Rejects missing headers, invalid signatures, malformed/expired/future timestamps, wrong method/path/widget."""
    biz = await _create_business()
    other_widget_id = uuid.uuid4()
    now_ts = int(time.time())

    # 1. Missing headers
    res = await async_client.get(
        INTERNAL_WIDGET_EMBED_CONFIG_PATH,
        params={"public_widget_id": str(biz.public_widget_id)},
    )
    assert res.status_code == 401

    # 2. Invalid signature
    bad_sig_headers = _signed_headers(biz.public_widget_id, timestamp=now_ts)
    bad_sig_headers[INTERNAL_SIGNATURE_HEADER] = "a" * 64
    res = await async_client.get(
        INTERNAL_WIDGET_EMBED_CONFIG_PATH,
        params={"public_widget_id": str(biz.public_widget_id)},
        headers=bad_sig_headers,
    )
    assert res.status_code == 401
    # Failed HMAC must NOT burn the nonce
    client = get_redis_client()
    assert (
        await client.get(
            f"internal_widget_config:nonce:{bad_sig_headers[INTERNAL_NONCE_HEADER]}"
        )
        is None
    )

    # 3. Malformed timestamps
    for bad_ts in ("not-an-int", "-100", "1700000000.5", ""):
        res = await async_client.get(
            INTERNAL_WIDGET_EMBED_CONFIG_PATH,
            params={"public_widget_id": str(biz.public_widget_id)},
            headers={
                INTERNAL_TIMESTAMP_HEADER: bad_ts,
                INTERNAL_NONCE_HEADER: secrets.token_urlsafe(24),
                INTERNAL_SIGNATURE_HEADER: "b" * 64,
            },
        )
        assert res.status_code == 401

    # 4. Expired and far-future timestamps (> 60s skew)
    for bad_ts_val in (now_ts - 61, now_ts + 61):
        expired_headers = _signed_headers(biz.public_widget_id, timestamp=bad_ts_val)
        res = await async_client.get(
            INTERNAL_WIDGET_EMBED_CONFIG_PATH,
            params={"public_widget_id": str(biz.public_widget_id)},
            headers=expired_headers,
        )
        assert res.status_code == 401

    # 5. Wrong method signature (POST signature sent to GET)
    wrong_method_headers = _signed_headers(
        biz.public_widget_id, timestamp=now_ts, method="POST"
    )
    res = await async_client.get(
        INTERNAL_WIDGET_EMBED_CONFIG_PATH,
        params={"public_widget_id": str(biz.public_widget_id)},
        headers=wrong_method_headers,
    )
    assert res.status_code == 401

    # 6. Wrong path signature
    wrong_path_headers = _signed_headers(
        biz.public_widget_id,
        timestamp=now_ts,
        path="/api/v1/chat/widget/embed-config",
    )
    res = await async_client.get(
        INTERNAL_WIDGET_EMBED_CONFIG_PATH,
        params={"public_widget_id": str(biz.public_widget_id)},
        headers=wrong_path_headers,
    )
    assert res.status_code == 401

    # 7. Wrong widget UUID signature
    wrong_widget_headers = _signed_headers(other_widget_id, timestamp=now_ts)
    res = await async_client.get(
        INTERNAL_WIDGET_EMBED_CONFIG_PATH,
        params={"public_widget_id": str(biz.public_widget_id)},
        headers=wrong_widget_headers,
    )
    assert res.status_code == 401

    # 8. Malformed nonces rejected
    for bad_nonce in (
        "too_short",
        "nonce:with:colon:1234567890abcdef",
        "nonce with space 1234567890abcdef",
        "nonce*wildcard*1234567890abcdef",
    ):
        bad_nonce_headers = _signed_headers(
            biz.public_widget_id, timestamp=now_ts, nonce=bad_nonce
        )
        res = await async_client.get(
            INTERNAL_WIDGET_EMBED_CONFIG_PATH,
            params={"public_widget_id": str(biz.public_widget_id)},
            headers=bad_nonce_headers,
        )
        assert res.status_code == 401


@pytest.mark.asyncio
async def test_internal_auth_missing_or_weak_secret_fails_closed_503(
    async_client: AsyncClient,
    monkeypatch,
):
    """Missing or weak INTERNAL_WIDGET_CONFIG_SECRET returns sanitized HTTP 503."""
    biz = await _create_business()
    headers = _signed_headers(biz.public_widget_id)

    for weak in (None, SecretStr(""), SecretStr("short-secret")):
        monkeypatch.setattr(settings, "INTERNAL_WIDGET_CONFIG_SECRET", weak)
        res = await async_client.get(
            INTERNAL_WIDGET_EMBED_CONFIG_PATH,
            params={"public_widget_id": str(biz.public_widget_id)},
            headers=headers,
        )
        assert res.status_code == 503
        assert "Retry-After" in res.headers
        assert TEST_INTERNAL_SECRET not in res.text


@pytest.mark.asyncio
async def test_nonce_replay_and_concurrency_protection(async_client: AsyncClient):
    """Reusing a valid nonce is rejected with 401, including under concurrency, with 120s TTL."""
    biz = await _create_business()
    fixed_nonce = secrets.token_urlsafe(24)
    headers = _signed_headers(biz.public_widget_id, nonce=fixed_nonce)

    first = await async_client.get(
        INTERNAL_WIDGET_EMBED_CONFIG_PATH,
        params={"public_widget_id": str(biz.public_widget_id)},
        headers=headers,
    )
    assert first.status_code == 200

    # Verify Redis key & TTL
    redis_client = get_redis_client()
    nonce_key = f"internal_widget_config:nonce:{fixed_nonce}"
    assert await redis_client.get(nonce_key) == "1"
    ttl = await redis_client.ttl(nonce_key)
    assert 100 <= ttl <= 120

    replay = await async_client.get(
        INTERNAL_WIDGET_EMBED_CONFIG_PATH,
        params={"public_widget_id": str(biz.public_widget_id)},
        headers=headers,
    )
    assert replay.status_code == 401

    # Concurrent race on a fresh nonce must allow strictly 1 request
    concurrent_nonce = secrets.token_urlsafe(24)
    concurrent_headers = _signed_headers(biz.public_widget_id, nonce=concurrent_nonce)
    results = await asyncio.gather(
        *[
            async_client.get(
                INTERNAL_WIDGET_EMBED_CONFIG_PATH,
                params={"public_widget_id": str(biz.public_widget_id)},
                headers=concurrent_headers,
            )
            for _ in range(6)
        ]
    )
    statuses = [r.status_code for r in results]
    assert statuses.count(200) == 1
    assert statuses.count(401) == 5


@pytest.mark.asyncio
async def test_redis_unavailable_during_nonce_verification_returns_503(
    async_client: AsyncClient,
):
    """If Redis is unavailable during nonce SET NX EX, fail closed with sanitized 503."""
    biz = await _create_business()
    headers = _signed_headers(biz.public_widget_id)

    class BrokenRedis:
        async def set(self, *args, **kwargs):
            raise RedisConnectionError("Redis offline")

    with patch("app.core.internal_auth.get_redis_client", return_value=BrokenRedis()):
        res = await async_client.get(
            INTERNAL_WIDGET_EMBED_CONFIG_PATH,
            params={"public_widget_id": str(biz.public_widget_id)},
            headers=headers,
        )
    assert res.status_code == 503
    assert res.headers.get("Retry-After") == "5"
    assert "Redis offline" not in res.text


# =====================================================================
# 2. Internal Per-Widget Rate-Limit Tests
# =====================================================================


@pytest.mark.asyncio
async def test_internal_per_widget_rate_limit_concurrency_expiry_and_isolation(
    async_client: AsyncClient,
    monkeypatch,
):
    """Internal limiter isolates by widget without IP bucketing, recovers on expiry, and isolates from public."""
    assert settings.INTERNAL_WIDGET_CONFIG_RATE_LIMIT_WIDGET == 120
    assert settings.INTERNAL_WIDGET_CONFIG_RATE_LIMIT_WINDOW_SECONDS == 60

    biz_a = await _create_business(name="Biz Alpha")
    biz_b = await _create_business(name="Biz Beta")

    monkeypatch.setattr(settings, "INTERNAL_WIDGET_CONFIG_RATE_LIMIT_WIDGET", 3)
    monkeypatch.setattr(settings, "INTERNAL_WIDGET_CONFIG_RATE_LIMIT_WINDOW_SECONDS", 60)

    # 1. Concurrency check against Biz A: 6 simultaneous requests -> max 3 succeed, 3 return 429
    responses = await asyncio.gather(
        *[
            async_client.get(
                INTERNAL_WIDGET_EMBED_CONFIG_PATH,
                params={"public_widget_id": str(biz_a.public_widget_id)},
                headers=_signed_headers(biz_a.public_widget_id),
            )
            for _ in range(6)
        ]
    )
    codes = [r.status_code for r in responses]
    assert codes.count(200) == 3
    assert codes.count(429) == 3
    for r in responses:
        if r.status_code == 429:
            assert int(r.headers.get("Retry-After", "0")) >= 1

    # 2. Biz B has an independent counter and still succeeds!
    res_b = await async_client.get(
        INTERNAL_WIDGET_EMBED_CONFIG_PATH,
        params={"public_widget_id": str(biz_b.public_widget_id)},
        headers=_signed_headers(biz_b.public_widget_id),
    )
    assert res_b.status_code == 200

    # 3. Exhausting internal limit creates NO IP bucket and leaves public embed-config untouched
    redis_client = get_redis_client()
    ip_keys = await redis_client.keys("rate_limit:widget_embed_config:ip:*")
    assert ip_keys == []
    assert (
        await redis_client.get(
            f"rate_limit:widget_embed_config:widget:{biz_a.public_widget_id}"
        )
        is None
    )

    # Legacy unauthenticated public embed-config endpoint is removed (404)
    pub_res = await async_client.get(
        "/api/v1/chat/widget/embed-config",
        params={"public_widget_id": str(biz_a.public_widget_id)},
    )
    assert pub_res.status_code == 404

    # 4. Short TTL expiry resets internal counter cleanly
    biz_c = await _create_business(name="Biz Reset")
    monkeypatch.setattr(settings, "INTERNAL_WIDGET_CONFIG_RATE_LIMIT_WIDGET", 1)
    monkeypatch.setattr(settings, "INTERNAL_WIDGET_CONFIG_RATE_LIMIT_WINDOW_SECONDS", 1)
    await enforce_internal_widget_embed_config_rate_limit(biz_c.public_widget_id)
    with pytest.raises(HTTPException) as exc:
        await enforce_internal_widget_embed_config_rate_limit(biz_c.public_widget_id)
    assert exc.value.status_code == 429

    await asyncio.sleep(1.15)
    await enforce_internal_widget_embed_config_rate_limit(biz_c.public_widget_id)


@pytest.mark.asyncio
async def test_internal_rate_limit_redis_failure_returns_503():
    """Redis unavailability during internal rate limit fails closed with sanitized HTTP 503."""

    class BrokenRedis:
        async def eval(self, *args, **kwargs):
            raise RedisConnectionError("Connection lost")

    with pytest.raises(HTTPException) as exc:
        await enforce_internal_widget_embed_config_rate_limit(
            uuid.uuid4(), redis_client=BrokenRedis()
        )
    assert exc.value.status_code == 503
    assert exc.value.headers == {"Retry-After": "5"}
    assert "Connection lost" not in str(exc.value.detail)


# =====================================================================
# 3. Internal Endpoint Behavior, Data Boundary & CORS Isolation Tests
# =====================================================================


@pytest.mark.asyncio
async def test_internal_endpoint_schema_cors_isolation_and_business_states(
    async_client: AsyncClient,
):
    """Verifies schema exclusion, no customer CORS, sanitized payload, 404 states, and no leaked headers."""
    active_biz = await _create_business(
        name="Care Clinic",
        allowed_origins=["https://care.example.com"],
        chat_enabled=True,
        greeting="Assalam-o-Alaikum!",
        language_priority=["ur", "en"],
    )
    disabled_biz = await _create_business(
        name="Paused Clinic",
        allowed_origins=["https://paused.example.com"],
        chat_enabled=False,
    )
    inactive_biz = await _create_business(
        name="Inactive Clinic",
        is_active=False,
    )

    # 1. Route excluded from OpenAPI schema
    schema = app.openapi()
    assert INTERNAL_WIDGET_EMBED_CONFIG_PATH not in schema.get("paths", {})

    # 2. Valid sanitized payload + no customer CORS reflection + no secrets/internal headers echoed
    headers = _signed_headers(active_biz.public_widget_id)
    headers["Origin"] = "https://care.example.com"
    res = await async_client.get(
        INTERNAL_WIDGET_EMBED_CONFIG_PATH,
        params={"public_widget_id": str(active_biz.public_widget_id)},
        headers=headers,
    )
    assert res.status_code == 200
    assert res.headers.get("access-control-allow-origin") is None
    assert INTERNAL_SIGNATURE_HEADER.lower() not in {k.lower() for k in res.headers.keys()}
    assert INTERNAL_NONCE_HEADER.lower() not in {k.lower() for k in res.headers.keys()}

    body = res.json()
    assert body == {
        "business_name": "Care Clinic",
        "chat_enabled": True,
        "greeting": "Assalam-o-Alaikum!",
        "language_priority": ["ur", "en"],
        "allowed_origins": ["https://care.example.com"],
    }
    serialized = res.text
    assert str(active_biz.id) not in serialized
    assert str(active_biz.public_widget_id) not in serialized
    assert TEST_INTERNAL_SECRET not in serialized
    assert "private-voice-id-must-not-leak" not in serialized

    # 3. Disabled chat preserves chat_enabled=False
    disabled_res = await async_client.get(
        INTERNAL_WIDGET_EMBED_CONFIG_PATH,
        params={"public_widget_id": str(disabled_biz.public_widget_id)},
        headers=_signed_headers(disabled_biz.public_widget_id),
    )
    assert disabled_res.status_code == 200
    assert disabled_res.json()["chat_enabled"] is False

    # 4. Unknown and inactive businesses return 404
    unknown_id = uuid.uuid4()
    unknown_res = await async_client.get(
        INTERNAL_WIDGET_EMBED_CONFIG_PATH,
        params={"public_widget_id": str(unknown_id)},
        headers=_signed_headers(unknown_id),
    )
    assert unknown_res.status_code == 404

    inactive_res = await async_client.get(
        INTERNAL_WIDGET_EMBED_CONFIG_PATH,
        params={"public_widget_id": str(inactive_biz.public_widget_id)},
        headers=_signed_headers(inactive_biz.public_widget_id),
    )
    assert inactive_res.status_code == 404
