"""Tests for Route-Scoped CORS & Transport Security (Phase 7A.3.2).

Verifies:
1. Dashboard and management routes allow ONLY configured settings.CORS_ORIGINS with credentials.
2. Public widget transport routes (/api/v1/chat/widget/session, /api/v1/chat/messages) allow
   valid normalized customer origins WITHOUT Access-Control-Allow-Credentials, restrict methods to
   POST/OPTIONS and headers to Content-Type/X-Widget-Token/Authorization, and preserve credentialed
   dashboard preview access for CORS_ORIGINS.
3. Environment origin policy (HTTPS-only public origins in production; localhost HTTP allowed in
   non-production development/testing; malformed/null/wildcard/Referer-only rejected).
4. Controlled error responses (403, 404, 429, 503) carry transport CORS headers when origin is
   transport-permitted, while business authorization (allowed_origins, JWT origin, token_version,
   chat_enabled, rate limits, tenant isolation, user_id=None) remains strictly enforced on POST.
"""

from typing import List, Optional, Tuple
from unittest.mock import MagicMock, patch
import uuid

from fastapi.testclient import TestClient
from httpx import AsyncClient
import pytest
import pytest_asyncio
from redis.exceptions import ConnectionError as RedisConnectionError
from tests.conftest import verify_test_user_email

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.core.widget_auth import generate_widget_token
from app.main import app
from app.models.agent_config import AgentConfig
from app.models.business import Business
from app.orchestrator.schemas import AgentTurnOutput, AgentType, IntentType, LanguageCode
from app.repositories.business_repository import business_repository
from app.services.chat_service import chat_service

settings = get_settings()
TEST_WIDGET_SECRET = "super-secret-widget-signing-key-for-tests-32b!"
DASHBOARD_ORIGIN = "http://localhost:3000"
PUBLIC_ORIGIN = "https://merchant.example"


@pytest_asyncio.fixture(autouse=True)
async def setup_cors_test_env(monkeypatch):
    """Restores deterministic test settings for widget secret, CORS_ORIGINS, and ENVIRONMENT."""
    monkeypatch.setattr(settings, "WIDGET_TOKEN_SECRET", TEST_WIDGET_SECRET)
    monkeypatch.setattr(settings, "FRONTEND_URL", DASHBOARD_ORIGIN)
    monkeypatch.setattr(settings, "CORS_ORIGINS", [DASHBOARD_ORIGIN, "http://127.0.0.1:3000"])
    monkeypatch.setattr(settings, "ENVIRONMENT", "testing")
    yield


async def _create_business(
    allowed_origins: Optional[List[str]] = None,
    chat_enabled: bool = True,
) -> Business:
    origins = [PUBLIC_ORIGIN] if allowed_origins is None else allowed_origins
    async with async_session_factory() as db:
        biz = Business(
            name="CORS Test Biz",
            slug=f"cors-biz-{uuid.uuid4().hex[:8]}",
            allowed_origins=origins,
            is_active=True,
        )
        db.add(biz)
        await db.flush()
        db.add(AgentConfig(business_id=biz.id, chat_enabled=chat_enabled))
        await db.commit()
        await db.refresh(biz)
        return biz


async def _register_and_login(async_client: AsyncClient) -> Tuple[dict, str]:
    email = f"cors_owner_{uuid.uuid4().hex[:8]}@example.com"
    password = "StrongPassword123!"
    reg_res = await async_client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "full_name": "CORS Owner"},
    )
    assert reg_res.status_code == 201
    user_data = reg_res.json()["user"]
    await verify_test_user_email(email)

    login_res = await async_client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login_res.status_code == 200
    cookie_val = login_res.cookies[settings.SESSION_COOKIE_NAME]
    async_client.cookies.clear()
    return user_data, cookie_val


# =====================================================================
# 1. Dashboard & Management Routes CORS Tests
# =====================================================================


def test_dashboard_routes_allow_configured_origin_with_credentials():
    """Configured CORS_ORIGINS receive ACAO + ACAC=true on dashboard preflight and requests."""
    client = TestClient(app)

    for path in (
        "/api/v1/auth/me",
        "/api/v1/businesses/current",
        "/api/v1/knowledge/faqs",
        "/api/v1/agents/config",
        "/api/v1/chat/preview-token",
    ):
        opt_res = client.options(
            path,
            headers={
                "Origin": DASHBOARD_ORIGIN,
                "Access-Control-Request-Method": "GET" if "preview-token" not in path else "POST",
                "Access-Control-Request-Headers": "Authorization, Content-Type",
            },
        )
        assert opt_res.status_code == 200, f"Preflight failed for {path}: {opt_res.text}"
        assert opt_res.headers.get("access-control-allow-origin") == DASHBOARD_ORIGIN
        assert opt_res.headers.get("access-control-allow-credentials") == "true"
        assert "Origin" in opt_res.headers.get("vary", "")

    get_res = client.get("/api/v1/auth/me", headers={"Origin": DASHBOARD_ORIGIN})
    assert get_res.status_code == 401
    assert get_res.headers.get("access-control-allow-origin") == DASHBOARD_ORIGIN
    assert get_res.headers.get("access-control-allow-credentials") == "true"
    assert get_res.headers.get("access-control-allow-origin") != "*"


def test_customer_origins_denied_cors_on_dashboard_and_management_routes():
    """Third-party customer origins receive NO ACAO/ACAC on dashboard or management routes."""
    client = TestClient(app)

    for path, method in (
        ("/api/v1/auth/me", "GET"),
        ("/api/v1/businesses/current", "GET"),
        ("/api/v1/knowledge/faqs", "GET"),
        ("/api/v1/agents/config", "GET"),
        ("/api/v1/chat/preview-token", "POST"),
    ):
        opt_res = client.options(
            path,
            headers={
                "Origin": PUBLIC_ORIGIN,
                "Access-Control-Request-Method": method,
                "Access-Control-Request-Headers": "Content-Type",
            },
        )
        assert opt_res.status_code == 400
        assert "access-control-allow-origin" not in opt_res.headers
        assert "access-control-allow-credentials" not in opt_res.headers

        req_res = client.request(method, path, headers={"Origin": PUBLIC_ORIGIN})
        assert "access-control-allow-origin" not in req_res.headers
        assert "access-control-allow-credentials" not in req_res.headers


@pytest.mark.asyncio
async def test_dashboard_preview_chat_preserves_credentialed_cors(async_client: AsyncClient):
    """Dashboard chat preview continues receiving ACAO + ACAC=true on /preview-token and /chat/messages."""
    _, cookie_val = await _register_and_login(async_client)

    biz_res = await async_client.post(
        "/api/v1/businesses",
        json={"name": f"Dash Preview CORS {uuid.uuid4().hex[:6]}"},
        headers={
            "Authorization": f"Bearer {cookie_val}",
            "Origin": DASHBOARD_ORIGIN,
        },
    )
    assert biz_res.status_code == 201
    assert biz_res.headers.get("access-control-allow-origin") == DASHBOARD_ORIGIN
    assert biz_res.headers.get("access-control-allow-credentials") == "true"

    prev_res = await async_client.post(
        "/api/v1/chat/preview-token",
        headers={
            "Authorization": f"Bearer {cookie_val}",
            "Origin": DASHBOARD_ORIGIN,
        },
    )
    assert prev_res.status_code == 200
    assert prev_res.headers.get("access-control-allow-origin") == DASHBOARD_ORIGIN
    assert prev_res.headers.get("access-control-allow-credentials") == "true"
    preview_token = prev_res.json()["token"]

    with patch.object(
        chat_service.orchestrator,
        "handle_turn",
        return_value=AgentTurnOutput(
            response="Preview reply.",
            language=LanguageCode.EN,
            intent=IntentType.FAQ,
            agent=AgentType.CHAT,
            confidence=0.9,
        ),
    ):
        chat_res = await async_client.post(
            "/api/v1/chat/messages",
            json={"message": "Hello preview", "request_id": str(uuid.uuid4())},
            headers={
                "X-Widget-Token": preview_token,
                "Origin": DASHBOARD_ORIGIN,
            },
        )
    assert chat_res.status_code == 200
    assert chat_res.headers.get("access-control-allow-origin") == DASHBOARD_ORIGIN
    assert chat_res.headers.get("access-control-allow-credentials") == "true"


# =====================================================================
# 2. Public Widget Transport Routes CORS Tests
# =====================================================================


@pytest.mark.parametrize("widget_path", ["/api/v1/chat/widget/session", "/api/v1/chat/messages"])
@pytest.mark.parametrize(
    "origin,expected_acao",
    [
        ("https://merchant.example", "https://merchant.example"),
        ("HTTPS://Shop.Example.PK:8443/", "https://shop.example.pk:8443"),
        ("https://[2001:db8::1]", "https://[2001:db8::1]"),
        ("http://localhost:8080", "http://localhost:8080"),
        ("http://127.0.0.1:5173", "http://127.0.0.1:5173"),
        ("http://[::1]:3000", "http://[::1]:3000"),
    ],
)
def test_public_widget_preflight_allows_valid_origins_without_credentials(
    widget_path: str,
    origin: str,
    expected_acao: str,
):
    """Valid public origins pass OPTIONS preflight on widget routes with Vary: Origin and no credentials."""
    client = TestClient(app)
    res = client.options(
        widget_path,
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type, X-Widget-Token",
        },
    )
    assert res.status_code == 200
    assert res.headers.get("access-control-allow-origin") == expected_acao
    assert res.headers.get("access-control-allow-origin") != "*"
    assert "access-control-allow-credentials" not in res.headers
    assert "Origin" in res.headers.get("vary", "")
    assert res.headers.get("access-control-allow-methods") == "POST, OPTIONS"
    assert res.headers.get("access-control-allow-headers") == "Authorization, Content-Type, X-Widget-Token"
    assert int(res.headers.get("access-control-max-age", "0")) == settings.WIDGET_CORS_MAX_AGE_SECONDS


def test_public_widget_preflight_rejects_unsupported_methods_and_headers():
    """Unsupported methods (GET, DELETE, PATCH) and non-widget headers fail preflight with 400 and no ACAO."""
    client = TestClient(app)

    for bad_method in ("GET", "DELETE", "PUT", "PATCH"):
        res = client.options(
            "/api/v1/chat/messages",
            headers={
                "Origin": PUBLIC_ORIGIN,
                "Access-Control-Request-Method": bad_method,
                "Access-Control-Request-Headers": "Content-Type",
            },
        )
        assert res.status_code == 400
        assert "access-control-allow-origin" not in res.headers
        assert "access-control-allow-credentials" not in res.headers

    for bad_header in ("X-Custom-Header", "X-Forwarded-For", "Cookie", "Content-Type, X-Evil-Header"):
        res = client.options(
            "/api/v1/chat/widget/session",
            headers={
                "Origin": PUBLIC_ORIGIN,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": bad_header,
            },
        )
        assert res.status_code == 400
        assert "access-control-allow-origin" not in res.headers
        assert "access-control-allow-credentials" not in res.headers


@pytest.mark.parametrize(
    "bad_origin",
    [
        "null",
        "*",
        "not-a-url",
        "https://merchant.example/path",
        "https://merchant.example?foo=1",
        "https://user:pass@merchant.example",
        "ftp://merchant.example",
        "javascript:alert(1)",
        "http://insecure-merchant.example",
    ],
)
def test_public_widget_cors_rejects_invalid_and_insecure_origins(bad_origin: str):
    """Malformed, null, wildcard, credentialed, non-HTTPS public, and unsupported scheme origins get no ACAO."""
    client = TestClient(app)

    opt_res = client.options(
        "/api/v1/chat/widget/session",
        headers={
            "Origin": bad_origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type",
        },
    )
    assert opt_res.status_code == 400
    assert "access-control-allow-origin" not in opt_res.headers
    assert "access-control-allow-credentials" not in opt_res.headers

    post_res = client.post(
        "/api/v1/chat/widget/session",
        json={"public_widget_id": str(uuid.uuid4())},
        headers={"Origin": bad_origin},
    )
    assert post_res.status_code == 403
    assert "access-control-allow-origin" not in post_res.headers
    assert "access-control-allow-credentials" not in post_res.headers


def test_public_widget_cors_production_rejects_all_http_origins(monkeypatch):
    """In production, HTTP customer and unconfigured localhost origins are rejected by public CORS policy."""
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "CORS_ORIGINS", ["https://dashboard.agentdesk.example"])
    client = TestClient(app)

    for http_origin in ("http://merchant.example", "http://localhost:3000", "http://127.0.0.1:5173"):
        opt_res = client.options(
            "/api/v1/chat/messages",
            headers={
                "Origin": http_origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Content-Type, X-Widget-Token",
            },
        )
        assert opt_res.status_code == 400
        assert "access-control-allow-origin" not in opt_res.headers

    https_res = client.options(
        "/api/v1/chat/messages",
        headers={
            "Origin": PUBLIC_ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type, X-Widget-Token",
        },
    )
    assert https_res.status_code == 200
    assert https_res.headers.get("access-control-allow-origin") == PUBLIC_ORIGIN
    assert "access-control-allow-credentials" not in https_res.headers


def test_referer_cannot_substitute_missing_origin_in_cors():
    """Missing Origin with Referer present never grants ACAO."""
    client = TestClient(app)
    res = client.options(
        "/api/v1/chat/widget/session",
        headers={
            "Referer": "https://merchant.example/page",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert "access-control-allow-origin" not in res.headers
    assert "access-control-allow-credentials" not in res.headers


@pytest.mark.asyncio
async def test_public_widget_error_responses_preserve_cors_headers_when_transport_permitted(
    async_client: AsyncClient,
    monkeypatch,
):
    """Controlled 403, 404, 429, and 503 responses carry ACAO + Vary: Origin (without ACAC) for permitted origins."""
    biz = await _create_business(allowed_origins=[PUBLIC_ORIGIN])

    # 404 Unknown widget -> carries ACAO + Vary, no ACAC
    res_404 = await async_client.post(
        "/api/v1/chat/widget/session",
        json={"public_widget_id": str(uuid.uuid4())},
        headers={"Origin": PUBLIC_ORIGIN},
    )
    assert res_404.status_code == 404
    assert res_404.headers.get("access-control-allow-origin") == PUBLIC_ORIGIN
    assert "Origin" in res_404.headers.get("vary", "")
    assert "access-control-allow-credentials" not in res_404.headers

    # 403 Disallowed business origin (valid HTTPS origin for transport, denied by business allowed_origins)
    res_403 = await async_client.post(
        "/api/v1/chat/widget/session",
        json={"public_widget_id": str(biz.public_widget_id)},
        headers={"Origin": "https://unapproved-site.example"},
    )
    assert res_403.status_code == 403
    assert res_403.headers.get("access-control-allow-origin") == "https://unapproved-site.example"
    assert "Origin" in res_403.headers.get("vary", "")
    assert "access-control-allow-credentials" not in res_403.headers

    # 429 Rate limit exceeded (res_404 and res_403 above already consumed 2 IP hits)
    monkeypatch.setattr(settings, "WIDGET_SESSION_RATE_LIMIT_IP", 3)
    ok_res = await async_client.post(
        "/api/v1/chat/widget/session",
        json={"public_widget_id": str(biz.public_widget_id)},
        headers={"Origin": PUBLIC_ORIGIN},
    )
    assert ok_res.status_code == 200
    res_429 = await async_client.post(
        "/api/v1/chat/widget/session",
        json={"public_widget_id": str(biz.public_widget_id)},
        headers={"Origin": PUBLIC_ORIGIN},
    )
    assert res_429.status_code == 429
    assert res_429.headers.get("access-control-allow-origin") == PUBLIC_ORIGIN
    assert "access-control-allow-credentials" not in res_429.headers

    # 503 Redis unavailable
    broken_redis = MagicMock()

    async def broken_eval(*args, **kwargs):
        raise RedisConnectionError("redis://internal-host:6379 refused")

    broken_redis.eval = broken_eval
    with patch("app.core.rate_limit.get_redis_client", return_value=broken_redis):
        res_503 = await async_client.post(
            "/api/v1/chat/widget/session",
            json={"public_widget_id": str(biz.public_widget_id)},
            headers={"Origin": PUBLIC_ORIGIN},
        )
    assert res_503.status_code == 503
    assert res_503.headers.get("access-control-allow-origin") == PUBLIC_ORIGIN
    assert "access-control-allow-credentials" not in res_503.headers


# =====================================================================
# 3. Authorization Remains Independent of CORS Tests
# =====================================================================


@pytest.mark.asyncio
async def test_cors_preflight_never_bypasses_business_origin_jwt_or_revocation(
    async_client: AsyncClient,
):
    """Preflight allowance does not permit disallowed origins, forged JWT origins, or revoked versions."""
    biz = await _create_business(allowed_origins=[PUBLIC_ORIGIN])
    attacker_origin = "https://other-valid-https-site.example"

    # 1. Attacker passes preflight OPTIONS on /widget/session, but POST still fails 403
    opt_res = await async_client.options(
        "/api/v1/chat/widget/session",
        headers={
            "Origin": attacker_origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type",
        },
    )
    assert opt_res.status_code == 200

    sess_denied = await async_client.post(
        "/api/v1/chat/widget/session",
        json={"public_widget_id": str(biz.public_widget_id)},
        headers={"Origin": attacker_origin},
    )
    assert sess_denied.status_code == 403

    # 2. Valid session exchange + chat works from approved PUBLIC_ORIGIN without credentials
    sess_ok = await async_client.post(
        "/api/v1/chat/widget/session",
        json={"public_widget_id": str(biz.public_widget_id)},
        headers={"Origin": PUBLIC_ORIGIN},
    )
    assert sess_ok.status_code == 200
    assert sess_ok.headers.get("access-control-allow-origin") == PUBLIC_ORIGIN
    assert "access-control-allow-credentials" not in sess_ok.headers
    token = sess_ok.json()["token"]

    # 3. Stolen token replayed from attacker_origin fails 403 even if attacker_origin passes CORS
    replay_denied = await async_client.post(
        "/api/v1/chat/messages",
        json={"message": "Replay", "request_id": str(uuid.uuid4())},
        headers={"X-Widget-Token": token, "Origin": attacker_origin},
    )
    assert replay_denied.status_code == 403

    # 4. Rotating public_widget_id revokes token (401)
    async with async_session_factory() as db:
        await business_repository.rotate_public_widget_id(db, business_id=biz.id)
        await db.commit()

    revoked_res = await async_client.post(
        "/api/v1/chat/messages",
        json={"message": "After rotation", "request_id": str(uuid.uuid4())},
        headers={"X-Widget-Token": token, "Origin": PUBLIC_ORIGIN},
    )
    assert revoked_res.status_code == 401
    assert revoked_res.headers.get("access-control-allow-origin") == PUBLIC_ORIGIN
    assert "access-control-allow-credentials" not in revoked_res.headers

    # 5. Removing PUBLIC_ORIGIN from allowed_origins blocks newly generated matching-version tokens (403)
    token_v2 = generate_widget_token(
        business_id=biz.id,
        secret=TEST_WIDGET_SECRET,
        origin=PUBLIC_ORIGIN,
        token_version=2,
    )
    async with async_session_factory() as db:
        await business_repository.update_allowed_origins(db, business_id=biz.id, allowed_origins=[])
        await db.commit()

    removed_res = await async_client.post(
        "/api/v1/chat/messages",
        json={"message": "Origin removed", "request_id": str(uuid.uuid4())},
        headers={"X-Widget-Token": token_v2, "Origin": PUBLIC_ORIGIN},
    )
    assert removed_res.status_code == 403


@pytest.mark.asyncio
async def test_dashboard_preview_preflight_with_x_requested_with_and_post_flow(
    async_client: AsyncClient,
):
    """Dashboard preview preflight allows X-Requested-With only for configured CORS_ORIGINS."""
    # 1. Exact browser preflight for dashboard preview chat POST (includes X-Requested-With from ApiClient)
    preflight_ok = await async_client.options(
        "/api/v1/chat/messages",
        headers={
            "Origin": DASHBOARD_ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type, x-requested-with, x-widget-token",
        },
    )
    assert preflight_ok.status_code == 200, preflight_ok.text
    assert preflight_ok.headers.get("access-control-allow-origin") == DASHBOARD_ORIGIN
    assert preflight_ok.headers.get("access-control-allow-credentials") == "true"
    assert preflight_ok.headers.get("access-control-allow-methods") == "POST, OPTIONS"
    assert (
        preflight_ok.headers.get("access-control-allow-headers")
        == "Authorization, Content-Type, X-Requested-With, X-Widget-Token"
    )

    # 2. Untrusted/non-dashboard origins MUST NOT be allowed to send X-Requested-With or arbitrary headers
    preflight_public_xrw = await async_client.options(
        "/api/v1/chat/messages",
        headers={
            "Origin": PUBLIC_ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type, x-requested-with, x-widget-token",
        },
    )
    assert preflight_public_xrw.status_code == 400
    assert "access-control-allow-origin" not in preflight_public_xrw.headers

    preflight_untrusted = await async_client.options(
        "/api/v1/chat/messages",
        headers={
            "Origin": "http://evil.example",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type, x-requested-with, x-widget-token",
        },
    )
    assert preflight_untrusted.status_code == 400
    assert "access-control-allow-origin" not in preflight_untrusted.headers

    # Even configured dashboard origins still reject disallowed custom headers on /chat/messages
    preflight_bad_header = await async_client.options(
        "/api/v1/chat/messages",
        headers={
            "Origin": DASHBOARD_ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type, x-evil-header",
        },
    )
    assert preflight_bad_header.status_code == 400
    assert "access-control-allow-origin" not in preflight_bad_header.headers

    # 3. Preview token -> POST /api/v1/chat/messages succeeds with X-Requested-With + X-Widget-Token
    _, cookie_val = await _register_and_login(async_client)
    biz_res = await async_client.post(
        "/api/v1/businesses",
        json={"name": f"Preview Flow {uuid.uuid4().hex[:6]}"},
        headers={
            "Authorization": f"Bearer {cookie_val}",
            "Origin": DASHBOARD_ORIGIN,
        },
    )
    assert biz_res.status_code == 201

    prev_res = await async_client.post(
        "/api/v1/chat/preview-token",
        headers={
            "Authorization": f"Bearer {cookie_val}",
            "Origin": DASHBOARD_ORIGIN,
            "X-Requested-With": "XMLHttpRequest",
        },
    )
    assert prev_res.status_code == 200
    preview_token = prev_res.json()["token"]

    # Missing token fails 401; missing Origin fails 403
    no_tok_res = await async_client.post(
        "/api/v1/chat/messages",
        json={"message": "No token", "request_id": str(uuid.uuid4())},
        headers={"Origin": DASHBOARD_ORIGIN, "X-Requested-With": "XMLHttpRequest"},
    )
    assert no_tok_res.status_code == 401

    no_origin_res = await async_client.post(
        "/api/v1/chat/messages",
        json={"message": "No origin", "request_id": str(uuid.uuid4())},
        headers={"X-Widget-Token": preview_token, "X-Requested-With": "XMLHttpRequest"},
    )
    assert no_origin_res.status_code == 403

    with patch.object(
        chat_service.orchestrator,
        "handle_turn",
        return_value=AgentTurnOutput(
            response="Preview reply with X-Requested-With.",
            language=LanguageCode.EN,
            intent=IntentType.FAQ,
            agent=AgentType.CHAT,
            confidence=0.95,
        ),
    ):
        post_res = await async_client.post(
            "/api/v1/chat/messages",
            json={"message": "Hello from preview", "request_id": str(uuid.uuid4())},
            headers={
                "Origin": DASHBOARD_ORIGIN,
                "X-Widget-Token": preview_token,
                "X-Requested-With": "XMLHttpRequest",
            },
        )
    assert post_res.status_code == 200, post_res.text
    assert post_res.headers.get("access-control-allow-origin") == DASHBOARD_ORIGIN
    assert post_res.headers.get("access-control-allow-credentials") == "true"
    assert post_res.json()["message"]["content"] == "Preview reply with X-Requested-With."
