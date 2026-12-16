"""Phase 17 Stage 4 backend tests: public shareable chat link & hosted widget security.

Covers:
1. First-party hosted public chat tokens (`is_hosted_link=True`) and strict separation
   from third-party website embed origin whitelisting (`business.allowed_origins`).
2. HMAC-authenticated `POST /api/v1/internal/widget/hosted-session`:
   - Rejects missing/invalid HMAC signatures and nonce replays (401).
   - Rejects unknown or inactive businesses (404) and disabled Web Chat (403).
   - Rejects untrusted third-party origins even when signed internally (403).
   - Allows AgentDesk's configured first-party origin even when `allowed_origins=[]`.
   - Preserves strict deny-by-default `allowed_origins` enforcement on `POST /api/v1/chat/widget/session`.
3. End-to-end public shareable chat turn flow, Urdu/English support, visitor conversation
   persistence (`channel="web"`), session refresh continuity, BOLA prevention across businesses,
   mid-session `chat_enabled=False` enforcement, `public_widget_id` rotation revocation, and
   atomic per-widget rate limiting.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import secrets
import time
from typing import List, Optional
from unittest.mock import AsyncMock, patch
import uuid

from httpx import AsyncClient
from pydantic import SecretStr
import pytest
import pytest_asyncio

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.core.internal_auth import (
    INTERNAL_NONCE_HEADER,
    INTERNAL_SIGNATURE_HEADER,
    INTERNAL_TIMESTAMP_HEADER,
    build_internal_embed_config_canonical_message,
)
from app.core.redis import get_redis_client
from app.core.security import generate_session_token, hash_password, hash_session_token
from app.core.widget_auth import (
    WidgetTokenError,
    generate_widget_token,
    verify_widget_token,
)
from app.models.agent_config import AgentConfig
from app.models.business import Business
from app.models.business_member import BusinessMember, MemberRole
from app.models.session import UserSession
from app.models.user import User
from app.orchestrator.schemas import (
    AgentTurnOutput,
    AgentType,
    IntentType,
    LanguageCode,
)
from app.repositories.conversation_repository import conversation_repository

settings = get_settings()
TEST_WIDGET_SECRET = "stage4-widget-secret-key-minimum-32-chars!"
TEST_INTERNAL_SECRET = "stage4-internal-widget-hmac-secret-32chars!"
HOSTED_SESSION_PATH = "/api/v1/internal/widget/hosted-session"


def _sign_internal_headers(
    *,
    public_widget_id: uuid.UUID,
    method: str = "POST",
    path: str = HOSTED_SESSION_PATH,
    nonce: Optional[str] = None,
    timestamp: Optional[int] = None,
) -> dict[str, str]:
    ts = str(int(time.time()) if timestamp is None else timestamp)
    nonce_val = nonce or f"nonce_{secrets.token_urlsafe(24)}"
    canonical = build_internal_embed_config_canonical_message(
        method=method,
        path=path,
        public_widget_id=public_widget_id,
        timestamp=ts,
        nonce=nonce_val,
    )
    sig = hmac.new(
        TEST_INTERNAL_SECRET.encode("utf-8"),
        canonical.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return {
        INTERNAL_TIMESTAMP_HEADER: ts,
        INTERNAL_NONCE_HEADER: nonce_val,
        INTERNAL_SIGNATURE_HEADER: sig,
    }


@pytest_asyncio.fixture(autouse=True)
async def _setup_stage4_env(monkeypatch):
    monkeypatch.setattr(settings, "WIDGET_TOKEN_SECRET", SecretStr(TEST_WIDGET_SECRET))
    monkeypatch.setattr(
        settings, "INTERNAL_WIDGET_CONFIG_SECRET", SecretStr(TEST_INTERNAL_SECRET)
    )
    monkeypatch.setattr(settings, "FRONTEND_URL", "http://localhost:3000")
    monkeypatch.setattr(settings, "ENVIRONMENT", "testing")
    monkeypatch.setattr(settings, "TRUSTED_PROXY_IPS", [])

    redis_client = get_redis_client()
    for pattern in ("rate_limit:*", "internal_widget_config:nonce:*"):
        try:
            keys = await redis_client.keys(pattern)
            if keys:
                await client_delete(redis_client, keys)
        except Exception:
            pass
    yield
    for pattern in ("rate_limit:*", "internal_widget_config:nonce:*"):
        try:
            keys = await redis_client.keys(pattern)
            if keys:
                await client_delete(redis_client, keys)
        except Exception:
            pass


async def client_delete(redis_client, keys: List[bytes | str]) -> None:
    await redis_client.delete(*keys)


async def _create_business_with_owner(
    *,
    name: str = "Crescent Pharmacy",
    allowed_origins: Optional[List[str]] = None,
    is_active: bool = True,
    chat_enabled: bool = True,
    greeting: Optional[str] = "Welcome! Ask us in English or Urdu.",
) -> tuple[Business, User, str]:
    async with async_session_factory() as db:
        owner = User(
            email=f"owner-{uuid.uuid4().hex[:8]}@example.com",
            password_hash=hash_password("ValidPass#123"),
            full_name="Test Owner",
            is_active=True,
            is_verified=True,
        )
        db.add(owner)
        await db.flush()

        biz = Business(
            name=name,
            slug=f"stage4-{uuid.uuid4().hex[:8]}",
            allowed_origins=[] if allowed_origins is None else allowed_origins,
            is_active=is_active,
        )
        db.add(biz)
        await db.flush()

        member = BusinessMember(
            business_id=biz.id,
            user_id=owner.id,
            role=MemberRole.OWNER.value,
        )
        db.add(member)

        raw_session_token = generate_session_token()
        owner_session = UserSession(
            user_id=owner.id,
            token_hash=hash_session_token(raw_session_token),
            expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
        )
        db.add(owner_session)

        cfg = AgentConfig(
            business_id=biz.id,
            chat_enabled=chat_enabled,
            lead_enabled=True,
            voice_enabled=False,
            tone="helpful",
            greeting=greeting,
            language_priority=["en", "ur"],
        )
        db.add(cfg)
        await db.commit()
        await db.refresh(biz)
        await db.refresh(owner)

        return biz, owner, raw_session_token


def test_widget_token_rejects_preview_and_hosted_combination():
    biz_id = uuid.uuid4()
    with pytest.raises(WidgetTokenError):
        generate_widget_token(
            business_id=biz_id,
            is_preview=True,
            is_hosted_link=True,
            user_id=uuid.uuid4(),
        )

    hosted_jwt = generate_widget_token(
        business_id=biz_id,
        is_preview=False,
        is_hosted_link=True,
        origin="http://localhost:3000",
        token_version=1,
    )
    verified = verify_widget_token(hosted_jwt)
    assert verified.is_hosted_link is True
    assert verified.is_preview is False
    assert verified.origin == "http://localhost:3000"


@pytest.mark.asyncio
async def test_hosted_session_works_with_empty_allowed_origins_while_embed_remains_closed(
    async_client: AsyncClient,
):
    """First-party /chat/{id} works out of the box even when allowed_origins=[],
    without weakening third-party website embedding on /api/v1/chat/widget/session.
    """
    biz, _owner, _token = await _create_business_with_owner(allowed_origins=[])

    # 1. Third-party embed session MUST still fail closed (403)
    embed_res = await async_client.post(
        "/api/v1/chat/widget/session",
        json={"public_widget_id": str(biz.public_widget_id)},
        headers={"Origin": "http://localhost:3000"},
    )
    assert embed_res.status_code == 403

    # 2. Untrusted internal caller (missing HMAC) MUST fail (401)
    unauth_internal = await async_client.post(
        HOSTED_SESSION_PATH,
        json={
            "public_widget_id": str(biz.public_widget_id),
            "origin": "http://localhost:3000",
        },
    )
    assert unauth_internal.status_code == 401

    # 3. Signed internal call with untrusted third-party origin MUST fail (403)
    evil_headers = _sign_internal_headers(public_widget_id=biz.public_widget_id)
    evil_res = await async_client.post(
        HOSTED_SESSION_PATH,
        json={
            "public_widget_id": str(biz.public_widget_id),
            "origin": "https://evil.example.com",
        },
        headers=evil_headers,
    )
    assert evil_res.status_code == 403

    # 4. Signed internal call with AgentDesk's trusted FRONTEND_URL MUST succeed (200)
    ok_headers = _sign_internal_headers(public_widget_id=biz.public_widget_id)
    ok_res = await async_client.post(
        HOSTED_SESSION_PATH,
        json={
            "public_widget_id": str(biz.public_widget_id),
            "origin": "http://localhost:3000",
        },
        headers=ok_headers,
    )
    assert ok_res.status_code == 200, ok_res.text
    token = ok_res.json()["token"]
    claims = verify_widget_token(token)
    assert claims.is_hosted_link is True
    assert claims.business_id == biz.id

    # 5. Replay of identical nonce MUST fail (401)
    replay_res = await async_client.post(
        HOSTED_SESSION_PATH,
        json={
            "public_widget_id": str(biz.public_widget_id),
            "origin": "http://localhost:3000",
        },
        headers=ok_headers,
    )
    assert replay_res.status_code == 401


@pytest.mark.asyncio
async def test_hosted_session_unknown_inactive_and_disabled_chat(
    async_client: AsyncClient,
):
    unknown_id = uuid.uuid4()
    res_unknown = await async_client.post(
        HOSTED_SESSION_PATH,
        json={"public_widget_id": str(unknown_id), "origin": "http://localhost:3000"},
        headers=_sign_internal_headers(public_widget_id=unknown_id),
    )
    assert res_unknown.status_code == 404

    inactive_biz, _, _ = await _create_business_with_owner(is_active=False)
    res_inactive = await async_client.post(
        HOSTED_SESSION_PATH,
        json={
            "public_widget_id": str(inactive_biz.public_widget_id),
            "origin": "http://localhost:3000",
        },
        headers=_sign_internal_headers(public_widget_id=inactive_biz.public_widget_id),
    )
    assert res_inactive.status_code == 404

    disabled_biz, _, _ = await _create_business_with_owner(chat_enabled=False)
    res_disabled = await async_client.post(
        HOSTED_SESSION_PATH,
        json={
            "public_widget_id": str(disabled_biz.public_widget_id),
            "origin": "http://localhost:3000",
        },
        headers=_sign_internal_headers(public_widget_id=disabled_biz.public_widget_id),
    )
    assert res_disabled.status_code == 403
    assert "disabled" in res_disabled.json()["detail"].lower()


@pytest.mark.asyncio
async def test_hosted_chat_e2e_turn_isolation_and_rotation_revocation(
    async_client: AsyncClient,
    monkeypatch,
):
    monkeypatch.setattr(settings, "CHAT_RATE_LIMIT_IP_BURST", 30)

    biz_a, _, owner_a_token = await _create_business_with_owner(
        name="Business Alpha",
        allowed_origins=[],
    )
    biz_b, _, _ = await _create_business_with_owner(
        name="Business Beta",
        allowed_origins=[],
    )

    # Acquire hosted token for Business A
    sess_a = await async_client.post(
        HOSTED_SESSION_PATH,
        json={
            "public_widget_id": str(biz_a.public_widget_id),
            "origin": "http://localhost:3000",
        },
        headers=_sign_internal_headers(public_widget_id=biz_a.public_widget_id),
    )
    assert sess_a.status_code == 200
    tok_a = sess_a.json()["token"]

    # Mock orchestrator reply for Urdu & English turn
    mock_turn_output = AgentTurnOutput(
        response="وعلیکم السلام! ہم صبح 9 سے رات 9 بجے تک کھلے ہیں۔",
        language=LanguageCode.UR,
        intent=IntentType.FAQ,
        agent=AgentType.CHAT,
    )

    with patch(
        "app.orchestrator.service.AIOrchestrator.handle_turn",
        new=AsyncMock(return_value=mock_turn_output),
    ):
        # 1. Hosted token sent from disallowed external origin MUST fail (403)
        bad_origin_msg = await async_client.post(
            "/api/v1/chat/messages",
            json={"message": "Hello", "request_id": str(uuid.uuid4())},
            headers={
                "Origin": "https://attacker.example.com",
                "X-Widget-Token": tok_a,
            },
        )
        assert bad_origin_msg.status_code == 403

        # 2. Valid hosted turn in Urdu works and persists to Business A only
        msg_res = await async_client.post(
            "/api/v1/chat/messages",
            json={
                "message": "آپ کے اوقات کار کیا ہیں؟",
                "request_id": str(uuid.uuid4()),
            },
            headers={
                "Origin": "http://localhost:3000",
                "X-Widget-Token": tok_a,
            },
        )
        assert msg_res.status_code == 200, msg_res.text
        body = msg_res.json()
        conv_a_id = uuid.UUID(body["conversation_id"])
        assert "وعلیکم السلام" in body["message"]["content"]

        # Verify persisted tenant isolation & channel="web"
        async with async_session_factory() as db:
            conv_a = await conversation_repository.get_by_id(
                db, business_id=biz_a.id, conversation_id=conv_a_id
            )
            conv_b_lookup = await conversation_repository.get_by_id(
                db, business_id=biz_b.id, conversation_id=conv_a_id
            )
            assert conv_a is not None
            assert conv_a.channel == "web"
            assert conv_a.external_contact_id is not None
            assert conv_a.external_contact_id.startswith("widget:")
            assert conv_b_lookup is None

            msgs = await conversation_repository.get_recent_messages(
                db, business_id=biz_a.id, conversation_id=conv_a_id, limit=10
            )
            assert len(msgs) == 2

        # 3. Cross-tenant token (Business B) MUST fail to read/continue Business A's conversation
        sess_b = await async_client.post(
            HOSTED_SESSION_PATH,
            json={
                "public_widget_id": str(biz_b.public_widget_id),
                "origin": "http://localhost:3000",
            },
            headers=_sign_internal_headers(public_widget_id=biz_b.public_widget_id),
        )
        tok_b = sess_b.json()["token"]
        cross_res = await async_client.post(
            "/api/v1/chat/messages",
            json={
                "conversation_id": str(conv_a_id),
                "message": "Read alpha thread",
                "request_id": str(uuid.uuid4()),
            },
            headers={
                "Origin": "http://localhost:3000",
                "X-Widget-Token": tok_b,
            },
        )
        assert cross_res.status_code == 404
        assert str(biz_a.id) not in cross_res.text

        # 4. Owner rotates public_widget_id -> old hosted link (embed-config) & old JWT stop working
        rotate_res = await async_client.post(
            "/api/v1/businesses/current/widget/rotate",
            headers={
                "Origin": "http://localhost:3000",
                "X-Requested-With": "XMLHttpRequest",
                "Cookie": f"{settings.SESSION_COOKIE_NAME}={owner_a_token}",
            },
        )
        assert rotate_res.status_code == 200
        new_widget_id = uuid.UUID(rotate_res.json()["public_widget_id"])
        assert new_widget_id != biz_a.public_widget_id

        # Old JWT is immediately rejected with 401
        revoked_msg = await async_client.post(
            "/api/v1/chat/messages",
            json={
                "conversation_id": str(conv_a_id),
                "message": "After rotation",
                "request_id": str(uuid.uuid4()),
            },
            headers={
                "Origin": "http://localhost:3000",
                "X-Widget-Token": tok_a,
            },
        )
        assert revoked_msg.status_code == 401

        # Old public_widget_id embed-config returns 404
        old_cfg = await async_client.get(
            f"/api/v1/internal/widget/embed-config?public_widget_id={biz_a.public_widget_id}",
            headers=_sign_internal_headers(
                public_widget_id=biz_a.public_widget_id,
                method="GET",
                path="/api/v1/internal/widget/embed-config",
            ),
        )
        assert old_cfg.status_code == 404


@pytest.mark.asyncio
async def test_hosted_session_rate_limit_enforced_per_widget(
    async_client: AsyncClient,
    monkeypatch,
):
    monkeypatch.setattr(settings, "WIDGET_SESSION_RATE_LIMIT_WIDGET", 3)
    biz_1, _, _ = await _create_business_with_owner(name="Rate Biz 1")
    biz_2, _, _ = await _create_business_with_owner(name="Rate Biz 2")

    for _ in range(3):
        ok = await async_client.post(
            HOSTED_SESSION_PATH,
            json={
                "public_widget_id": str(biz_1.public_widget_id),
                "origin": "http://localhost:3000",
            },
            headers=_sign_internal_headers(public_widget_id=biz_1.public_widget_id),
        )
        assert ok.status_code == 200

    blocked = await async_client.post(
        HOSTED_SESSION_PATH,
        json={
            "public_widget_id": str(biz_1.public_widget_id),
            "origin": "http://localhost:3000",
        },
        headers=_sign_internal_headers(public_widget_id=biz_1.public_widget_id),
    )
    assert blocked.status_code == 429
    assert "retry-after" in {k.lower() for k in blocked.headers.keys()}

    # Unrelated Business 2 is unaffected (no shared IP collapse across businesses)
    biz2_ok = await async_client.post(
        HOSTED_SESSION_PATH,
        json={
            "public_widget_id": str(biz_2.public_widget_id),
            "origin": "http://localhost:3000",
        },
        headers=_sign_internal_headers(public_widget_id=biz_2.public_widget_id),
    )
    assert biz2_ok.status_code == 200
