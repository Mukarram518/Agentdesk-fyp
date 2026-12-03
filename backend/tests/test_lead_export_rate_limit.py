"""Focused tests for AgentDesk Phase 8.5, Step 3 — Lead CSV Export Rate Limiting & Configuration.

Verifies:
1. Configuration defaults (5/60s user, 15/60s business, 60s window), gt=0 validation,
   env overrides, and .env.example documentation.
2. Requests below configured user & business limits succeed; exceeding either raises HTTP 429
   with Retry-After header and atomic no-partial-increment guarantees.
3. Redis TTL and fixed-window expiry/reset behavior.
4. Independent rate-limit buckets across distinct user/business identities (zero cross-tenant collisions).
5. Concurrent burst safety via MULTI_WINDOW_RATE_LIMIT_LUA (no race-condition bypass).
6. Fail-closed HTTP 503 with sanitized detail on Redis outage (no in-memory bypass).
7. Strict UUID key hygiene rejecting untrusted non-UUID inputs and invalid runtime config (500).
"""

import asyncio
from pathlib import Path
from unittest.mock import MagicMock, patch
import uuid

from fastapi import HTTPException
import pytest
import pytest_asyncio
from pydantic import ValidationError
from redis.exceptions import ConnectionError as RedisConnectionError

from app.core.config import Settings, get_settings
from app.core.rate_limit import (
    enforce_lead_export_rate_limit,
    reset_rate_limits,
)
from app.core.redis import get_redis_client


@pytest_asyncio.fixture(autouse=True)
async def clean_export_rate_limits():
    """Ensure clean Redis rate-limit state before and after every test."""
    await reset_rate_limits()
    yield
    await reset_rate_limits()


# ---------------------------------------------------------------------------
# 1. Configuration Defaults, Validation, Env Overrides & .env.example
# ---------------------------------------------------------------------------


def test_lead_export_rate_limit_config_defaults_env_overrides_and_env_example(monkeypatch):
    """Configuration exposes safe defaults, validates positive ints, honors env vars, and matches .env.example."""
    default_settings = Settings(_env_file=None)
    assert default_settings.LEAD_EXPORT_RATE_LIMIT_USER == 5
    assert default_settings.LEAD_EXPORT_RATE_LIMIT_BUSINESS == 15
    assert default_settings.LEAD_EXPORT_RATE_LIMIT_WINDOW_SECONDS == 60

    with pytest.raises(ValidationError):
        Settings(_env_file=None, LEAD_EXPORT_RATE_LIMIT_USER=0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, LEAD_EXPORT_RATE_LIMIT_BUSINESS=-1)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, LEAD_EXPORT_RATE_LIMIT_WINDOW_SECONDS=0)

    monkeypatch.setenv("LEAD_EXPORT_RATE_LIMIT_USER", "8")
    monkeypatch.setenv("LEAD_EXPORT_RATE_LIMIT_BUSINESS", "24")
    monkeypatch.setenv("LEAD_EXPORT_RATE_LIMIT_WINDOW_SECONDS", "120")
    overridden = Settings(_env_file=None)
    assert overridden.LEAD_EXPORT_RATE_LIMIT_USER == 8
    assert overridden.LEAD_EXPORT_RATE_LIMIT_BUSINESS == 24
    assert overridden.LEAD_EXPORT_RATE_LIMIT_WINDOW_SECONDS == 120

    env_example_path = Path(__file__).resolve().parent.parent / ".env.example"
    env_example_text = env_example_path.read_text(encoding="utf-8")
    assert "LEAD_EXPORT_RATE_LIMIT_USER=5" in env_example_text
    assert "LEAD_EXPORT_RATE_LIMIT_BUSINESS=15" in env_example_text
    assert "LEAD_EXPORT_RATE_LIMIT_WINDOW_SECONDS=60" in env_example_text


# ---------------------------------------------------------------------------
# 2. Allowance, Per-User Limit, Per-Business Limit & Key Namespacing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_lead_export_user_limit_allows_within_quota_and_rejects_excess():
    """Requests up to LEAD_EXPORT_RATE_LIMIT_USER (5) succeed; the 6th fails with HTTP 429 and Retry-After."""
    user_id = uuid.uuid4()
    business_id = uuid.uuid4()
    redis_client = get_redis_client()

    for _ in range(5):
        await enforce_lead_export_rate_limit(
            user_id=user_id,
            business_id=business_id,
            redis_client=redis_client,
        )

    user_key = f"rate_limit:lead_export:user:{user_id}"
    biz_key = f"rate_limit:lead_export:biz:{business_id}"
    assert int(await redis_client.get(user_key)) == 5
    assert int(await redis_client.get(biz_key)) == 5

    user_ttl = await redis_client.ttl(user_key)
    biz_ttl = await redis_client.ttl(biz_key)
    assert 1 <= user_ttl <= 60
    assert 1 <= biz_ttl <= 60

    with pytest.raises(HTTPException) as exc:
        await enforce_lead_export_rate_limit(
            user_id=user_id,
            business_id=business_id,
            redis_client=redis_client,
        )
    assert exc.value.status_code == 429
    assert int(exc.value.headers["Retry-After"]) >= 1
    assert "Too many lead export requests" in exc.value.detail

    # Counter must NOT increment on rejected requests
    assert int(await redis_client.get(user_key)) == 5
    assert int(await redis_client.get(biz_key)) == 5


@pytest.mark.asyncio
async def test_lead_export_business_limit_across_multiple_users_and_tenant_isolation():
    """Business cap (15/60s) blocks the 16th request across users while keeping other tenants isolated."""
    biz_a = uuid.uuid4()
    biz_b = uuid.uuid4()
    users_a = [uuid.uuid4() for _ in range(4)]
    user_b = uuid.uuid4()
    redis_client = get_redis_client()

    # 15 allowed calls distributed across 4 users (each stays below per-user limit of 5)
    for idx in range(15):
        await enforce_lead_export_rate_limit(
            user_id=users_a[idx % len(users_a)],
            business_id=biz_a,
            redis_client=redis_client,
        )

    # 16th call for biz_a from a 5th user (user counter 0 < 5) must fail on biz_a cap -> 429
    fresh_user_a = uuid.uuid4()
    with pytest.raises(HTTPException) as exc_biz:
        await enforce_lead_export_rate_limit(
            user_id=fresh_user_a,
            business_id=biz_a,
            redis_client=redis_client,
        )
    assert exc_biz.value.status_code == 429
    assert int(exc_biz.value.headers["Retry-After"]) >= 1
    # Atomic pre-check prevented incrementing fresh_user_a's counter
    assert await redis_client.get(f"rate_limit:lead_export:user:{fresh_user_a}") is None

    # Business B + User B must remain completely unaffected
    for _ in range(5):
        await enforce_lead_export_rate_limit(
            user_id=user_b,
            business_id=biz_b,
            redis_client=redis_client,
        )
    assert int(await redis_client.get(f"rate_limit:lead_export:biz:{biz_b}")) == 5


@pytest.mark.asyncio
async def test_lead_export_different_users_isolated_within_same_business():
    """User 1 hitting the 5/min user limit does not block User 2 in the same business."""
    biz_id = uuid.uuid4()
    user_1 = uuid.uuid4()
    user_2 = uuid.uuid4()
    redis_client = get_redis_client()

    for _ in range(5):
        await enforce_lead_export_rate_limit(
            user_id=user_1,
            business_id=biz_id,
            redis_client=redis_client,
        )
    with pytest.raises(HTTPException) as exc_u1:
        await enforce_lead_export_rate_limit(
            user_id=user_1,
            business_id=biz_id,
            redis_client=redis_client,
        )
    assert exc_u1.value.status_code == 429

    # User 2 still has full personal quota (5) within the business cap (15)
    for _ in range(5):
        await enforce_lead_export_rate_limit(
            user_id=user_2,
            business_id=biz_id,
            redis_client=redis_client,
        )
    assert int(await redis_client.get(f"rate_limit:lead_export:biz:{biz_id}")) == 10


# ---------------------------------------------------------------------------
# 3. Window Expiry & Atomic Concurrency Safety
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_lead_export_window_expiry_resets_quota(monkeypatch):
    """Rate limit counter resets cleanly after LEAD_EXPORT_RATE_LIMIT_WINDOW_SECONDS elapses."""
    current_settings = get_settings()
    monkeypatch.setattr(current_settings, "LEAD_EXPORT_RATE_LIMIT_USER", 2)
    monkeypatch.setattr(current_settings, "LEAD_EXPORT_RATE_LIMIT_BUSINESS", 10)
    monkeypatch.setattr(current_settings, "LEAD_EXPORT_RATE_LIMIT_WINDOW_SECONDS", 1)

    user_id = uuid.uuid4()
    business_id = uuid.uuid4()

    await enforce_lead_export_rate_limit(user_id=user_id, business_id=business_id)
    await enforce_lead_export_rate_limit(user_id=user_id, business_id=business_id)

    with pytest.raises(HTTPException) as exc:
        await enforce_lead_export_rate_limit(user_id=user_id, business_id=business_id)
    assert exc.value.status_code == 429

    await asyncio.sleep(1.15)
    await enforce_lead_export_rate_limit(user_id=user_id, business_id=business_id)


@pytest.mark.asyncio
async def test_lead_export_concurrent_requests_atomic_lua_enforcement():
    """Concurrent burst of 12 export attempts allows strictly 5 and rejects 7 with HTTP 429."""
    user_id = uuid.uuid4()
    business_id = uuid.uuid4()

    results = await asyncio.gather(
        *[
            enforce_lead_export_rate_limit(
                user_id=user_id,
                business_id=business_id,
            )
            for _ in range(12)
        ],
        return_exceptions=True,
    )

    allowed_count = sum(1 for item in results if item is None)
    blocked = [
        item
        for item in results
        if isinstance(item, HTTPException) and item.status_code == 429
    ]
    assert allowed_count == 5
    assert len(blocked) == 7

    redis_client = get_redis_client()
    assert int(await redis_client.get(f"rate_limit:lead_export:user:{user_id}")) == 5
    assert int(await redis_client.get(f"rate_limit:lead_export:biz:{business_id}")) == 5


# ---------------------------------------------------------------------------
# 4. Fail-Closed Redis Errors, Key Hygiene & Invalid Config Guards
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_lead_export_rate_limit_fails_closed_on_redis_errors():
    """Redis unavailability or errors fail closed with sanitized HTTP 503 (never silent bypass)."""
    user_id = uuid.uuid4()
    business_id = uuid.uuid4()

    broken_redis = MagicMock()

    async def broken_eval(*args, **kwargs):
        raise RedisConnectionError("redis://secret-host:6379/0 connection refused")

    broken_redis.eval = broken_eval

    with pytest.raises(HTTPException) as exc_broken:
        await enforce_lead_export_rate_limit(
            user_id=user_id,
            business_id=business_id,
            redis_client=broken_redis,
        )
    assert exc_broken.value.status_code == 503
    assert exc_broken.value.headers == {"Retry-After": "5"}
    assert "secret-host" not in exc_broken.value.detail
    assert "6379" not in exc_broken.value.detail

    with patch("app.core.rate_limit.get_redis_client", return_value=None):
        with pytest.raises(HTTPException) as exc_none:
            await enforce_lead_export_rate_limit(
                user_id=user_id,
                business_id=business_id,
            )
    assert exc_none.value.status_code == 503
    assert exc_none.value.headers == {"Retry-After": "5"}


@pytest.mark.asyncio
async def test_lead_export_rejects_untrusted_non_uuid_keys_and_invalid_config(monkeypatch):
    """Non-UUID identities and invalid limit values are rejected without polluting Redis keys."""
    redis_client = get_redis_client()
    valid_uuid = uuid.uuid4()

    for bad_identity in ("*", "rate_limit:*", "evil:key:injection", "", None, 123):
        with pytest.raises(HTTPException) as exc_user:
            await enforce_lead_export_rate_limit(
                user_id=bad_identity,  # type: ignore[arg-type]
                business_id=valid_uuid,
                redis_client=redis_client,
            )
        assert exc_user.value.status_code == 500

        with pytest.raises(HTTPException) as exc_biz:
            await enforce_lead_export_rate_limit(
                user_id=valid_uuid,
                business_id=bad_identity,  # type: ignore[arg-type]
                redis_client=redis_client,
            )
        assert exc_biz.value.status_code == 500

    assert await redis_client.keys("rate_limit:lead_export:*") == []

    current_settings = get_settings()
    monkeypatch.setattr(current_settings, "LEAD_EXPORT_RATE_LIMIT_USER", 0)
    with pytest.raises(HTTPException) as exc_cfg:
        await enforce_lead_export_rate_limit(
            user_id=valid_uuid,
            business_id=uuid.uuid4(),
            redis_client=redis_client,
        )
    assert exc_cfg.value.status_code == 500
