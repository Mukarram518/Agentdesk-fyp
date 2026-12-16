"""Phase 16 Stage 3 tests: Public Chat & Voice WebSocket security hardening."""

import asyncio
import base64
from datetime import datetime, timedelta, timezone
import json
import os
from typing import Any, Dict, List, Optional, Tuple
import uuid

from httpx import AsyncClient
from pydantic import SecretStr, ValidationError
import pytest

from app.core.config import Settings, get_settings
from app.core.database import async_session_factory
from app.core.redis import get_redis_client
from app.core.voice_security import (
    VoiceTokenConfigurationError,
    generate_voice_ws_token,
    verify_voice_ws_token,
)
from app.core.widget_auth import (
    WidgetTokenError,
    WidgetTokenInvalidSignatureError,
    generate_widget_token,
    verify_widget_token,
    verify_widget_token_for_refresh,
)
from app.main import app
from app.models import Business, User
from app.models.business_member import MemberRole
from app.models.conversation import ConversationChannel, ConversationStatus
from app.orchestrator.schemas import AgentConfig as OrchestratorAgentConfig, AgentTurnInput, ChannelType, LanguageCode
from app.orchestrator.service import AIOrchestrator
from app.providers.llm.schemas import LLMResponse
from app.repositories import agent_config_repository, business_repository, conversation_repository
from app.schemas.voice import VoiceClientControlMessage
from app.services.voice_session_store import voice_session_store
from tests.conftest import verify_test_user_email

settings = get_settings()

TEST_WIDGET_SECRET = "stage3-widget-secret-min-32-chars-0123456789!"
TEST_VOICE_SECRET = "stage3-voice-ws-secret-min-32-chars-9876543210!"


async def _register_and_login(async_client: AsyncClient, *, name: str = "Stage3 Owner") -> Tuple[dict, str]:
    email = f"s3_{uuid.uuid4().hex[:10]}@example.com"
    password = "StrongPassword123!"
    reg = await async_client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "full_name": name},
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


async def _create_owner_business(
    async_client: AsyncClient,
    *,
    allowed_origins: Optional[List[str]] = None,
) -> Tuple[dict, str, dict]:
    user, token = await _register_and_login(async_client)
    biz_res = await async_client.post(
        "/api/v1/businesses",
        json={"name": f"Stage3 Biz {uuid.uuid4().hex[:6]}"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert biz_res.status_code == 201, biz_res.text
    biz = biz_res.json()
    biz_id = uuid.UUID(biz["id"])
    origins = ["https://merchant.example"] if allowed_origins is None else allowed_origins
    async with async_session_factory() as db:
        db_biz = await business_repository.get_by_id(db, biz_id)
        assert db_biz is not None
        db_biz.allowed_origins = origins
        await agent_config_repository.create_default(db, business_id=biz_id)
        await db.commit()
        biz["public_widget_id"] = str(db_biz.public_widget_id)
    return user, token, biz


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

    redis_client = get_redis_client()
    for pattern in ("ws:voice:*", "lock:chat:*"):
        try:
            keys = await redis_client.keys(pattern)
            if keys:
                await redis_client.delete(*keys)
        except Exception:
            pass


class _AsgiWebSocketHarness:
    """In-loop ASGI WebSocket test driver executing the real FastAPI WebSocket route."""

    def __init__(
        self,
        *,
        path: str = "/ws/v1/voice",
        query_string: str = "",
        headers: Optional[List[Tuple[bytes, bytes]]] = None,
        client: Tuple[str, int] = ("127.0.0.1", 51234),
    ) -> None:
        self._in_queue: asyncio.Queue[Dict[str, Any]] = asyncio.Queue()
        self._out_queue: asyncio.Queue[Dict[str, Any]] = asyncio.Queue()
        self.scope: Dict[str, Any] = {
            "type": "websocket",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "scheme": "ws",
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": query_string.encode("ascii"),
            "headers": headers or [],
            "client": client,
            "server": ("testserver", 80),
        }
        self._task: Optional[asyncio.Task[None]] = None
        self.accepted = False
        self.closed_code: Optional[int] = None

    async def __aenter__(self) -> "_AsgiWebSocketHarness":
        await self._in_queue.put({"type": "websocket.connect"})
        self._task = asyncio.create_task(app(self.scope, self._receive, self._send))
        first = await asyncio.wait_for(self._out_queue.get(), timeout=5.0)
        if first["type"] == "websocket.accept":
            self.accepted = True
        elif first["type"] == "websocket.close":
            self.closed_code = int(first.get("code", 1000))
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if self.accepted and self.closed_code is None:
            await self._in_queue.put({"type": "websocket.disconnect", "code": 1000})
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, timeout=5.0)
            except asyncio.TimeoutError:
                self._task.cancel()
                try:
                    await self._task
                except BaseException:
                    pass

    async def _receive(self) -> Dict[str, Any]:
        return await self._in_queue.get()

    async def _send(self, message: Dict[str, Any]) -> None:
        if message["type"] == "websocket.close":
            self.closed_code = int(message.get("code", 1000))
        await self._out_queue.put(message)

    async def send_json(self, data: Dict[str, Any]) -> None:
        await self._in_queue.put({"type": "websocket.receive", "text": json.dumps(data)})

    async def send_bytes(self, raw: bytes) -> None:
        await self._in_queue.put({"type": "websocket.receive", "bytes": raw})

    async def receive_event(self, timeout: float = 5.0) -> Dict[str, Any]:
        msg = await asyncio.wait_for(self._out_queue.get(), timeout=timeout)
        if msg["type"] == "websocket.send":
            if msg.get("text") is not None:
                return {"kind": "json", "data": json.loads(msg["text"])}
            if msg.get("bytes") is not None:
                return {"kind": "bytes", "bytes": msg["bytes"]}
        return {"kind": "close", "code": msg.get("code", 1000)}


# =====================================================================
# 1. Public Chat Security Tests
# =====================================================================


@pytest.mark.asyncio
async def test_public_chat_visitor_ownership_cross_channel_and_refresh_continuity(
    async_client: AsyncClient,
    monkeypatch,
):
    """Prevents same-tenant visitor hijacking and cross-channel injection while preserving token refresh."""
    monkeypatch.setattr(settings, "WIDGET_TOKEN_SECRET", SecretStr(TEST_WIDGET_SECRET))
    monkeypatch.setattr(settings, "CHAT_RATE_LIMIT_IP_BURST", 20)

    owner, owner_token, biz = await _create_owner_business(
        async_client, allowed_origins=["https://merchant.example"]
    )
    biz_id = uuid.UUID(biz["id"])
    pub_widget_id = biz["public_widget_id"]

    try:
        # Mint two separate public visitor sessions on the SAME business and origin
        s_a = await async_client.post(
            "/api/v1/chat/widget/session",
            json={"public_widget_id": pub_widget_id},
            headers={"Origin": "https://merchant.example"},
        )
        s_b = await async_client.post(
            "/api/v1/chat/widget/session",
            json={"public_widget_id": pub_widget_id},
            headers={"Origin": "https://merchant.example"},
        )
        assert s_a.status_code == 200 and s_b.status_code == 200
        tok_a = s_a.json()["token"]
        tok_b = s_b.json()["token"]

        p_a = verify_widget_token(tok_a)
        p_b = verify_widget_token(tok_b)
        assert p_a.visitor_session_id and p_b.visitor_session_id
        assert p_a.visitor_session_id != p_b.visitor_session_id

        # Visitor A creates a web conversation
        turn_a = await async_client.post(
            "/api/v1/chat/messages",
            json={"message": "Hello from Visitor A", "request_id": str(uuid.uuid4())},
            headers={"X-Widget-Token": tok_a, "Origin": "https://merchant.example"},
        )
        assert turn_a.status_code == 200, turn_a.text
        conv_a_id = turn_a.json()["conversation_id"]

        # Visitor B on same business tries to hijack Visitor A's conversation_id -> 404 without leaking biz_id
        hijack = await async_client.post(
            "/api/v1/chat/messages",
            json={
                "conversation_id": conv_a_id,
                "message": "Read Visitor A context!",
                "request_id": str(uuid.uuid4()),
            },
            headers={"X-Widget-Token": tok_b, "Origin": "https://merchant.example"},
        )
        assert hijack.status_code == 404
        assert str(biz_id) not in hijack.text
        assert conv_a_id not in hijack.text

        # Visitor A refreshes session by passing expired/current X-Widget-Token -> retains sid & continues thread
        expired_a = generate_widget_token(
            business_id=biz_id,
            issued_at=datetime.now(timezone.utc) - timedelta(minutes=30),
            expire_minutes=15,
            is_preview=False,
            origin="https://merchant.example",
            token_version=1,
            visitor_session_id=p_a.visitor_session_id,
        )
        refresh_a = await async_client.post(
            "/api/v1/chat/widget/session",
            json={"public_widget_id": pub_widget_id},
            headers={
                "Origin": "https://merchant.example",
                "X-Widget-Token": expired_a,
            },
        )
        assert refresh_a.status_code == 200
        tok_a_refreshed = refresh_a.json()["token"]
        assert verify_widget_token(tok_a_refreshed).visitor_session_id == p_a.visitor_session_id

        follow_a = await async_client.post(
            "/api/v1/chat/messages",
            json={
                "conversation_id": conv_a_id,
                "message": "Visitor A follow-up after token refresh",
                "request_id": str(uuid.uuid4()),
            },
            headers={"X-Widget-Token": tok_a_refreshed, "Origin": "https://merchant.example"},
        )
        assert follow_a.status_code == 200
        assert follow_a.json()["conversation_id"] == conv_a_id

        # Forged X-Widget-Token during session refresh must NOT preserve claimed sid
        forged = "forged.token.value"
        refresh_forged = await async_client.post(
            "/api/v1/chat/widget/session",
            json={"public_widget_id": pub_widget_id},
            headers={"Origin": "https://merchant.example", "X-Widget-Token": forged},
        )
        assert refresh_forged.status_code == 200
        forged_sid = verify_widget_token(refresh_forged.json()["token"]).visitor_session_id
        assert forged_sid and forged_sid != p_a.visitor_session_id

        # Cross-channel injection (WhatsApp / Voice) and completed conversation rejected with 404
        async with async_session_factory() as db:
            wa_conv = await conversation_repository.create_conversation(
                db,
                business_id=biz_id,
                channel=ConversationChannel.WHATSAPP.value,
                external_contact_id="+923001112233",
            )
            voice_conv = await conversation_repository.create_conversation(
                db,
                business_id=biz_id,
                channel=ConversationChannel.VOICE.value,
            )
            closed_web = await conversation_repository.create_conversation(
                db,
                business_id=biz_id,
                channel=ConversationChannel.WEB.value,
                status=ConversationStatus.COMPLETED.value,
                external_contact_id=f"widget:{p_a.visitor_session_id}",
            )
            await db.commit()

        for blocked_conv in (wa_conv.id, voice_conv.id, closed_web.id):
            resp = await async_client.post(
                "/api/v1/chat/messages",
                json={
                    "conversation_id": str(blocked_conv),
                    "message": "Cross-channel probe",
                    "request_id": str(uuid.uuid4()),
                },
                headers={"X-Widget-Token": tok_a_refreshed, "Origin": "https://merchant.example"},
            )
            assert resp.status_code == 404
            assert str(biz_id) not in resp.text

        # Preview token cannot hijack Visitor A's public conversation
        prev_res = await async_client.post(
            "/api/v1/chat/preview-token",
            headers={"Authorization": f"Bearer {owner_token}"},
        )
        assert prev_res.status_code == 200
        prev_tok = prev_res.json()["token"]
        prev_hijack = await async_client.post(
            "/api/v1/chat/messages",
            json={
                "conversation_id": conv_a_id,
                "message": "Preview hijack",
                "request_id": str(uuid.uuid4()),
            },
            headers={"X-Widget-Token": prev_tok, "Origin": "http://localhost:3000"},
        )
        assert prev_hijack.status_code == 404
    finally:
        await _cleanup(business_ids=[biz_id], user_ids=[uuid.UUID(owner["id"])])


@pytest.mark.asyncio
async def test_legacy_embed_config_removed_and_preview_user_role_rechecked(
    async_client: AsyncClient,
    monkeypatch,
):
    """Legacy GET /chat/widget/embed-config returns 404; preview JWT enforces live active user & role."""
    monkeypatch.setattr(settings, "WIDGET_TOKEN_SECRET", SecretStr(TEST_WIDGET_SECRET))

    owner, owner_token, biz = await _create_owner_business(async_client)
    owner_id = uuid.UUID(owner["id"])
    biz_id = uuid.UUID(biz["id"])

    try:
        legacy_res = await async_client.get(
            "/api/v1/chat/widget/embed-config",
            params={"public_widget_id": biz["public_widget_id"]},
        )
        assert legacy_res.status_code == 404

        prev_res = await async_client.post(
            "/api/v1/chat/preview-token",
            headers={"Authorization": f"Bearer {owner_token}"},
        )
        assert prev_res.status_code == 200
        prev_tok = prev_res.json()["token"]

        # Works while owner is active and role=owner
        ok_res = await async_client.post(
            "/api/v1/chat/messages",
            json={"message": "Preview turn 1", "request_id": str(uuid.uuid4())},
            headers={"X-Widget-Token": prev_tok, "Origin": "http://localhost:3000"},
        )
        assert ok_res.status_code == 200

        # Demote owner -> member: existing preview token returns 403
        async with async_session_factory() as db:
            mem = await business_repository.get_membership(db, business_id=biz_id, user_id=owner_id)
            assert mem is not None
            mem.role = MemberRole.MEMBER.value
            await db.commit()

        demoted_res = await async_client.post(
            "/api/v1/chat/messages",
            json={"message": "Preview turn after demotion", "request_id": str(uuid.uuid4())},
            headers={"X-Widget-Token": prev_tok, "Origin": "http://localhost:3000"},
        )
        assert demoted_res.status_code == 403

        # Restore owner role then deactivate user -> 401
        async with async_session_factory() as db:
            mem = await business_repository.get_membership(db, business_id=biz_id, user_id=owner_id)
            usr = await db.get(User, owner_id)
            assert mem is not None and usr is not None
            mem.role = MemberRole.OWNER.value
            usr.is_active = False
            await db.commit()

        deactivated_res = await async_client.post(
            "/api/v1/chat/messages",
            json={"message": "Preview turn while inactive", "request_id": str(uuid.uuid4())},
            headers={"X-Widget-Token": prev_tok, "Origin": "http://localhost:3000"},
        )
        assert deactivated_res.status_code == 401
    finally:
        await _cleanup(business_ids=[biz_id], user_ids=[owner_id])


@pytest.mark.asyncio
async def test_public_chat_body_cap_turn_limit_and_canonical_widget_token(
    async_client: AsyncClient,
    monkeypatch,
):
    """Enforces 16 KB body cap (413), per-conversation turn cap (429), and canonical base64url JWTs."""
    monkeypatch.setattr(settings, "WIDGET_TOKEN_SECRET", SecretStr(TEST_WIDGET_SECRET))
    monkeypatch.setattr(settings, "MAX_CHAT_REQUEST_BODY_BYTES", 16_384)
    monkeypatch.setattr(settings, "CHAT_MAX_TURNS_PER_CONVERSATION", 2)

    owner, _, biz = await _create_owner_business(
        async_client, allowed_origins=["https://merchant.example"]
    )
    biz_id = uuid.UUID(biz["id"])
    try:
        sess = await async_client.post(
            "/api/v1/chat/widget/session",
            json={"public_widget_id": biz["public_widget_id"]},
            headers={"Origin": "https://merchant.example"},
        )
        tok = sess.json()["token"]

        # Non-canonical padded JWT segment or malleable signature trailing bits rejected
        h, p, s = tok.split(".")
        with pytest.raises(WidgetTokenError):
            verify_widget_token(f"{h}=.{p}.{s}")
        # Flip lowest bit in unused padding bit position of last b64 char (malleable sig)
        last_char = s[-1]
        alt_char = "B" if last_char != "B" else "C"
        with pytest.raises((WidgetTokenError, WidgetTokenInvalidSignatureError)):
            verify_widget_token(f"{h}.{p}.{s[:-1]}{alt_char}")

        assert verify_widget_token_for_refresh("malformed") is None

        # >16 KB request body rejected with HTTP 413 on /api/v1/chat/messages
        oversized = await async_client.post(
            "/api/v1/chat/messages",
            content=json.dumps({"message": "x" * 17_000, "request_id": str(uuid.uuid4())}),
            headers={
                "Content-Type": "application/json",
                "X-Widget-Token": tok,
                "Origin": "https://merchant.example",
            },
        )
        assert oversized.status_code == 413

        # Per-conversation turn limit (2 turns allowed, 3rd returns HTTP 429)
        t1 = await async_client.post(
            "/api/v1/chat/messages",
            json={"message": "Turn 1", "request_id": str(uuid.uuid4())},
            headers={"X-Widget-Token": tok, "Origin": "https://merchant.example"},
        )
        assert t1.status_code == 200
        conv_id = t1.json()["conversation_id"]

        t2 = await async_client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_id, "message": "Turn 2", "request_id": str(uuid.uuid4())},
            headers={"X-Widget-Token": tok, "Origin": "https://merchant.example"},
        )
        assert t2.status_code == 200

        t3 = await async_client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": conv_id, "message": "Turn 3", "request_id": str(uuid.uuid4())},
            headers={"X-Widget-Token": tok, "Origin": "https://merchant.example"},
        )
        assert t3.status_code == 429
    finally:
        await _cleanup(business_ids=[biz_id], user_ids=[uuid.UUID(owner["id"])])


# =====================================================================
# 2. Voice Secret Separation & Voice WebSocket Security Tests
# =====================================================================


def test_voice_secret_must_exist_and_differ_from_widget_secret(monkeypatch):
    """Voice WS signing refuses missing secret or shared WIDGET_TOKEN_SECRET."""
    shared = "shared-secret-must-not-be-reused-32bytes!!"
    monkeypatch.setattr(settings, "WIDGET_TOKEN_SECRET", SecretStr(shared))
    monkeypatch.setattr(settings, "VOICE_WS_TOKEN_SECRET", None)

    with pytest.raises(VoiceTokenConfigurationError):
        generate_voice_ws_token(
            session_id=uuid.uuid4(),
            business_id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            conversation_id=uuid.uuid4(),
        )

    monkeypatch.setattr(settings, "VOICE_WS_TOKEN_SECRET", SecretStr(shared))
    with pytest.raises(VoiceTokenConfigurationError, match="distinct"):
        verify_voice_ws_token("a.b")

    # Production Settings validator rejects shared secret
    enc_key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    with pytest.raises(ValidationError, match="distinct"):
        Settings(
            _env_file=None,
            ENVIRONMENT="production",
            DEBUG=False,
            SESSION_COOKIE_SECURE=True,
            POSTGRES_PASSWORD="StrongDbPassword!987654",
            FRONTEND_URL="https://app.agentdesk.example",
            CORS_ORIGINS=["https://app.agentdesk.example"],
            GOOGLE_REDIRECT_URI="https://api.agentdesk.example/api/v1/auth/google/callback",
            GOOGLE_CALENDAR_REDIRECT_URI="https://api.agentdesk.example/api/v1/integrations/google-calendar/callback",
            WIDGET_TOKEN_SECRET=shared,
            INTERNAL_WIDGET_CONFIG_SECRET=shared,
            BOOKING_CONFIRMATION_HMAC_SECRET=shared,
            VOICE_WS_TOKEN_SECRET=shared,
            ENCRYPTION_KEY=enc_key,
        )


@pytest.mark.asyncio
async def test_voice_zset_slot_expiry_and_handshake_failure_slot_release(
    async_client: AsyncClient,
    monkeypatch,
):
    """Abandoned/expired ZSET slots auto-evict, and failed handshakes immediately release slots."""
    monkeypatch.setattr(settings, "WIDGET_TOKEN_SECRET", SecretStr(TEST_WIDGET_SECRET))
    monkeypatch.setattr(settings, "VOICE_WS_TOKEN_SECRET", SecretStr(TEST_VOICE_SECRET))
    monkeypatch.setattr(settings, "VOICE_WS_MAX_CONCURRENT_SESSIONS_PER_BUSINESS", 1)

    owner, owner_token, biz = await _create_owner_business(async_client)
    owner_id = uuid.UUID(owner["id"])
    biz_id = uuid.UUID(biz["id"])

    try:
        # 1. ZSET slot with 1s TTL expires cleanly without leaving a stuck active entry
        s_exp = uuid.uuid4()
        assert (
            await voice_session_store.acquire_concurrent_slot(
                business_id=biz_id,
                session_id=s_exp,
                max_concurrent=1,
                ttl_seconds=1,
            )
            is True
        )
        assert await voice_session_store.count_active_sessions(biz_id) == 1
        await asyncio.sleep(1.15)
        assert await voice_session_store.count_active_sessions(biz_id) == 0

        s_next = uuid.uuid4()
        assert (
            await voice_session_store.acquire_concurrent_slot(
                business_id=biz_id,
                session_id=s_next,
                max_concurrent=1,
                ttl_seconds=30,
            )
            is True
        )
        await voice_session_store.release_session(business_id=biz_id, session_id=s_next)

        # 2. Create session via REST -> deactivate user -> WS handshake rejects AND frees slot
        create_res = await async_client.post(
            "/api/v1/voice/session",
            headers={"Authorization": f"Bearer {owner_token}"},
        )
        assert create_res.status_code == 201
        ws_token = create_res.json()["ws_token"]
        assert await voice_session_store.count_active_sessions(biz_id) == 1

        async with async_session_factory() as db:
            usr = await db.get(User, owner_id)
            assert usr is not None
            usr.is_active = False
            await db.commit()

        async with _AsgiWebSocketHarness(
            query_string=f"token={ws_token}",
            headers=[(b"origin", b"http://localhost:3000")],
        ) as ws:
            assert ws.accepted is False
            assert ws.closed_code == 1008

        # Slot released immediately when handshake fails post-JTI
        assert await voice_session_store.count_active_sessions(biz_id) == 0

        # Reactivate user and verify new session can be acquired cleanly
        async with async_session_factory() as db:
            usr = await db.get(User, owner_id)
            assert usr is not None
            usr.is_active = True
            await db.commit()

        create_res_2 = await async_client.post(
            "/api/v1/voice/session",
            headers={"Authorization": f"Bearer {owner_token}"},
        )
        assert create_res_2.status_code == 201
    finally:
        await _cleanup(business_ids=[biz_id], user_ids=[owner_id])


@pytest.mark.asyncio
async def test_voice_ws_handshake_ip_limit_control_validation_ping_and_rate_limits(
    async_client: AsyncClient,
    monkeypatch,
):
    """Verifies WS handshake IP limit, encoding/content_type allowlists, ping non-extension, FPS, and turn limits."""
    monkeypatch.setattr(settings, "WIDGET_TOKEN_SECRET", SecretStr(TEST_WIDGET_SECRET))
    monkeypatch.setattr(settings, "VOICE_WS_TOKEN_SECRET", SecretStr(TEST_VOICE_SECRET))
    monkeypatch.setattr(settings, "VOICE_WS_HANDSHAKE_RATE_LIMIT_IP", 2)
    monkeypatch.setattr(settings, "VOICE_WS_IDLE_TIMEOUT_SECONDS", 1)
    monkeypatch.setattr(settings, "VOICE_WS_MAX_FRAMES_PER_SECOND", 4)
    monkeypatch.setattr(settings, "VOICE_WS_MAX_TURNS_PER_MINUTE", 2)
    monkeypatch.setattr(settings, "VOICE_WS_MAX_TURNS_PER_SESSION", 5)

    # 1. Strict control schema allowlists reject header/query injection values
    ok_ctrl = VoiceClientControlMessage(
        type="start",
        encoding="opus",
        content_type="audio/webm; codecs=opus",
    )
    assert ok_ctrl.content_type == "audio/webm;codecs=opus"
    for bad_kwargs in (
        {"type": "start", "encoding": "opus&tag=evil"},
        {"type": "start", "content_type": "text/html\r\nX-Injected: 1"},
    ):
        with pytest.raises(ValidationError):
            VoiceClientControlMessage(**bad_kwargs)

    # 2. Pre-accept WS handshake IP rate limit
    for _ in range(2):
        async with _AsgiWebSocketHarness(
            query_string="token=invalid",
            headers=[(b"origin", b"http://localhost:3000")],
            client=("198.51.100.77", 40000),
        ) as ws:
            assert ws.closed_code == 1008

    owner, owner_token, biz = await _create_owner_business(async_client)
    biz_id = uuid.UUID(biz["id"])
    try:
        s1 = await async_client.post(
            "/api/v1/voice/session",
            headers={"Authorization": f"Bearer {owner_token}"},
        )
        assert s1.status_code == 201
        # Same IP as the 2 earlier invalid attempts -> now rate-limited before accept()
        async with _AsgiWebSocketHarness(
            query_string=f"token={s1.json()['ws_token']}",
            headers=[(b"origin", b"http://localhost:3000")],
            client=("198.51.100.77", 40001),
        ) as ws_limited:
            assert ws_limited.accepted is False
            assert ws_limited.closed_code == 1008

        # 3. Ping frames do NOT extend idle_timeout
        monkeypatch.setattr(settings, "VOICE_WS_MAX_FRAMES_PER_SECOND", 30)
        s_ping = await async_client.post(
            "/api/v1/voice/session",
            headers={"Authorization": f"Bearer {owner_token}"},
        )
        assert s_ping.status_code == 201
        async with _AsgiWebSocketHarness(
            query_string=f"token={s_ping.json()['ws_token']}",
            headers=[(b"origin", b"http://localhost:3000")],
            client=("198.51.100.88", 40002),
        ) as ws_ping:
            assert ws_ping.accepted is True
            ev = await ws_ping.receive_event()
            assert ev["data"]["type"] == "session_started"

            saw_idle = False
            for _ in range(4):
                await asyncio.sleep(0.4)
                await ws_ping.send_json({"type": "ping"})
                # Drain events until either pong or idle close
                while True:
                    msg = await ws_ping.receive_event(timeout=2.0)
                    if msg["kind"] == "json" and msg["data"].get("type") == "error":
                        if msg["data"].get("code") == "session_idle_timeout":
                            saw_idle = True
                            break
                    if msg["kind"] == "json" and msg["data"].get("type") == "pong":
                        break
                    if msg["kind"] == "close":
                        break
                if saw_idle or msg["kind"] == "close":
                    break
            assert saw_idle is True

        # 4. In-session per-minute turn limit and per-second frame limit
        monkeypatch.setattr(settings, "VOICE_WS_IDLE_TIMEOUT_SECONDS", 10)
        monkeypatch.setattr(settings, "VOICE_WS_MAX_FRAMES_PER_SECOND", 20)
        monkeypatch.setattr(settings, "VOICE_WS_MAX_TURNS_PER_MINUTE", 1)
        s_turn = await async_client.post(
            "/api/v1/voice/session",
            headers={"Authorization": f"Bearer {owner_token}"},
        )
        assert s_turn.status_code == 201
        async with _AsgiWebSocketHarness(
            query_string=f"token={s_turn.json()['ws_token']}",
            headers=[(b"origin", b"http://localhost:3000")],
            client=("198.51.100.89", 40003),
        ) as ws_turn:
            assert ws_turn.accepted is True
            await ws_turn.receive_event()  # session_started

            # Turn 1 succeeds
            await ws_turn.send_bytes(b"RIFFfake")
            await ws_turn.send_json({"type": "utterance_end", "simulated_transcript": "Hello"})
            turn1_events = []
            for _ in range(6):
                ev = await ws_turn.receive_event()
                turn1_events.append(ev)
                if ev["kind"] == "json" and ev["data"].get("type") == "audio_end":
                    break
            assert any(e["kind"] == "json" and e["data"].get("type") == "assistant_text" for e in turn1_events)

            # Immediate Turn 2 exceeds per-minute turn limit cleanly
            await ws_turn.send_bytes(b"RIFFfake2")
            await ws_turn.send_json({"type": "utterance_end", "simulated_transcript": "Second"})
            rate_err = await ws_turn.receive_event()
            assert rate_err["kind"] == "json"
            assert rate_err["data"]["type"] == "error"
            assert rate_err["data"]["code"] == "turn_rate_limited"
            assert rate_err["data"]["recoverable"] is True

        # Frame-rate limit triggers non-recoverable close
        monkeypatch.setattr(settings, "VOICE_WS_MAX_FRAMES_PER_SECOND", 2)
        s_fps = await async_client.post(
            "/api/v1/voice/session",
            headers={"Authorization": f"Bearer {owner_token}"},
        )
        assert s_fps.status_code == 201
        async with _AsgiWebSocketHarness(
            query_string=f"token={s_fps.json()['ws_token']}",
            headers=[(b"origin", b"http://localhost:3000")],
            client=("198.51.100.90", 40004),
        ) as ws_fps:
            assert ws_fps.accepted is True
            await ws_fps.receive_event()
            await ws_fps.send_bytes(b"a")
            await ws_fps.send_bytes(b"b")
            await ws_fps.send_bytes(b"c")
            fps_err = await ws_fps.receive_event()
            assert fps_err["kind"] == "json"
            assert fps_err["data"]["code"] == "rate_limit_exceeded"
            assert fps_err["data"]["recoverable"] is False
    finally:
        await _cleanup(business_ids=[biz_id], user_ids=[uuid.UUID(owner["id"])])


@pytest.mark.asyncio
async def test_orchestrator_commits_open_db_transaction_before_llm_generate(
    async_client: AsyncClient,
):
    """Ensures AIOrchestrator does not hold an open PostgreSQL transaction across LLM calls."""
    observed_in_tx: List[bool] = []

    class _SpyLLM:
        provider_name = "spy_mock"
        model_name = "spy-model"

        async def generate(self, *, messages, tools=None, temperature=0.3):
            observed_in_tx.append(db_ref.in_transaction())
            return LLMResponse(content="Short reply without holding DB lock.")

    owner, _, biz = await _create_owner_business(async_client)
    biz_id = uuid.UUID(biz["id"])
    try:
        orch = AIOrchestrator(llm_provider=_SpyLLM())
        async with async_session_factory() as db_ref:
            # Start an explicit read transaction (simulating prior reads before handle_turn)
            await conversation_repository.create_conversation(
                db_ref,
                business_id=biz_id,
                channel=ConversationChannel.VOICE.value,
            )
            assert db_ref.in_transaction() is True
            res = await orch.handle_turn(
                db=db_ref,
                turn_input=AgentTurnInput(
                    business_id=biz_id,
                    channel=ChannelType.VOICE,
                    message="What are your hours?",
                    language=LanguageCode.EN,
                ),
                agent_config=OrchestratorAgentConfig(business_id=biz_id),
            )
            assert "Short reply" in res.response
            assert observed_in_tx == [False]
    finally:
        await _cleanup(business_ids=[biz_id], user_ids=[uuid.UUID(owner["id"])])
