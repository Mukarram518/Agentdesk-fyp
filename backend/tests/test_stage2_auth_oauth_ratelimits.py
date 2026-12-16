"""Phase 16 Stage 2 tests: auth rate limiting, trusted proxy IP, PKCE & bound OAuth, and endpoint limits."""

import base64
import hashlib
import logging
import os
from typing import List, Tuple
from urllib.parse import parse_qs, urlparse
import uuid

from fastapi import HTTPException
import httpx
from httpx import AsyncClient
from pydantic import SecretStr
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import select

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.core.rate_limit import (
    MAX_IN_MEMORY_RATE_LIMIT_KEYS,
    _IN_MEMORY_RATE_LIMITS,
    _hash_rate_limit_identifier,
    check_rate_limit,
    reset_rate_limits,
)
from app.core.redis import get_redis_client
from app.core.security import hash_session_token
from app.models import Business, User
from app.models.session import UserSession
from app.services.auth_service import auth_service
from app.services.google_calendar_service import (
    GOOGLE_CALENDAR_STATE_PREFIX,
    GOOGLE_OAUTH_REVOKE_URL,
    google_calendar_service,
)
from tests.conftest import verify_test_user_email

settings = get_settings()


def _new_fernet_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")


async def _register_and_login(async_client: AsyncClient) -> Tuple[dict, str]:
    email = f"s2_{uuid.uuid4().hex[:10]}@example.com"
    password = "StrongPassword123!"
    reg = await async_client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "full_name": "Stage2 User"},
    )
    assert reg.status_code == 201, reg.text
    user = reg.json()["user"]
    await verify_test_user_email(email)
    login = await async_client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200, login.text
    token = login.cookies[settings.SESSION_COOKIE_NAME]
    async_client.cookies.clear()
    return user, token


async def _create_owner_business(async_client: AsyncClient) -> Tuple[dict, str, dict]:
    user, token = await _register_and_login(async_client)
    biz_res = await async_client.post(
        "/api/v1/businesses",
        json={"name": f"Stage2 Biz {uuid.uuid4().hex[:6]}"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert biz_res.status_code == 201, biz_res.text
    return user, token, biz_res.json()


async def _cleanup(*, business_ids: List[uuid.UUID], user_ids: List[uuid.UUID]) -> None:
    async with async_session_factory() as db:
        for bid in business_ids:
            biz = await db.get(Business, bid)
            if biz is not None:
                await db.delete(biz)
        for uid in user_ids:
            usr = await db.get(User, uid)
            if usr is not None:
                await db.delete(usr)
        await db.commit()

    try:
        redis_client = get_redis_client()
        keys = await redis_client.keys(f"{GOOGLE_CALENDAR_STATE_PREFIX}:*")
        if keys:
            await redis_client.delete(*keys)
    except Exception:
        pass


# =====================================================================
# 1. Auth Rate Limiting, Trusted Proxy IP & Bounded Fallback
# =====================================================================


@pytest.mark.asyncio
async def test_untrusted_x_forwarded_for_ignored_for_rate_limit_and_session_ip(
    async_client: AsyncClient,
    monkeypatch,
):
    """Spoofed X-Forwarded-For headers must not bypass login limits or spoof session IP."""
    monkeypatch.setattr(settings, "TRUSTED_PROXY_IPS", [])
    monkeypatch.setattr(settings, "AUTH_RATE_LIMIT_LOGIN", 2)
    monkeypatch.setattr(settings, "AUTH_RATE_LIMIT_LOGIN_ACCOUNT", 10)

    email = f"xff_spoof_{uuid.uuid4().hex[:8]}@example.com"
    password = "StrongPassword123!"
    reg = await async_client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "full_name": "XFF Test"},
    )
    assert reg.status_code == 201
    user_id = uuid.UUID(reg.json()["user"]["id"])

    try:
        # Attacker rotates spoofed XFF on every request
        r1 = await async_client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": "WrongPassword123!"},
            headers={"X-Forwarded-For": "198.51.100.1"},
        )
        r2 = await async_client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": "WrongPassword123!"},
            headers={"X-Forwarded-For": "198.51.100.2"},
        )
        r3 = await async_client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": "WrongPassword123!"},
            headers={"X-Forwarded-For": "198.51.100.3"},
        )
        assert r1.status_code == 401
        assert r2.status_code == 401
        assert r3.status_code == 429
        assert "Retry-After" in r3.headers

        # Verify session IP is direct peer, not spoofed XFF
        await reset_rate_limits()
        reg2_email = f"xff_sess_{uuid.uuid4().hex[:8]}@example.com"
        reg2 = await async_client.post(
            "/api/v1/auth/register",
            json={"email": reg2_email, "password": password},
            headers={"X-Forwarded-For": "203.0.113.250"},
        )
        assert reg2.status_code == 201
        user2_id = uuid.UUID(reg2.json()["user"]["id"])
        login2 = await async_client.post(
            "/api/v1/auth/login",
            json={"email": reg2_email, "password": password},
            headers={"X-Forwarded-For": "203.0.113.250"},
        )
        assert login2.status_code == 200
        token = login2.cookies[settings.SESSION_COOKIE_NAME]
        async_client.cookies.clear()
        async with async_session_factory() as db:
            res = await db.execute(
                select(UserSession).where(UserSession.token_hash == hash_session_token(token))
            )
            sess = res.scalar_one()
            assert sess.ip_address != "203.0.113.250"
            await _cleanup(business_ids=[], user_ids=[user2_id])
    finally:
        await _cleanup(business_ids=[], user_ids=[user_id])


@pytest.mark.asyncio
async def test_trusted_proxy_right_to_left_ip_extraction_and_per_account_throttle(
    async_client: AsyncClient,
    monkeypatch,
):
    """Trusted proxy extracts rightmost untrusted client IP and throttles per hashed account safely."""
    monkeypatch.setattr(settings, "TRUSTED_PROXY_IPS", ["127.0.0.1/32"])
    monkeypatch.setattr(settings, "AUTH_RATE_LIMIT_LOGIN", 20)
    monkeypatch.setattr(settings, "AUTH_RATE_LIMIT_LOGIN_ACCOUNT", 3)

    existing_email = f"acct_limit_{uuid.uuid4().hex[:8]}@example.com"
    nonexistent_email = f"missing_limit_{uuid.uuid4().hex[:8]}@example.com"
    reg = await async_client.post(
        "/api/v1/auth/register",
        json={"email": existing_email, "password": "StrongPassword123!"},
        headers={"X-Forwarded-For": "198.51.100.10"},
    )
    assert reg.status_code == 201
    user_id = uuid.UUID(reg.json()["user"]["id"])

    try:
        # Existing account: rotate real client IPs + attacker-injected leftmost spoofs -> hits account limit (3)
        for i in range(3):
            res = await async_client.post(
                "/api/v1/auth/login",
                json={"email": existing_email, "password": "WrongPassword!"},
                headers={"X-Forwarded-For": f"10.99.99.{i + 1}, 203.0.113.{i + 1}"},
            )
            assert res.status_code == 401

        blocked_existing = await async_client.post(
            "/api/v1/auth/login",
            json={"email": existing_email, "password": "StrongPassword123!"},
            headers={"X-Forwarded-For": "203.0.113.200"},
        )
        assert blocked_existing.status_code == 429
        assert "Retry-After" in blocked_existing.headers

        # Nonexistent email behaves uniformly (no account enumeration via throttle bypass/detail diff)
        for i in range(3):
            res = await async_client.post(
                "/api/v1/auth/login",
                json={"email": nonexistent_email, "password": "WrongPassword!"},
                headers={"X-Forwarded-For": f"198.51.100.{i + 50}"},
            )
            assert res.status_code == 401

        blocked_missing = await async_client.post(
            "/api/v1/auth/login",
            json={"email": nonexistent_email, "password": "WrongPassword!"},
            headers={"X-Forwarded-For": "198.51.100.250"},
        )
        assert blocked_missing.status_code == 429
        assert blocked_missing.json()["detail"] == blocked_existing.json()["detail"]

        # Verify plaintext emails are NOT used in Redis keys
        redis_client = get_redis_client()
        keys = [
            k.decode() if isinstance(k, bytes) else k
            for k in await redis_client.keys("rate_limit:auth:login:account:*")
        ]
        expected_hash = _hash_rate_limit_identifier(existing_email)
        assert f"rate_limit:auth:login:account:{expected_hash}" in keys
        for k in keys:
            assert existing_email not in k
            assert nonexistent_email not in k
    finally:
        await _cleanup(business_ids=[], user_ids=[user_id])


@pytest.mark.asyncio
async def test_auth_endpoints_fail_closed_when_redis_unavailable(async_client: AsyncClient, monkeypatch):
    """Critical auth endpoints fail closed with HTTP 503 when Redis fails."""
    class _BrokenRedis:
        async def eval(self, *args, **kwargs):
            raise RedisConnectionError("Redis offline")

    monkeypatch.setattr("app.core.rate_limit.get_redis_client", lambda: _BrokenRedis())

    login_res = await async_client.post(
        "/api/v1/auth/login",
        json={"email": "nobody@example.com", "password": "StrongPassword123!"},
    )
    assert login_res.status_code == 503
    assert login_res.headers.get("Retry-After") == "5"

    reg_res = await async_client.post(
        "/api/v1/auth/register",
        json={"email": f"fail_{uuid.uuid4().hex[:6]}@example.com", "password": "StrongPassword123!"},
    )
    assert reg_res.status_code == 503

    oauth_res = await async_client.get("/api/v1/auth/google?redirect=false")
    assert oauth_res.status_code == 503


@pytest.mark.asyncio
async def test_bounded_in_memory_fallback_evicts_lru_entries(monkeypatch):
    """Opt-in fail_closed=False memory fallback caps cardinality at MAX_IN_MEMORY_RATE_LIMIT_KEYS."""
    class _BrokenRedis:
        async def eval(self, *args, **kwargs):
            raise RedisConnectionError("Redis offline")

    monkeypatch.setattr("app.core.rate_limit.get_redis_client", lambda: _BrokenRedis())

    total_keys = MAX_IN_MEMORY_RATE_LIMIT_KEYS + 25
    for i in range(total_keys):
        await check_rate_limit(f"test:lru:{i}", max_requests=5, window_seconds=60, fail_closed=False)

    assert len(_IN_MEMORY_RATE_LIMITS) == MAX_IN_MEMORY_RATE_LIMIT_KEYS
    assert "test:lru:0" not in _IN_MEMORY_RATE_LIMITS
    assert f"test:lru:{total_keys - 1}" in _IN_MEMORY_RATE_LIMITS


# =====================================================================
# 2. Google Calendar & Google Sign-In OAuth Security
# =====================================================================


def _configure_gcal_settings(monkeypatch) -> str:
    enc_key = _new_fernet_key()
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", SecretStr(enc_key))
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "gcal-s2-client.apps.googleusercontent.com")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "gcal-s2-secret")
    monkeypatch.setattr(
        settings,
        "GOOGLE_CALENDAR_REDIRECT_URI",
        "http://localhost:8000/api/v1/integrations/google-calendar/callback",
    )
    monkeypatch.setattr(settings, "CALENDAR_PROVIDER", "mock")
    return enc_key


@pytest.mark.asyncio
async def test_google_calendar_pkce_and_strict_callback_auth_binding(async_client: AsyncClient, monkeypatch):
    """Google Calendar OAuth emits S256 PKCE, rejects unauthenticated/cross-user callbacks, and consumes state."""
    _configure_gcal_settings(monkeypatch)
    captured_token_posts: List[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith("https://oauth2.googleapis.com/token"):
            body = parse_qs(request.content.decode("utf-8"))
            captured_token_posts.append({k: v[0] for k, v in body.items()})
            return httpx.Response(
                200,
                json={"access_token": "ya29.pkce-access", "refresh_token": "1//pkce-refresh"},
            )
        if url.startswith("https://www.googleapis.com/oauth2/v3/userinfo"):
            return httpx.Response(200, json={"email": "owner@example.com", "email_verified": True})
        return httpx.Response(404)

    monkeypatch.setattr(google_calendar_service, "_oauth_transport", httpx.MockTransport(handler))

    user_a, token_a, biz_a = await _create_owner_business(async_client)
    user_b, token_b = await _register_and_login(async_client)
    try:
        # 1. PKCE S256 emitted on connect
        c1 = await async_client.get(
            "/api/v1/integrations/google-calendar/connect",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert c1.status_code == 200
        q1 = parse_qs(urlparse(c1.json()["authorization_url"]).query)
        assert q1["code_challenge_method"] == ["S256"]
        challenge1 = q1["code_challenge"][0]
        state1 = q1["state"][0]

        # 2. Unauthenticated callback rejected with 401 AND state burned
        unauth = await async_client.get(
            f"/api/v1/integrations/google-calendar/callback?code=code1&state={state1}"
        )
        assert unauth.status_code == 401
        replay1 = await async_client.get(
            f"/api/v1/integrations/google-calendar/callback?code=code1&state={state1}",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert replay1.status_code == 400
        assert len(captured_token_posts) == 0

        # 3. Cross-user callback rejected with 403 AND state burned
        c2 = await async_client.get(
            "/api/v1/integrations/google-calendar/connect",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        state2 = parse_qs(urlparse(c2.json()["authorization_url"]).query)["state"][0]
        cross_user = await async_client.get(
            f"/api/v1/integrations/google-calendar/callback?code=code2&state={state2}",
            headers={"Authorization": f"Bearer {token_b}"},
        )
        assert cross_user.status_code == 403
        replay2 = await async_client.get(
            f"/api/v1/integrations/google-calendar/callback?code=code2&state={state2}",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert replay2.status_code == 400

        # 4. Authenticated owner succeeds and sends matching PKCE code_verifier
        cb_ok = await async_client.get(
            f"/api/v1/integrations/google-calendar/callback?code=code_ok&state={state1 if False else parse_qs(urlparse((await async_client.get('/api/v1/integrations/google-calendar/connect', headers={'Authorization': f'Bearer {token_a}'})).json()['authorization_url']).query)['state'][0]}",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert cb_ok.status_code == 200
        assert len(captured_token_posts) == 1
        sent_verifier = captured_token_posts[0]["code_verifier"]
        assert len(sent_verifier) >= 43

        # Confirm fresh connect challenge matches its own verifier formula
        c_check = await async_client.get(
            "/api/v1/integrations/google-calendar/connect",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        q_check = parse_qs(urlparse(c_check.json()["authorization_url"]).query)
        await async_client.get(
            f"/api/v1/integrations/google-calendar/callback?code=code_v&state={q_check['state'][0]}",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        sent_verifier_2 = captured_token_posts[1]["code_verifier"]
        expected_challenge_2 = (
            base64.urlsafe_b64encode(hashlib.sha256(sent_verifier_2.encode("ascii")).digest())
            .rstrip(b"=")
            .decode("ascii")
        )
        assert q_check["code_challenge"][0] == expected_challenge_2
        assert challenge1 != q_check["code_challenge"][0]
    finally:
        monkeypatch.setattr(google_calendar_service, "_oauth_transport", None)
        await _cleanup(
            business_ids=[uuid.UUID(biz_a["id"])],
            user_ids=[uuid.UUID(user_a["id"]), uuid.UUID(user_b["id"])],
        )


@pytest.mark.asyncio
async def test_google_calendar_disconnect_revokes_upstream_and_handles_failure_safely(
    async_client: AsyncClient,
    monkeypatch,
    caplog,
):
    """Disconnect calls upstream Google revoke endpoint with decrypted token without blocking or logging secret."""
    _configure_gcal_settings(monkeypatch)
    secret_refresh = "1//super-secret-revoke-refresh-token"
    revoke_calls: List[str] = []
    revoke_mode = {"mode": "ok"}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith("https://oauth2.googleapis.com/token"):
            return httpx.Response(
                200,
                json={"access_token": "ya29.rev", "refresh_token": secret_refresh},
            )
        if url.startswith("https://www.googleapis.com/oauth2/v3/userinfo"):
            return httpx.Response(200, json={"email": "owner@example.com", "email_verified": True})
        if url.startswith(GOOGLE_OAUTH_REVOKE_URL):
            revoke_calls.append(request.content.decode("utf-8"))
            if revoke_mode["mode"] == "error":
                return httpx.Response(400, json={"error": "invalid_token"})
            if revoke_mode["mode"] == "timeout":
                raise httpx.ReadTimeout("timeout", request=request)
            return httpx.Response(200, json={})
        return httpx.Response(404)

    monkeypatch.setattr(google_calendar_service, "_oauth_transport", httpx.MockTransport(handler))
    user_a, token_a, biz_a = await _create_owner_business(async_client)
    caplog.set_level(logging.INFO)
    try:
        # Connect -> Disconnect (upstream 200 OK)
        c1 = await async_client.get(
            "/api/v1/integrations/google-calendar/connect",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        s1 = parse_qs(urlparse(c1.json()["authorization_url"]).query)["state"][0]
        await async_client.get(
            f"/api/v1/integrations/google-calendar/callback?code=c1&state={s1}",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        d1 = await async_client.post(
            "/api/v1/integrations/google-calendar/disconnect",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert d1.status_code == 200
        assert d1.json()["disconnected"] is True
        assert len(revoke_calls) == 1
        assert parse_qs(revoke_calls[0])["token"] == [secret_refresh]

        # Reconnect -> Disconnect with upstream timeout: still clears DB & succeeds
        revoke_mode["mode"] = "timeout"
        c2 = await async_client.get(
            "/api/v1/integrations/google-calendar/connect",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        s2 = parse_qs(urlparse(c2.json()["authorization_url"]).query)["state"][0]
        await async_client.get(
            f"/api/v1/integrations/google-calendar/callback?code=c2&state={s2}",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        d2 = await async_client.post(
            "/api/v1/integrations/google-calendar/disconnect",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert d2.status_code == 200
        assert len(revoke_calls) == 2

        status_res = await async_client.get(
            "/api/v1/integrations/google-calendar/status",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert status_res.status_code == 200
        assert status_res.json()["connected"] is False
        assert secret_refresh not in caplog.text
    finally:
        monkeypatch.setattr(google_calendar_service, "_oauth_transport", None)
        await _cleanup(
            business_ids=[uuid.UUID(biz_a["id"])],
            user_ids=[uuid.UUID(user_a["id"])],
        )


@pytest.mark.asyncio
async def test_google_calendar_rejects_missing_email_verified_claim(async_client: AsyncClient, monkeypatch):
    """Google Calendar OAuth rejects responses without email_verified=True."""
    _configure_gcal_settings(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith("https://oauth2.googleapis.com/token"):
            return httpx.Response(200, json={"access_token": "ya29.u", "refresh_token": "1//u"})
        if url.startswith("https://www.googleapis.com/oauth2/v3/userinfo"):
            return httpx.Response(200, json={"email": "owner@example.com"})
        return httpx.Response(404)

    monkeypatch.setattr(google_calendar_service, "_oauth_transport", httpx.MockTransport(handler))
    user_a, token_a, biz_a = await _create_owner_business(async_client)
    try:
        conn = await async_client.get(
            "/api/v1/integrations/google-calendar/connect",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        state = parse_qs(urlparse(conn.json()["authorization_url"]).query)["state"][0]
        cb = await async_client.get(
            f"/api/v1/integrations/google-calendar/callback?code=c1&state={state}",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert cb.status_code == 400
    finally:
        monkeypatch.setattr(google_calendar_service, "_oauth_transport", None)
        await _cleanup(
            business_ids=[uuid.UUID(biz_a["id"])],
            user_ids=[uuid.UUID(user_a["id"])],
        )


@pytest.mark.asyncio
async def test_google_signin_oauth_pkce_cookies_cleanup_and_rate_limit(
    async_client: AsyncClient,
    monkeypatch,
):
    """Google Sign-In OAuth sets PKCE verifier cookie, clears cookies on error, and rate-limits OAuth IP."""
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "test-signin.apps.googleusercontent.com")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "test-signin-secret")
    monkeypatch.setattr(settings, "AUTH_RATE_LIMIT_OAUTH_IP", 2)

    init_res = await async_client.get("/api/v1/auth/google?redirect=false")
    assert init_res.status_code == 200
    query = parse_qs(urlparse(init_res.json()["authorization_url"]).query)
    assert query["code_challenge_method"] == ["S256"]
    verifier = init_res.cookies.get("oauth_code_verifier")
    assert verifier and len(verifier) >= 43

    # Callback invalid state should clear oauth cookies
    async_client.cookies.set("oauth_state", "good-state")
    async_client.cookies.set("oauth_code_verifier", verifier)
    bad_cb = await async_client.get("/api/v1/auth/google/callback?code=x&state=wrong-state")
    assert bad_cb.status_code == 400
    set_cookie_headers = bad_cb.headers.get_list("set-cookie")
    assert any("oauth_state=\"\"" in h or "Max-Age=0" in h for h in set_cookie_headers)
    assert any("oauth_code_verifier=" in h and "Max-Age=0" in h for h in set_cookie_headers)

    # Initiate endpoint rate limit (limit=2: init_res=1, second=2, third=429)
    init_res_2 = await async_client.get("/api/v1/auth/google?redirect=false")
    assert init_res_2.status_code == 200
    limited = await async_client.get("/api/v1/auth/google?redirect=false")
    assert limited.status_code == 429
    assert "Retry-After" in limited.headers

    # Callback endpoint rate limit (limit=2: bad_cb=1, cb_2=2, cb_limited=429)
    cb_2 = await async_client.get("/api/v1/auth/google/callback?code=x&state=wrong-state")
    assert cb_2.status_code == 400
    cb_limited = await async_client.get("/api/v1/auth/google/callback?code=x&state=wrong-state")
    assert cb_limited.status_code == 429
    assert "Retry-After" in cb_limited.headers

    # Missing email_verified rejected cleanly in AuthService
    async with async_session_factory() as db:
        with pytest.raises(HTTPException) as exc_info:
            await auth_service.handle_google_callback(
                db=db,
                code="c",
                state="s",
                expected_state="s",
                mock_userinfo={"sub": "sub1", "email": "unv@example.com"},
            )
        assert exc_info.value.status_code == 400
        assert "not verified" in str(exc_info.value.detail).lower()


# =====================================================================
# 3. Missing Endpoint Rate Limits Coverage
# =====================================================================


@pytest.mark.asyncio
async def test_whatsapp_verify_webhook_rate_limited(async_client: AsyncClient, monkeypatch):
    """GET /api/v1/webhooks/whatsapp enforces IP rate limit."""
    monkeypatch.setattr(settings, "WHATSAPP_VERIFY_TOKEN", "stage2-verify-token")
    monkeypatch.setattr(settings, "WHATSAPP_WEBHOOK_VERIFY_RATE_LIMIT_IP", 2)

    url = (
        "/api/v1/webhooks/whatsapp"
        "?hub.mode=subscribe&hub.verify_token=stage2-verify-token&hub.challenge=98765"
    )
    r1 = await async_client.get(url)
    r2 = await async_client.get(url)
    r3 = await async_client.get(url)
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r3.status_code == 429
    assert "Retry-After" in r3.headers


@pytest.mark.asyncio
async def test_tenant_endpoint_rate_limits_enforced_and_isolated(async_client: AsyncClient, monkeypatch):
    """Knowledge, analytics, appointments, Google Calendar, and business routes enforce limits cleanly."""
    monkeypatch.setattr(settings, "GENERAL_RATE_LIMIT_WINDOW_SECONDS", 60)
    monkeypatch.setattr(settings, "KNOWLEDGE_SEARCH_RATE_LIMIT_USER", 2)
    monkeypatch.setattr(settings, "KNOWLEDGE_SEARCH_RATE_LIMIT_BUSINESS", 10)
    monkeypatch.setattr(settings, "KNOWLEDGE_MUTATION_RATE_LIMIT_USER", 2)
    monkeypatch.setattr(settings, "KNOWLEDGE_MUTATION_RATE_LIMIT_BUSINESS", 10)
    monkeypatch.setattr(settings, "ANALYTICS_RATE_LIMIT_USER", 2)
    monkeypatch.setattr(settings, "ANALYTICS_RATE_LIMIT_BUSINESS", 10)
    monkeypatch.setattr(settings, "APPOINTMENT_READ_RATE_LIMIT_USER", 2)
    monkeypatch.setattr(settings, "APPOINTMENT_READ_RATE_LIMIT_BUSINESS", 10)
    monkeypatch.setattr(settings, "APPOINTMENT_MUTATION_RATE_LIMIT_USER", 2)
    monkeypatch.setattr(settings, "APPOINTMENT_MUTATION_RATE_LIMIT_BUSINESS", 10)
    monkeypatch.setattr(settings, "GOOGLE_CALENDAR_STATUS_RATE_LIMIT_USER", 2)
    monkeypatch.setattr(settings, "GOOGLE_CALENDAR_STATUS_RATE_LIMIT_BUSINESS", 10)
    monkeypatch.setattr(settings, "GOOGLE_CALENDAR_CALLBACK_RATE_LIMIT_IP", 2)
    monkeypatch.setattr(settings, "BUSINESS_MUTATION_RATE_LIMIT_USER", 2)
    monkeypatch.setattr(settings, "BUSINESS_MUTATION_RATE_LIMIT_BUSINESS", 10)
    monkeypatch.setattr(settings, "BUSINESS_CREATE_RATE_LIMIT_USER", 1)

    user_a, token_a, biz_a = await _create_owner_business(async_client)
    user_b, token_b, biz_b = await _create_owner_business(async_client)
    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}

    try:
        # Business creation limit (already created 1 for user_a)
        biz_limit = await async_client.post(
            "/api/v1/businesses",
            json={"name": f"Extra Biz {uuid.uuid4().hex[:6]}"},
            headers=headers_a,
        )
        assert biz_limit.status_code == 429

        # Business mutation limit
        assert (await async_client.post("/api/v1/businesses/current/widget/rotate", headers=headers_a)).status_code == 200
        assert (await async_client.post("/api/v1/businesses/current/widget/rotate", headers=headers_a)).status_code == 200
        assert (await async_client.post("/api/v1/businesses/current/widget/rotate", headers=headers_a)).status_code == 429
        # User B is isolated and still succeeds
        assert (await async_client.post("/api/v1/businesses/current/widget/rotate", headers=headers_b)).status_code == 200

        # Analytics summary limit
        assert (await async_client.get("/api/v1/analytics/summary", headers=headers_a)).status_code == 200
        assert (await async_client.get("/api/v1/analytics/summary", headers=headers_a)).status_code == 200
        assert (await async_client.get("/api/v1/analytics/summary", headers=headers_a)).status_code == 429
        assert (await async_client.get("/api/v1/analytics/summary", headers=headers_b)).status_code == 200

        # Google Calendar status limit
        assert (await async_client.get("/api/v1/integrations/google-calendar/status", headers=headers_a)).status_code == 200
        assert (await async_client.get("/api/v1/integrations/google-calendar/status", headers=headers_a)).status_code == 200
        assert (await async_client.get("/api/v1/integrations/google-calendar/status", headers=headers_a)).status_code == 429

        # Google Calendar callback IP rate limit
        assert (await async_client.get("/api/v1/integrations/google-calendar/callback?code=x&state=bad1")).status_code == 400
        assert (await async_client.get("/api/v1/integrations/google-calendar/callback?code=x&state=bad2")).status_code == 400
        gcal_cb_limited = await async_client.get("/api/v1/integrations/google-calendar/callback?code=x&state=bad3")
        assert gcal_cb_limited.status_code == 429
        assert "Retry-After" in gcal_cb_limited.headers

        # Knowledge FAQ mutation limit
        for i in range(2):
            res = await async_client.post(
                "/api/v1/knowledge",
                json={"question": f"Q{i}", "answer": f"A{i}", "language": "en"},
                headers=headers_a,
            )
            assert res.status_code == 201
        res_k_lim = await async_client.post(
            "/api/v1/knowledge",
            json={"question": "Q3", "answer": "A3", "language": "en"},
            headers=headers_a,
        )
        assert res_k_lim.status_code == 429

        # Knowledge search limit
        assert (await async_client.post("/api/v1/knowledge/search", json={"query": "Q1"}, headers=headers_a)).status_code == 200
        assert (await async_client.post("/api/v1/knowledge/search", json={"query": "Q1"}, headers=headers_a)).status_code == 200
        assert (await async_client.post("/api/v1/knowledge/search", json={"query": "Q1"}, headers=headers_a)).status_code == 429

        # Appointment availability limit
        assert (await async_client.get("/api/v1/appointments/availability?date=2099-01-15", headers=headers_a)).status_code == 200
        assert (await async_client.get("/api/v1/appointments/availability?date=2099-01-15", headers=headers_a)).status_code == 200
        assert (await async_client.get("/api/v1/appointments/availability?date=2099-01-15", headers=headers_a)).status_code == 429
    finally:
        await _cleanup(
            business_ids=[uuid.UUID(biz_a["id"]), uuid.UUID(biz_b["id"])],
            user_ids=[uuid.UUID(user_a["id"]), uuid.UUID(user_b["id"])],
        )
