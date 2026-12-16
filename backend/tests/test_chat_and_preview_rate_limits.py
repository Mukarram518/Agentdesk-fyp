"""Focused tests for Chat Message & Preview Token Redis Rate Limiting (Phase 7A.3.1).

Verifies:
1. Chat-message multi-dimension atomic Lua limits (IP burst 5/10s, IP sustained 20/60s,
   business sustained 120/60s, public origin sustained 60/60s).
2. Separate origin buckets per business and preview skipping of the public-origin bucket.
3. Atomic no-partial-increment guarantees, concurrency safety, TTL expiry/reset, sanitized 503.
4. Anti-spoofing client IP extraction and TRUSTED_PROXY_IPS support.
5. Idempotent retries consuming rate-limit quota consistently and isolation from public session keys.
6. Preview-token limits (IP 15/60s, user 10/60s, business 30/60s), shared business behavior,
   preserved 401/403 authorization, concurrency, expiry, and fail-closed 503.
"""

import asyncio
from typing import List, Optional, Tuple
from unittest.mock import MagicMock, patch
import uuid

from fastapi import HTTPException
from httpx import AsyncClient
import pytest
import pytest_asyncio
from redis.exceptions import ConnectionError as RedisConnectionError

from app.core.config import get_settings
from tests.conftest import verify_test_user_email
from app.core.database import async_session_factory
from app.core.rate_limit import (
    enforce_chat_message_rate_limit,
    enforce_preview_token_rate_limit,
)
from app.core.redis import get_redis_client
from app.core.widget_auth import generate_widget_token
from app.models.agent_config import AgentConfig
from app.models.business import Business
from app.models.business_member import BusinessMember, MemberRole
from app.orchestrator.schemas import AgentTurnOutput, AgentType, IntentType, LanguageCode
from app.services.chat_service import chat_service

settings = get_settings()
TEST_WIDGET_SECRET = "super-secret-widget-signing-key-for-tests-32b!"


@pytest_asyncio.fixture(autouse=True)
async def setup_rate_limit_test_env(monkeypatch):
    """Configures test signing secret, dashboard origins, and cleans Redis keys."""
    monkeypatch.setattr(settings, "WIDGET_TOKEN_SECRET", TEST_WIDGET_SECRET)
    monkeypatch.setattr(settings, "FRONTEND_URL", "http://localhost:3000")
    monkeypatch.setattr(settings, "CORS_ORIGINS", ["http://localhost:3000", "http://127.0.0.1:3000"])
    monkeypatch.setattr(settings, "TRUSTED_PROXY_IPS", [])

    client = get_redis_client()
    for pattern in ("rate_limit:*", "lock:chat:*"):
        try:
            keys = await client.keys(pattern)
            if keys:
                await client.delete(*keys)
        except Exception:
            pass
    yield
    for pattern in ("rate_limit:*", "lock:chat:*"):
        try:
            keys = await client.keys(pattern)
            if keys:
                await client.delete(*keys)
        except Exception:
            pass


async def _create_business(
    allowed_origins: Optional[List[str]] = None,
    name: str = "RateLimit Biz",
) -> Business:
    origins = ["https://client.example.com"] if allowed_origins is None else allowed_origins
    async with async_session_factory() as db:
        biz = Business(
            name=name,
            slug=f"rl-biz-{uuid.uuid4().hex[:8]}",
            allowed_origins=origins,
            is_active=True,
        )
        db.add(biz)
        await db.flush()
        db.add(AgentConfig(business_id=biz.id, chat_enabled=True))
        await db.commit()
        await db.refresh(biz)
        return biz


async def _register_and_login(
    async_client: AsyncClient,
    name: str = "User",
    headers: Optional[dict] = None,
) -> Tuple[dict, str]:
    email = f"rl_{uuid.uuid4().hex[:8]}@example.com"
    password = "StrongPassword123!"
    reg_res = await async_client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "full_name": name},
        headers=headers or {},
    )
    assert reg_res.status_code == 201
    user_data = reg_res.json()["user"]
    await verify_test_user_email(email)

    login_res = await async_client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
        headers=headers or {},
    )
    assert login_res.status_code == 200
    cookie_val = login_res.cookies[settings.SESSION_COOKIE_NAME]
    async_client.cookies.clear()
    return user_data, cookie_val


async def _create_owned_business(
    async_client: AsyncClient,
    session_cookie: str,
    name: str = "Owned RL Biz",
) -> dict:
    res = await async_client.post(
        "/api/v1/businesses",
        json={"name": f"{name} {uuid.uuid4().hex[:6]}"},
        headers={"Authorization": f"Bearer {session_cookie}"},
    )
    assert res.status_code == 201
    return res.json()


def _mock_request(client_ip: str = "198.51.100.1", xff: Optional[str] = None) -> MagicMock:
    req = MagicMock()
    req.client = MagicMock()
    req.client.host = client_ip
    req.headers = {"X-Forwarded-For": xff} if xff is not None else {}
    return req


def _mock_turn_output() -> AgentTurnOutput:
    return AgentTurnOutput(
        response="Mocked safe reply.",
        language=LanguageCode.EN,
        intent=IntentType.FAQ,
        agent=AgentType.CHAT,
        confidence=0.9,
    )


# =====================================================================
# 1. Chat Message Rate Limiting Tests
# =====================================================================


@pytest.mark.asyncio
async def test_chat_ip_burst_limit_enforced_and_ignores_forged_xff(async_client: AsyncClient):
    """Enforces default 5 req / 10s IP burst limit on POST /chat/messages and ignores spoofed XFF."""
    biz = await _create_business()
    token = generate_widget_token(
        business_id=biz.id,
        secret=TEST_WIDGET_SECRET,
        origin="https://client.example.com",
        token_version=biz.widget_token_version,
    )
    assert settings.CHAT_RATE_LIMIT_IP_BURST == 5

    with patch.object(chat_service.orchestrator, "handle_turn", return_value=_mock_turn_output()):
        for idx in range(settings.CHAT_RATE_LIMIT_IP_BURST):
            res = await async_client.post(
                "/api/v1/chat/messages",
                json={"message": f"Msg {idx}", "request_id": str(uuid.uuid4())},
                headers={
                    "X-Widget-Token": token,
                    "Origin": "https://client.example.com",
                    "X-Forwarded-For": f"203.0.113.{idx + 10}",
                },
            )
            assert res.status_code == 200, res.text

        blocked = await async_client.post(
            "/api/v1/chat/messages",
            json={"message": "Msg burst overflow", "request_id": str(uuid.uuid4())},
            headers={
                "X-Widget-Token": token,
                "Origin": "https://client.example.com",
                "X-Forwarded-For": "203.0.113.250",
            },
        )
    assert blocked.status_code == 429
    retry_after = int(blocked.headers["Retry-After"])
    assert 1 <= retry_after <= settings.CHAT_RATE_LIMIT_BURST_WINDOW_SECONDS


@pytest.mark.asyncio
async def test_chat_ip_sustained_limit_enforced(async_client: AsyncClient, monkeypatch):
    """Enforces default 20 req / 60s IP sustained limit once burst limit allows >5 turns."""
    biz = await _create_business()
    token = generate_widget_token(
        business_id=biz.id,
        secret=TEST_WIDGET_SECRET,
        origin="https://client.example.com",
        token_version=biz.widget_token_version,
    )
    # Raise burst locally so sustained IP cap (20/60s) is tested directly
    monkeypatch.setattr(settings, "CHAT_RATE_LIMIT_IP_BURST", 100)
    assert settings.CHAT_RATE_LIMIT_IP_SUSTAINED == 20

    with patch.object(chat_service.orchestrator, "handle_turn", return_value=_mock_turn_output()):
        for idx in range(settings.CHAT_RATE_LIMIT_IP_SUSTAINED):
            res = await async_client.post(
                "/api/v1/chat/messages",
                json={"message": f"Sustained {idx}", "request_id": str(uuid.uuid4())},
                headers={"X-Widget-Token": token, "Origin": "https://client.example.com"},
            )
            assert res.status_code == 200

        blocked = await async_client.post(
            "/api/v1/chat/messages",
            json={"message": "Sustained overflow", "request_id": str(uuid.uuid4())},
            headers={"X-Widget-Token": token, "Origin": "https://client.example.com"},
        )
    assert blocked.status_code == 429
    assert 1 <= int(blocked.headers["Retry-After"]) <= settings.CHAT_RATE_LIMIT_WINDOW_SECONDS


@pytest.mark.asyncio
async def test_chat_business_limit_enforced_across_distinct_ips(monkeypatch):
    """Default 120/60s business sustained cap blocks request 121 even across distinct client IPs."""
    biz_id = uuid.uuid4()
    monkeypatch.setattr(settings, "CHAT_RATE_LIMIT_ORIGIN_SUSTAINED", 500)
    assert settings.CHAT_RATE_LIMIT_BUSINESS_SUSTAINED == 120

    # Use preview=True or raised origin cap across 40 distinct IPs (3 each < 5 burst)
    for idx in range(settings.CHAT_RATE_LIMIT_BUSINESS_SUSTAINED):
        req = _mock_request(client_ip=f"198.51.{(idx // 40) + 1}.{(idx % 40) + 1}")
        await enforce_chat_message_rate_limit(
            request=req,
            business_id=biz_id,
            is_preview=False,
            origin="https://store.example.com",
        )

    req_over = _mock_request(client_ip="203.0.113.199")
    with pytest.raises(HTTPException) as exc_info:
        await enforce_chat_message_rate_limit(
            request=req_over,
            business_id=biz_id,
            is_preview=False,
            origin="https://store.example.com",
        )
    assert exc_info.value.status_code == 429
    assert exc_info.value.headers is not None
    assert int(exc_info.value.headers["Retry-After"]) >= 1


@pytest.mark.asyncio
async def test_chat_public_origin_limit_and_separate_origin_buckets():
    """Default 60/60s origin cap isolates site A from site B on the same business."""
    biz_id = uuid.uuid4()
    assert settings.CHAT_RATE_LIMIT_ORIGIN_SUSTAINED == 60

    for idx in range(settings.CHAT_RATE_LIMIT_ORIGIN_SUSTAINED):
        req = _mock_request(client_ip=f"192.0.2.{(idx % 20) + 10}")
        await enforce_chat_message_rate_limit(
            request=req,
            business_id=biz_id,
            is_preview=False,
            origin="HTTPS://Site-A.Example.com/",
        )

    # Site A request 61 from fresh IP -> blocked 429
    with pytest.raises(HTTPException) as exc_a:
        await enforce_chat_message_rate_limit(
            request=_mock_request(client_ip="192.0.2.200"),
            business_id=biz_id,
            is_preview=False,
            origin="https://site-a.example.com",
        )
    assert exc_a.value.status_code == 429

    # Site B on the same business retains its own origin bucket -> succeeds
    await enforce_chat_message_rate_limit(
        request=_mock_request(client_ip="192.0.2.201"),
        business_id=biz_id,
        is_preview=False,
        origin="https://site-b.example.com",
    )


@pytest.mark.asyncio
async def test_chat_preview_skips_public_origin_bucket_and_checks_atomicity(
    async_client: AsyncClient,
    monkeypatch,
):
    """Preview turns create no origin bucket, and rejected requests do not partially increment other counters."""
    owner_user, session_cookie = await _register_and_login(async_client, name="Preview RL Owner")
    biz = await _create_owned_business(async_client, session_cookie, name="Preview Bucket Biz")
    biz_id = uuid.UUID(biz["id"])

    token_res = await async_client.post(
        "/api/v1/chat/preview-token",
        headers={"Authorization": f"Bearer {session_cookie}"},
    )
    assert token_res.status_code == 200
    preview_token = token_res.json()["token"]

    with patch.object(chat_service.orchestrator, "handle_turn", return_value=_mock_turn_output()):
        res_preview = await async_client.post(
            "/api/v1/chat/messages",
            json={"message": "Preview turn", "request_id": str(uuid.uuid4())},
            headers={"X-Widget-Token": preview_token, "Origin": "http://localhost:3000"},
        )
    assert res_preview.status_code == 200

    redis_client = get_redis_client()
    origin_keys = await redis_client.keys("rate_limit:chat_msg:origin:*")
    assert origin_keys == []

    # Atomicity check: exhaust public origin cap on fresh business, then verify fresh IP counter stays untouched (None)
    monkeypatch.setattr(settings, "CHAT_RATE_LIMIT_ORIGIN_SUSTAINED", 2)
    other_biz_id = uuid.uuid4()
    for idx in range(2):
        await enforce_chat_message_rate_limit(
            request=_mock_request(client_ip=f"198.51.100.{idx + 50}"),
            business_id=other_biz_id,
            is_preview=False,
            origin="https://atomic-site.example",
        )

    untouched_ip = "203.0.113.77"
    with pytest.raises(HTTPException) as exc_atomic:
        await enforce_chat_message_rate_limit(
            request=_mock_request(client_ip=untouched_ip),
            business_id=other_biz_id,
            is_preview=False,
            origin="https://atomic-site.example",
        )
    assert exc_atomic.value.status_code == 429
    assert await redis_client.get(f"rate_limit:chat_msg:ip_burst:{untouched_ip}") is None
    assert await redis_client.get(f"rate_limit:chat_msg:ip:{untouched_ip}") is None


@pytest.mark.asyncio
async def test_chat_rate_limit_concurrency_expiry_trusted_proxy_and_redis_503(
    async_client: AsyncClient,
    monkeypatch,
):
    """Verifies atomic concurrency enforcement, window expiry reset, trusted proxy resolution, and 503."""
    biz = await _create_business()
    token = generate_widget_token(
        business_id=biz.id,
        secret=TEST_WIDGET_SECRET,
        origin="https://client.example.com",
        token_version=biz.widget_token_version,
    )

    # 1. Concurrency: 12 simultaneous turns from one IP yield strictly 5 x 200 and 7 x 429
    with patch.object(chat_service.orchestrator, "handle_turn", return_value=_mock_turn_output()):
        responses = await asyncio.gather(
            *[
                async_client.post(
                    "/api/v1/chat/messages",
                    json={"message": f"Concurrent {i}", "request_id": str(uuid.uuid4())},
                    headers={"X-Widget-Token": token, "Origin": "https://client.example.com"},
                )
                for i in range(12)
            ]
        )
    statuses = [r.status_code for r in responses]
    assert statuses.count(200) == 5
    assert statuses.count(429) == 7

    # 2. Redis unavailable -> sanitized 503 with Retry-After: 5
    broken_redis = MagicMock()
    secret_err = "redis://internal-redis-host:6379 auth failed"

    async def broken_eval(*args, **kwargs):
        raise RedisConnectionError(secret_err)

    broken_redis.eval = broken_eval
    with patch("app.core.rate_limit.get_redis_client", return_value=broken_redis):
        res_503 = await async_client.post(
            "/api/v1/chat/messages",
            json={"message": "Redis down", "request_id": str(uuid.uuid4())},
            headers={"X-Widget-Token": token, "Origin": "https://client.example.com"},
        )
    assert res_503.status_code == 503
    assert res_503.headers.get("Retry-After") == "5"
    assert "internal-redis-host" not in res_503.text

    # 3. Trusted proxy handling isolates forwarded client IPs
    monkeypatch.setattr(settings, "TRUSTED_PROXY_IPS", ["10.0.0.0/8"])
    monkeypatch.setattr(settings, "CHAT_RATE_LIMIT_IP_BURST", 1)
    proxy_req_a = _mock_request(client_ip="10.0.1.9", xff="8.8.8.8, 198.51.100.11")
    proxy_req_b = _mock_request(client_ip="10.0.1.9", xff="8.8.8.8, 198.51.100.12")
    await enforce_chat_message_rate_limit(
        request=proxy_req_a, business_id=biz.id, is_preview=True
    )
    # Different forwarded client IP gets its own bucket; same forwarded IP is blocked
    await enforce_chat_message_rate_limit(
        request=proxy_req_b, business_id=biz.id, is_preview=True
    )
    with pytest.raises(HTTPException) as exc_proxy:
        await enforce_chat_message_rate_limit(
            request=proxy_req_a, business_id=biz.id, is_preview=True
        )
    assert exc_proxy.value.status_code == 429

    # 4. Expiry & reset with 1s window
    monkeypatch.setattr(settings, "CHAT_RATE_LIMIT_BURST_WINDOW_SECONDS", 1)
    expiry_req = _mock_request(client_ip="198.51.100.222")
    await enforce_chat_message_rate_limit(
        request=expiry_req, business_id=biz.id, is_preview=True
    )
    with pytest.raises(HTTPException):
        await enforce_chat_message_rate_limit(
            request=expiry_req, business_id=biz.id, is_preview=True
        )
    await asyncio.sleep(1.15)
    await enforce_chat_message_rate_limit(
        request=expiry_req, business_id=biz.id, is_preview=True
    )


@pytest.mark.asyncio
async def test_chat_idempotent_retries_consume_quota_and_session_keys_stay_isolated(
    async_client: AsyncClient,
):
    """Idempotent retries count toward rate limit (preventing retry storms), and session keys stay isolated."""
    biz = await _create_business()
    token = generate_widget_token(
        business_id=biz.id,
        secret=TEST_WIDGET_SECRET,
        origin="https://client.example.com",
        token_version=biz.widget_token_version,
    )
    fixed_request_id = str(uuid.uuid4())
    payload = {"message": "Retry storm check", "request_id": fixed_request_id}
    headers = {"X-Widget-Token": token, "Origin": "https://client.example.com"}

    with patch.object(chat_service.orchestrator, "handle_turn", return_value=_mock_turn_output()) as mock_turn:
        responses = []
        for _ in range(5):
            r = await async_client.post("/api/v1/chat/messages", json=payload, headers=headers)
            assert r.status_code == 200
            responses.append(r.json())

        # All 5 retries returned the exact same conversation/message ID with only 1 orchestrator run
        assert len({x["message"]["id"] for x in responses}) == 1
        assert mock_turn.call_count == 1

        # 6th retry is stopped by rate limit BEFORE invoking handle_turn / lock / DB
        blocked_retry = await async_client.post("/api/v1/chat/messages", json=payload, headers=headers)
        assert blocked_retry.status_code == 429
        assert mock_turn.call_count == 1

    # Public widget session endpoint still succeeds cleanly using its separate rate_limit:widget_session:* keys
    sess_res = await async_client.post(
        "/api/v1/chat/widget/session",
        json={"public_widget_id": str(biz.public_widget_id)},
        headers={"Origin": "https://client.example.com"},
    )
    assert sess_res.status_code == 200


# =====================================================================
# 2. Preview Token Rate Limiting Tests
# =====================================================================


@pytest.mark.asyncio
async def test_preview_token_user_and_ip_limits_plus_auth_preservation(async_client: AsyncClient):
    """Enforces per-user (10/60s) and per-IP (15/60s) limits while preserving 401/403 authorization."""
    owner_user, owner_cookie = await _register_and_login(async_client, name="Preview Owner 1")
    biz = await _create_owned_business(async_client, owner_cookie, name="Preview Limit Biz")
    biz_id = uuid.UUID(biz["id"])

    # Add an admin and a regular member to the same business
    admin_user, admin_cookie = await _register_and_login(async_client, name="Preview Admin 1")
    member_user, member_cookie = await _register_and_login(async_client, name="Preview Member 1")
    async with async_session_factory() as db:
        db.add(
            BusinessMember(
                business_id=biz_id,
                user_id=uuid.UUID(admin_user["id"]),
                role=MemberRole.ADMIN.value,
            )
        )
        db.add(
            BusinessMember(
                business_id=biz_id,
                user_id=uuid.UUID(member_user["id"]),
                role=MemberRole.MEMBER.value,
            )
        )
        await db.commit()

    # 1. Unauthenticated -> 401; regular member -> 403
    unauth = await async_client.post("/api/v1/chat/preview-token")
    assert unauth.status_code == 401
    member_res = await async_client.post(
        "/api/v1/chat/preview-token",
        headers={"Authorization": f"Bearer {member_cookie}"},
    )
    assert member_res.status_code == 403

    # 2. Owner hits per-user cap (10/60s): 10 x 200, 11th -> 429
    assert settings.CHAT_PREVIEW_RATE_LIMIT_USER == 10
    for _ in range(10):
        res_ok = await async_client.post(
            "/api/v1/chat/preview-token",
            headers={"Authorization": f"Bearer {owner_cookie}"},
        )
        assert res_ok.status_code == 200
    owner_blocked = await async_client.post(
        "/api/v1/chat/preview-token",
        headers={"Authorization": f"Bearer {owner_cookie}"},
    )
    assert owner_blocked.status_code == 429
    assert int(owner_blocked.headers["Retry-After"]) >= 1

    # 3. Admin on same IP (already has 10 IP hits from owner) can still make 5 calls up to IP limit (15/60s)
    assert settings.CHAT_PREVIEW_RATE_LIMIT_IP == 15
    for _ in range(5):
        res_admin_ok = await async_client.post(
            "/api/v1/chat/preview-token",
            headers={"Authorization": f"Bearer {admin_cookie}"},
        )
        assert res_admin_ok.status_code == 200

    # 16th call from same IP -> 429 even though admin_user only used 5/10 user quota
    admin_ip_blocked = await async_client.post(
        "/api/v1/chat/preview-token",
        headers={"Authorization": f"Bearer {admin_cookie}"},
    )
    assert admin_ip_blocked.status_code == 429


@pytest.mark.asyncio
async def test_preview_token_business_limit_across_users_and_expiry():
    """Default 30/60s business cap stops request 31 across multiple users/IPs, and expires cleanly."""
    biz_id = uuid.uuid4()
    assert settings.CHAT_PREVIEW_RATE_LIMIT_BUSINESS == 30

    users = [uuid.uuid4() for _ in range(4)]
    for idx in range(30):
        await enforce_preview_token_rate_limit(
            request=_mock_request(client_ip=f"198.51.100.{(idx % 4) + 1}"),
            user_id=users[idx % 4],
            business_id=biz_id,
        )

    # 31st request from a 5th user & 5th IP on the same business hits business limit -> 429
    with pytest.raises(HTTPException) as exc_biz:
        await enforce_preview_token_rate_limit(
            request=_mock_request(client_ip="198.51.100.99"),
            user_id=uuid.uuid4(),
            business_id=biz_id,
        )
    assert exc_biz.value.status_code == 429

    # Counter expiry check
    redis_client = get_redis_client()
    ttl = await redis_client.ttl(f"rate_limit:chat_preview:biz:{biz_id}")
    assert 1 <= ttl <= settings.CHAT_PREVIEW_RATE_LIMIT_WINDOW_SECONDS


@pytest.mark.asyncio
async def test_preview_token_concurrency_expiry_and_redis_503(
    async_client: AsyncClient,
    monkeypatch,
):
    """Verifies atomic concurrency (16 concurrent -> 10 x 200 + 6 x 429), 1s expiry, and sanitized 503."""
    _, owner_cookie = await _register_and_login(async_client, name="Concurrent Preview Owner")
    await _create_owned_business(async_client, owner_cookie, name="Concurrent Preview Biz")

    responses = await asyncio.gather(
        *[
            async_client.post(
                "/api/v1/chat/preview-token",
                headers={"Authorization": f"Bearer {owner_cookie}"},
            )
            for _ in range(16)
        ]
    )
    statuses = [r.status_code for r in responses]
    assert statuses.count(200) == settings.CHAT_PREVIEW_RATE_LIMIT_USER
    assert statuses.count(429) == 16 - settings.CHAT_PREVIEW_RATE_LIMIT_USER

    # Redis unavailable -> sanitized 503
    broken_redis = MagicMock()

    async def broken_eval(*args, **kwargs):
        raise RedisConnectionError("redis://internal-preview-node:6379 down")

    broken_redis.eval = broken_eval
    with patch("app.core.rate_limit.get_redis_client", return_value=broken_redis):
        res_503 = await async_client.post(
            "/api/v1/chat/preview-token",
            headers={"Authorization": f"Bearer {owner_cookie}"},
        )
    assert res_503.status_code == 503
    assert res_503.headers.get("Retry-After") == "5"
    assert "internal-preview-node" not in res_503.text

    # Expiry reset with 1s window
    monkeypatch.setattr(settings, "CHAT_PREVIEW_RATE_LIMIT_WINDOW_SECONDS", 1)
    req_exp = _mock_request(client_ip="203.0.113.88")
    uid = uuid.uuid4()
    bid = uuid.uuid4()
    monkeypatch.setattr(settings, "CHAT_PREVIEW_RATE_LIMIT_USER", 1)
    await enforce_preview_token_rate_limit(request=req_exp, user_id=uid, business_id=bid)
    with pytest.raises(HTTPException):
        await enforce_preview_token_rate_limit(request=req_exp, user_id=uid, business_id=bid)
    await asyncio.sleep(1.15)
    await enforce_preview_token_rate_limit(request=req_exp, user_id=uid, business_id=bid)
