"""Focused REST, WebSocket security, abuse-protection, and E2E tests for Phase 12 Stage 3."""

from datetime import datetime, timedelta
import asyncio
import json
from typing import Any, Dict, List, Optional, Tuple
import uuid
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from httpx import AsyncClient
from pydantic import SecretStr
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import select

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.main import app
from app.models import (
    BusinessMember,
    ConversationChannel,
    ConversationStatus,
    Lead,
    MemberRole,
    User,
)
from app.models.business import WEEKDAY_KEYS, default_operating_hours
from app.orchestrator.schemas import (
    AgentTurnOutput,
    AgentType,
    IntentType,
    LanguageCode,
)
from app.orchestrator.service import AIOrchestrator
from app.providers.llm.mock_provider import MockLLMProvider
from app.repositories import (
    agent_config_repository,
    business_repository,
    conversation_repository,
    message_repository,
)
from app.services.voice_service import voice_service
from app.services.voice_session_store import voice_session_store
from tests.conftest import verify_test_user_email

settings = get_settings()
TEST_VOICE_SECRET = "test_voice_ws_stage3_signing_secret_min_32_bytes_999"


async def _create_user_and_token(
    async_client: AsyncClient,
    *,
    name: str,
) -> Tuple[uuid.UUID, str]:
    email = f"voice_ws_{uuid.uuid4().hex[:10]}@example.com"
    password = "StrongPassword123!"
    reg = await async_client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "full_name": name},
    )
    assert reg.status_code == 201, reg.text
    user_id = uuid.UUID(reg.json()["user"]["id"])
    await verify_test_user_email(email)

    login = await async_client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200, login.text
    token = login.cookies[settings.SESSION_COOKIE_NAME]
    async_client.cookies.clear()
    return user_id, token


async def _create_owner_business(
    async_client: AsyncClient,
    *,
    owner_name: str = "Voice WS Owner",
    business_name: str = "Voice WS Clinic",
) -> Tuple[uuid.UUID, str, uuid.UUID]:
    user_id, token = await _create_user_and_token(async_client, name=owner_name)
    res = await async_client.post(
        "/api/v1/businesses",
        headers={"Authorization": f"Bearer {token}"},
        json={"name": business_name},
    )
    assert res.status_code == 201, res.text
    biz_id = uuid.UUID(res.json()["id"])

    async with async_session_factory() as db:
        biz = await business_repository.get_by_id(db, biz_id)
        assert biz is not None
        hours = default_operating_hours()
        for day_key in WEEKDAY_KEYS:
            hours[day_key] = {"is_open": True, "intervals": [{"open": "09:00", "close": "18:00"}]}
        biz.operating_hours = hours
        biz.timezone = "Asia/Karachi"
        await agent_config_repository.create_default(db, business_id=biz_id)
        await db.commit()
    return user_id, token, biz_id


async def _cleanup(business_ids: List[uuid.UUID], user_ids: List[uuid.UUID]) -> None:
    async with async_session_factory() as db:
        for bid in business_ids:
            biz = await business_repository.get_by_id(db, bid)
            if biz is not None:
                await db.delete(biz)
        for uid in user_ids:
            user = await db.get(User, uid)
            if user is not None:
                await db.delete(user)
        await db.commit()


class _AsgiWebSocketHarness:
    """In-loop ASGI WebSocket test driver executing the real FastAPI WebSocket route."""

    def __init__(
        self,
        *,
        path: str = "/ws/v1/voice",
        query_string: str = "",
        headers: Optional[List[Tuple[bytes, bytes]]] = None,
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
            "client": ("127.0.0.1", 51234),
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

    async def send_text(self, text: str) -> None:
        await self._in_queue.put({"type": "websocket.receive", "text": text})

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


@pytest.mark.asyncio
async def test_voice_rest_session_auth_rbac_rate_limits_and_fail_closed_503(
    async_client: AsyncClient,
    monkeypatch,
):
    from unittest.mock import MagicMock, patch

    monkeypatch.setattr(settings, "VOICE_WS_TOKEN_SECRET", SecretStr(TEST_VOICE_SECRET))
    monkeypatch.setattr(settings, "VOICE_SESSION_RATE_LIMIT_USER", 3)
    monkeypatch.setattr(settings, "VOICE_SESSION_RATE_LIMIT_BUSINESS", 10)
    monkeypatch.setattr(settings, "VOICE_WS_MAX_CONCURRENT_SESSIONS_PER_BUSINESS", 5)

    assert (await async_client.post("/api/v1/voice/session")).status_code == 401

    no_biz_id, no_biz_token = await _create_user_and_token(async_client, name="No Biz User")
    assert (
        await async_client.post(
            "/api/v1/voice/session",
            headers={"Authorization": f"Bearer {no_biz_token}"},
        )
    ).status_code == 404

    owner_id, owner_token, biz_id = await _create_owner_business(async_client)
    member_id, member_token = await _create_user_and_token(async_client, name="Regular Member")
    async with async_session_factory() as db:
        db.add(BusinessMember(business_id=biz_id, user_id=member_id, role=MemberRole.MEMBER.value))
        await db.commit()

    created_sessions: List[uuid.UUID] = []
    try:
        # Non-owner forbidden
        assert (
            await async_client.post(
                "/api/v1/voice/session",
                headers={"Authorization": f"Bearer {member_token}"},
            )
        ).status_code == 403

        # Extra business_id field rejected cleanly (server derives tenant strictly)
        assert (
            await async_client.post(
                "/api/v1/voice/session",
                headers={"Authorization": f"Bearer {owner_token}"},
                json={"business_id": str(uuid.uuid4())},
            )
        ).status_code == 422

        # Disabled voice returns 403
        async with async_session_factory() as db:
            await agent_config_repository.update(db, business_id=biz_id, voice_enabled=False)
            await db.commit()
        assert (
            await async_client.post(
                "/api/v1/voice/session",
                headers={"Authorization": f"Bearer {owner_token}"},
            )
        ).status_code == 403

        async with async_session_factory() as db:
            await agent_config_repository.update(db, business_id=biz_id, voice_enabled=True)
            await db.commit()

        # Wait — note first failed/403 call consumed 1 rate-limit token before VoiceDisabledError!
        # Let's check remaining 2 allowed requests succeed, 4th hits 429
        for _ in range(2):
            ok = await async_client.post(
                "/api/v1/voice/session",
                headers={"Authorization": f"Bearer {owner_token}"},
                json={"language": "ur"},
            )
            assert ok.status_code == 201, ok.text
            body = ok.json()
            assert body["ws_url"] == "/ws/v1/voice"
            assert body["stt_provider"] == "mock"
            assert body["tts_provider"] == "mock"
            created_sessions.append(uuid.UUID(body["session_id"]))

        res_429 = await async_client.post(
            "/api/v1/voice/session",
            headers={"Authorization": f"Bearer {owner_token}"},
        )
        assert res_429.status_code == 429
        assert int(res_429.headers["Retry-After"]) >= 1

        # Redis failure -> sanitized fail-closed 503
        broken_redis = MagicMock()

        async def _broken_eval(*args, **kwargs):
            raise RedisConnectionError("redis://secret-host:6379/0 unreachable")

        broken_redis.eval = _broken_eval
        with patch("app.core.rate_limit.get_redis_client", return_value=broken_redis):
            res_503 = await async_client.post(
                "/api/v1/voice/session",
                headers={"Authorization": f"Bearer {owner_token}"},
            )
        assert res_503.status_code == 503
        assert "secret-host" not in res_503.text
    finally:
        for sid in created_sessions:
            await voice_session_store.release_session(business_id=biz_id, session_id=sid)
        await _cleanup([biz_id], [owner_id, member_id, no_biz_id])


@pytest.mark.asyncio
async def test_voice_websocket_handshake_security_origin_and_token_replay(
    async_client: AsyncClient,
    monkeypatch,
):
    monkeypatch.setattr(settings, "VOICE_WS_TOKEN_SECRET", SecretStr(TEST_VOICE_SECRET))
    monkeypatch.setattr(settings, "CORS_ORIGINS", ["http://localhost:3000"])

    # Starlette TestClient rejects unauthenticated/bad-origin WS upgrade before accept()
    with TestClient(app) as sync_client:
        with pytest.raises(Exception):
            with sync_client.websocket_connect("/ws/v1/voice"):
                pass

    owner_id, owner_token, biz_id = await _create_owner_business(async_client)
    sid: Optional[uuid.UUID] = None
    try:
        res = await async_client.post(
            "/api/v1/voice/session",
            headers={"Authorization": f"Bearer {owner_token}"},
        )
        assert res.status_code == 201
        ws_token = res.json()["ws_token"]
        sid = uuid.UUID(res.json()["session_id"])

        # 1. Missing or disallowed Origin rejected before accept()
        async with _AsgiWebSocketHarness(
            query_string=f"token={ws_token}",
            headers=[],
        ) as h_no_origin:
            assert not h_no_origin.accepted
            assert h_no_origin.closed_code == 1008

        async with _AsgiWebSocketHarness(
            query_string=f"token={ws_token}",
            headers=[(b"origin", b"https://attacker.example")],
        ) as h_bad_origin:
            assert not h_bad_origin.accepted
            assert h_bad_origin.closed_code == 1008

        # 2. Tampered token rejected before accept()
        async with _AsgiWebSocketHarness(
            query_string=f"token={ws_token[:-1]}Z",
            headers=[(b"origin", b"http://localhost:3000")],
        ) as h_bad_tok:
            assert not h_bad_tok.accepted
            assert h_bad_tok.closed_code == 1008

        # 3. Valid Origin + valid single-use token succeeds, replay rejected!
        async with _AsgiWebSocketHarness(
            query_string=f"token={ws_token}",
            headers=[(b"origin", b"http://localhost:3000")],
        ) as h_ok:
            assert h_ok.accepted
            ev = await h_ok.receive_event()
            assert ev["kind"] == "json"
            assert ev["data"]["type"] == "session_started"

            # Replay exact same token while or after first handshake -> rejected!
            async with _AsgiWebSocketHarness(
                query_string=f"token={ws_token}",
                headers=[(b"origin", b"http://localhost:3000")],
            ) as h_replay:
                assert not h_replay.accepted
                assert h_replay.closed_code == 1008

            await h_ok.send_json({"type": "stop"})
            end_ev = await h_ok.receive_event()
            assert end_ev["kind"] == "json" and end_ev["data"]["type"] == "session_ended"
    finally:
        if sid is not None:
            await voice_session_store.release_session(business_id=biz_id, session_id=sid)
        await _cleanup([biz_id], [owner_id])


@pytest.mark.asyncio
async def test_voice_websocket_e2e_greeting_turns_interrupt_errors_limits_and_cleanup(
    async_client: AsyncClient,
    monkeypatch,
):
    monkeypatch.setattr(settings, "VOICE_WS_TOKEN_SECRET", SecretStr(TEST_VOICE_SECRET))
    monkeypatch.setattr(settings, "CORS_ORIGINS", ["http://localhost:3000"])
    monkeypatch.setattr(settings, "VOICE_WS_MAX_MESSAGE_BYTES", 2048)
    monkeypatch.setattr(settings, "VOICE_WS_IDLE_TIMEOUT_SECONDS", 2)

    async def _fake_turn(self, db, turn_input, **kwargs):
        if "sleep_long" in turn_input.message:
            await asyncio.sleep(3.0)
        if "اوقات" in turn_input.message:
            return AgentTurnOutput(
                agent=AgentType.VOICE,
                intent=IntentType.FAQ,
                language=LanguageCode.UR,
                response="ہم صبح 9 بجے سے شام 6 بجے تک کھلے ہیں۔",
            )
        return AgentTurnOutput(
            agent=AgentType.VOICE,
            intent=IntentType.FAQ,
            language=LanguageCode.EN,
            response="Our office is open Monday through Saturday from 9 AM to 6 PM.",
        )

    monkeypatch.setattr(AIOrchestrator, "handle_turn", _fake_turn)

    owner_id, owner_token, biz_id = await _create_owner_business(async_client)
    async with async_session_factory() as db:
        await agent_config_repository.update(
            db,
            business_id=biz_id,
            greeting="Hello! Welcome to **Voice Clinic**.",
            voice_id="voice_ws_mock_01",
        )
        await db.commit()

    sid1: Optional[uuid.UUID] = None
    sid2: Optional[uuid.UUID] = None
    try:
        r1 = await async_client.post(
            "/api/v1/voice/session",
            headers={"Authorization": f"Bearer {owner_token}"},
        )
        assert r1.status_code == 201
        d1 = r1.json()
        sid1 = uuid.UUID(d1["session_id"])
        cid1 = uuid.UUID(d1["conversation_id"])

        async with _AsgiWebSocketHarness(
            query_string=f"token={d1['ws_token']}",
            headers=[(b"origin", b"http://localhost:3000")],
        ) as ws:
            assert ws.accepted
            started = await ws.receive_event()
            assert started["data"]["type"] == "session_started"

            # Start emits greeting text + playable WAV audio
            await ws.send_json({"type": "start", "language": "en"})
            g_text = await ws.receive_event()
            assert g_text["data"]["type"] == "assistant_text"
            assert g_text["data"]["is_greeting"] is True
            assert "**" not in g_text["data"]["text"]

            g_audio_start = await ws.receive_event()
            assert g_audio_start["data"]["type"] == "audio_start"
            g_audio_bytes = await ws.receive_event()
            assert g_audio_bytes["kind"] == "bytes"
            assert g_audio_bytes["bytes"][:4] == b"RIFF"
            g_audio_end = await ws.receive_event()
            assert g_audio_end["data"]["type"] == "audio_end"

            # Malformed control frame yields recoverable error
            await ws.send_text("{bad-json")
            err_ev = await ws.receive_event()
            assert err_ev["data"]["type"] == "error"
            assert err_ev["data"]["recoverable"] is True

            # Ping -> Pong
            await ws.send_json({"type": "ping"})
            assert (await ws.receive_event())["data"]["type"] == "pong"

            # Audio + Urdu simulated turn -> transcript + assistant_text + playable WAV
            await ws.send_bytes(b"\x01\x02\x03\x04")
            await ws.send_json(
                {
                    "type": "utterance_end",
                    "language": "ur",
                    "simulated_transcript": "آپ کے اوقات کیا ہیں؟",
                }
            )
            tr = await ws.receive_event()
            assert tr["data"]["type"] == "transcript"
            assert tr["data"]["language"] == "ur"
            asst = await ws.receive_event()
            assert asst["data"]["type"] == "assistant_text"
            assert "کھلے" in asst["data"]["text"]
            assert (await ws.receive_event())["data"]["type"] == "audio_start"
            assert (await ws.receive_event())["bytes"][:4] == b"RIFF"
            assert (await ws.receive_event())["data"]["type"] == "audio_end"

            # Interrupt cancels slow turn cleanly
            await ws.send_bytes(b"\x05\x06\x07\x08")
            await ws.send_json({"type": "utterance_end", "simulated_transcript": "sleep_long"})
            await asyncio.sleep(0.05)
            await ws.send_json({"type": "interrupt"})
            int_ev = await ws.receive_event()
            assert int_ev["data"]["type"] == "interrupted"

            # Stop closes session and releases Redis
            await ws.send_json({"type": "stop"})
            end_ev = await ws.receive_event()
            assert end_ev["data"]["type"] == "session_ended"
            assert end_ev["data"]["reason"] == "stopped_by_client"

        assert await voice_session_store.get_session(sid1) is None
        assert await voice_session_store.count_active_sessions(biz_id) == 0

        async with async_session_factory() as db:
            conv = await conversation_repository.get_by_id(db, business_id=biz_id, conversation_id=cid1)
            assert conv is not None
            assert conv.channel == ConversationChannel.VOICE.value
            assert conv.status == ConversationStatus.COMPLETED.value
            msgs = await message_repository.get_messages_for_conversation(
                db, business_id=biz_id, conversation_id=cid1
            )
            assert len(msgs) >= 3

        # Session 2: Oversized binary frame (>2048) rejected and cleans up
        r2 = await async_client.post(
            "/api/v1/voice/session",
            headers={"Authorization": f"Bearer {owner_token}"},
        )
        assert r2.status_code == 201
        d2 = r2.json()
        sid2 = uuid.UUID(d2["session_id"])

        async with _AsgiWebSocketHarness(
            query_string=f"token={d2['ws_token']}",
            headers=[(b"origin", b"http://localhost:3000")],
        ) as ws2:
            assert (await ws2.receive_event())["data"]["type"] == "session_started"
            await ws2.send_bytes(b"X" * 3000)
            frame_err = await ws2.receive_event()
            assert frame_err["data"]["type"] == "error"
            assert frame_err["data"]["code"] == "frame_too_large"
            end_ev2 = await ws2.receive_event()
            assert end_ev2["data"]["type"] == "session_ended"

        assert await voice_session_store.count_active_sessions(biz_id) == 0
    finally:
        for sid in (sid1, sid2):
            if sid is not None:
                await voice_session_store.release_session(business_id=biz_id, session_id=sid)
        await _cleanup([biz_id], [owner_id])


@pytest.mark.asyncio
async def test_voice_websocket_idle_and_max_duration_timeouts_release_resources(
    async_client: AsyncClient,
    monkeypatch,
):
    monkeypatch.setattr(settings, "VOICE_WS_TOKEN_SECRET", SecretStr(TEST_VOICE_SECRET))
    monkeypatch.setattr(settings, "CORS_ORIGINS", ["http://localhost:3000"])
    monkeypatch.setattr(settings, "VOICE_WS_IDLE_TIMEOUT_SECONDS", 1)
    monkeypatch.setattr(settings, "VOICE_WS_MAX_DURATION_SECONDS", 5)

    owner_id, owner_token, biz_id = await _create_owner_business(async_client)
    sid1: Optional[uuid.UUID] = None
    sid2: Optional[uuid.UUID] = None
    try:
        r1 = await async_client.post(
            "/api/v1/voice/session",
            headers={"Authorization": f"Bearer {owner_token}"},
        )
        assert r1.status_code == 201
        d1 = r1.json()
        sid1 = uuid.UUID(d1["session_id"])

        async with _AsgiWebSocketHarness(
            query_string=f"token={d1['ws_token']}",
            headers=[(b"origin", b"http://localhost:3000")],
        ) as ws1:
            assert (await ws1.receive_event())["data"]["type"] == "session_started"
            idle_err = await ws1.receive_event(timeout=3.0)
            assert idle_err["data"]["code"] == "session_idle_timeout"
            end_ev = await ws1.receive_event(timeout=3.0)
            assert end_ev["data"]["type"] == "session_ended"
            assert end_ev["data"]["reason"] == "idle_timeout"

        assert await voice_session_store.count_active_sessions(biz_id) == 0

        # Max duration guard
        monkeypatch.setattr(settings, "VOICE_WS_IDLE_TIMEOUT_SECONDS", 5)
        monkeypatch.setattr(settings, "VOICE_WS_MAX_DURATION_SECONDS", 1)
        r2 = await async_client.post(
            "/api/v1/voice/session",
            headers={"Authorization": f"Bearer {owner_token}"},
        )
        assert r2.status_code == 201
        d2 = r2.json()
        sid2 = uuid.UUID(d2["session_id"])

        async with _AsgiWebSocketHarness(
            query_string=f"token={d2['ws_token']}",
            headers=[(b"origin", b"http://localhost:3000")],
        ) as ws2:
            assert (await ws2.receive_event())["data"]["type"] == "session_started"
            dur_err = await ws2.receive_event(timeout=3.0)
            assert dur_err["data"]["code"] == "session_max_duration"
            end_ev2 = await ws2.receive_event(timeout=3.0)
            assert end_ev2["data"]["type"] == "session_ended"
            assert end_ev2["data"]["reason"] == "max_duration_exceeded"

        assert await voice_session_store.count_active_sessions(biz_id) == 0
    finally:
        for sid in (sid1, sid2):
            if sid is not None:
                await voice_session_store.release_session(business_id=biz_id, session_id=sid)
        await _cleanup([biz_id], [owner_id])


@pytest.mark.asyncio
async def test_voice_websocket_stage5_unmocked_orchestrator_en_ur_mixed_tools(
    async_client: AsyncClient,
    monkeypatch,
):
    """Stage 5 E2E: unmocked AIOrchestrator + real DB tools across EN FAQ, Roman Urdu Lead, and Urdu Booking."""
    monkeypatch.setattr(settings, "VOICE_WS_TOKEN_SECRET", SecretStr(TEST_VOICE_SECRET))
    monkeypatch.setattr(settings, "CORS_ORIGINS", ["http://localhost:3000"])
    monkeypatch.setattr(settings, "STT_PROVIDER", "mock")
    monkeypatch.setattr(settings, "TTS_PROVIDER", "mock")

    tomorrow = (datetime.now(ZoneInfo("Asia/Karachi")).date() + timedelta(days=1)).isoformat()
    mock_llm = MockLLMProvider()
    # Turn 1 (English FAQ -> VoiceAgent)
    mock_llm.add_response("**Our clinic** is open Monday through Saturday from 9 AM to 6 PM.")
    # Turn 2 (Roman Urdu Lead -> LeadAgent -> real create_lead tool -> spoken follow-up)
    mock_llm.add_tool_call_response(
        "create_lead",
        {
            "name": "Ali Khan",
            "contact": "+923001234567",
            "need": "Dental scaling package pricing",
            "asked_pricing_or_quote": True,
        },
    )
    mock_llm.add_response(
        "Shukriya Ali sahab! Aapki request note kar li hai aur hamari team jald rabta karegi."
    )
    # Turn 3 (Urdu Booking -> BookingAgent -> real check_appointment_availability tool -> spoken follow-up)
    mock_llm.add_tool_call_response(
        "check_appointment_availability",
        {"date": tomorrow, "duration_minutes": 30},
    )
    mock_llm.add_response(
        "کل صبح دس بجے کا وقت دستیاب ہے۔ تصدیق کے لیے براہ کرم اپنا نام اور فون نمبر بتائیں۔"
    )

    real_orchestrator = AIOrchestrator(llm_provider=mock_llm)
    monkeypatch.setattr(voice_service, "orchestrator", real_orchestrator)

    owner_id, owner_token, biz_id = await _create_owner_business(async_client)
    async with async_session_factory() as db:
        await agent_config_repository.update(
            db,
            business_id=biz_id,
            voice_enabled=True,
            lead_enabled=True,
            greeting="Assalam-o-Alaikum! Welcome to **Star Dental Clinic**.",
            voice_id="voice_stage5_e2e",
        )
        await db.commit()

    sid: Optional[uuid.UUID] = None
    try:
        resp = await async_client.post(
            "/api/v1/voice/session",
            headers={"Authorization": f"Bearer {owner_token}"},
        )
        assert resp.status_code == 201, resp.text
        data = resp.json()
        sid = uuid.UUID(data["session_id"])
        cid = uuid.UUID(data["conversation_id"])

        async with _AsgiWebSocketHarness(
            query_string=f"token={data['ws_token']}",
            headers=[(b"origin", b"http://localhost:3000")],
        ) as ws:
            started = await ws.receive_event()
            assert started["data"]["type"] == "session_started"

            # Greeting emits Markdown-free spoken text + WAV audio
            await ws.send_json({"type": "start", "language": "en"})
            g_text = await ws.receive_event()
            assert g_text["data"]["type"] == "assistant_text"
            assert g_text["data"]["is_greeting"] is True
            assert "**" not in g_text["data"]["text"]
            assert (await ws.receive_event())["data"]["type"] == "audio_start"
            assert (await ws.receive_event())["bytes"][:4] == b"RIFF"
            assert (await ws.receive_event())["data"]["type"] == "audio_end"

            # Turn 1: English FAQ (Option A -> VoiceAgent + spoken formatting + content_type forwarding)
            await ws.send_bytes(b"\x10\x20\x30\x40")
            await ws.send_json(
                {
                    "type": "utterance_end",
                    "language": "en",
                    "content_type": "audio/webm;codecs=opus",
                    "simulated_transcript": "What are your clinic opening hours?",
                }
            )
            tr1 = await ws.receive_event()
            assert tr1["data"]["type"] == "transcript"
            assert tr1["data"]["language"] == "en"
            asst1 = await ws.receive_event()
            assert asst1["data"]["type"] == "assistant_text"
            assert asst1["data"]["agent"] == "voice"
            assert asst1["data"]["intent"] == "faq"
            assert "**" not in asst1["data"]["text"]
            assert (await ws.receive_event())["data"]["type"] == "audio_start"
            assert (await ws.receive_event())["bytes"][:4] == b"RIFF"
            assert (await ws.receive_event())["data"]["type"] == "audio_end"

            # Turn 2: Roman Urdu Lead capture (Option A -> LeadAgent -> real PostgreSQL create_lead)
            await ws.send_bytes(b"\x11\x22\x33\x44")
            await ws.send_json(
                {
                    "type": "utterance_end",
                    "language": "mixed",
                    "simulated_transcript": (
                        "Mujhe dental scaling package ki price chahiye, mera naam Ali Khan hai aur phone 03001234567"
                    ),
                }
            )
            tr2 = await ws.receive_event()
            assert tr2["data"]["type"] == "transcript"
            asst2 = await ws.receive_event()
            assert asst2["data"]["type"] == "assistant_text"
            assert asst2["data"]["agent"] == "lead"
            assert asst2["data"]["intent"] == "lead"
            assert "Shukriya" in asst2["data"]["text"]
            assert (await ws.receive_event())["data"]["type"] == "audio_start"
            assert (await ws.receive_event())["bytes"][:4] == b"RIFF"
            assert (await ws.receive_event())["data"]["type"] == "audio_end"

            # Turn 3: Urdu Booking availability (Option A -> BookingAgent + STRICT NO-MARKDOWN RULE)
            await ws.send_bytes(b"\x55\x66\x77\x88")
            await ws.send_json(
                {
                    "type": "utterance_end",
                    "language": "ur",
                    "simulated_transcript": "مجھے کل کے لیے اپائنٹمنٹ بک کرنی ہے",
                }
            )
            tr3 = await ws.receive_event()
            assert tr3["data"]["type"] == "transcript"
            assert tr3["data"]["language"] == "ur"
            asst3 = await ws.receive_event()
            assert asst3["data"]["type"] == "assistant_text"
            assert asst3["data"]["agent"] == "booking"
            assert asst3["data"]["intent"] == "appointment"
            assert "دستیاب" in asst3["data"]["text"]
            assert (await ws.receive_event())["data"]["type"] == "audio_start"
            assert (await ws.receive_event())["bytes"][:4] == b"RIFF"
            assert (await ws.receive_event())["data"]["type"] == "audio_end"

            # Empty STT / silence turn triggers recoverable error without dropping session
            await ws.send_json({"type": "utterance_end", "simulated_transcript": "   "})
            stt_err = await ws.receive_event()
            assert stt_err["data"]["type"] == "error"
            assert stt_err["data"]["recoverable"] is True

            # Clean client stop
            await ws.send_json({"type": "stop"})
            end_ev = await ws.receive_event()
            assert end_ev["data"]["type"] == "session_ended"
            assert end_ev["data"]["reason"] == "stopped_by_client"

        # Verify VOICE_CHANNEL_OUTPUT_DIRECTIVES injected on every orchestrator turn (including Booking/Lead)
        assert len(mock_llm.calls) == 5
        for call in mock_llm.calls:
            sys_prompt = call["messages"][0].content
            assert "STRICT NO-MARKDOWN RULE" in sys_prompt

        # Verify PostgreSQL persistence for conversation, 7 messages, and real lead record
        assert await voice_session_store.count_active_sessions(biz_id) == 0
        async with async_session_factory() as db:
            conv = await conversation_repository.get_by_id(db, business_id=biz_id, conversation_id=cid)
            assert conv is not None
            assert conv.channel == ConversationChannel.VOICE.value
            assert conv.status == ConversationStatus.COMPLETED.value

            msgs = await message_repository.get_messages_for_conversation(
                db, business_id=biz_id, conversation_id=cid
            )
            assert len(msgs) == 7  # greeting + 3 user turns + 3 assistant replies

            lead_rows = (
                await db.execute(
                    select(Lead).where(Lead.business_id == biz_id, Lead.conversation_id == cid)
                )
            ).scalars().all()
            assert len(lead_rows) == 1
            assert lead_rows[0].name == "Ali Khan"
            assert lead_rows[0].source_channel == ConversationChannel.VOICE.value
    finally:
        if sid is not None:
            await voice_session_store.release_session(business_id=biz_id, session_id=sid)
        await _cleanup([biz_id], [owner_id])


@pytest.mark.asyncio
async def test_voice_websocket_auto_language_detection_persistence_and_switching(
    async_client: AsyncClient,
    monkeypatch,
):
    """Verify Auto mode detects Roman Urdu, Urdu, English, persists across short turns, and switches cleanly."""
    from app.providers.stt.base import STTConfig, STTProvider, STTTranscriptEvent
    from app.providers.tts.base import TTSAudioResult, TTSProvider, TTSRequest

    monkeypatch.setattr(settings, "VOICE_WS_TOKEN_SECRET", SecretStr(TEST_VOICE_SECRET))
    monkeypatch.setattr(settings, "CORS_ORIGINS", ["http://localhost:3000"])
    monkeypatch.setattr(settings, "STT_PROVIDER", "deepgram")
    monkeypatch.setattr(settings, "TTS_PROVIDER", "elevenlabs")

    stt_calls: List[Optional[str]] = []
    tts_calls: List[Optional[str]] = []

    scripted_stt = [
        # Turn 1: Deepgram returns Roman Urdu text tagged 'en' -> backend MUST detect 'mixed'
        STTTranscriptEvent(
            text="Mujhe 11th class ki mathematics ki kitab chahiye",
            is_final=True,
            language="en",
            confidence=0.95,
            is_speech_final=True,
            provider="deepgram",
        ),
        # Turn 2: Neutral short ack ('Okay') -> backend maintains 'mixed'
        STTTranscriptEvent(
            text="Okay",
            is_final=True,
            language="en",
            confidence=0.92,
            is_speech_final=True,
            provider="deepgram",
        ),
        # Turn 3: Customer switches to Urdu script -> backend emits 'ur', updates session, next STT gets 'ur'
        STTTranscriptEvent(
            text="آپ کی دکان کا پتہ کیا ہے؟",
            is_final=True,
            language="ur",
            confidence=0.96,
            is_speech_final=True,
            provider="deepgram",
        ),
        # Turn 4: Follow-up in Urdu (should receive STT language_hint='ur')
        STTTranscriptEvent(
            text="شکریہ، ہفتہ کو کب کھلتے ہیں؟",
            is_final=True,
            language="ur",
            confidence=0.97,
            is_speech_final=True,
            provider="deepgram",
        ),
        # Turn 5: Clear English sentence switches session to 'en'
        STTTranscriptEvent(
            text="What are your delivery charges for Karachi?",
            is_final=True,
            language="en",
            confidence=0.98,
            is_speech_final=True,
            provider="deepgram",
        ),
    ]

    class _ScriptedSTT(STTProvider):
        provider_name = "deepgram"

        async def open_session(self, config: STTConfig):
            raise NotImplementedError

        async def transcribe_audio(self, audio: bytes, config: STTConfig) -> STTTranscriptEvent:
            stt_calls.append(config.language_hint)
            return scripted_stt.pop(0)

    class _RecordingTTS(TTSProvider):
        provider_name = "elevenlabs"

        async def synthesize(self, request: TTSRequest) -> TTSAudioResult:
            tts_calls.append(request.language)
            return TTSAudioResult(
                audio_bytes=b"ID3_MOCK_MP3",
                content_type="audio/mpeg",
                voice_id=request.voice_id or "EXAVITQu4vr4xnSDxMaL",
                provider="elevenlabs",
            )

        async def stream_synthesize(self, request: TTSRequest):
            yield b"ID3_MOCK_MP3"

    mock_llm = MockLLMProvider()
    mock_llm.add_response("Ji zaroor, 11th class ki mathematics book 850 rupay ki hai.")
    mock_llm.add_response("Bilkul, kya main aur koi madad kar sakta hoon?")
    mock_llm.add_response("ہماری دکان اردو بازار لاہور میں واقع ہے۔")
    mock_llm.add_response("ہفتہ کو ہم صبح نو بجے سے شام چھ بجے تک کھلتے ہیں۔")
    mock_llm.add_response("Delivery charges for Karachi are 250 PKR.")

    monkeypatch.setattr(voice_service, "orchestrator", AIOrchestrator(llm_provider=mock_llm))
    monkeypatch.setattr(voice_service, "stt_provider_factory", lambda _s: _ScriptedSTT())
    monkeypatch.setattr(voice_service, "tts_provider_factory", lambda _s: _RecordingTTS())

    owner_id, owner_token, biz_id = await _create_owner_business(async_client)
    sid: Optional[uuid.UUID] = None
    try:
        resp = await async_client.post(
            "/api/v1/voice/session",
            json={"language": "auto"},
            headers={"Authorization": f"Bearer {owner_token}"},
        )
        assert resp.status_code == 201, resp.text
        data = resp.json()
        sid = uuid.UUID(data["session_id"])
        cid = uuid.UUID(data["conversation_id"])

        async with _AsgiWebSocketHarness(
            query_string=f"token={data['ws_token']}",
            headers=[(b"origin", b"http://localhost:3000")],
        ) as ws:
            assert (await ws.receive_event())["data"]["type"] == "session_started"
            await ws.send_json({"type": "start", "language": "auto"})
            assert (await ws.receive_event())["data"]["type"] == "assistant_text"  # greeting
            assert (await ws.receive_event())["data"]["type"] == "audio_start"
            assert (await ws.receive_event())["kind"] == "bytes"
            assert (await ws.receive_event())["data"]["type"] == "audio_end"

            expected_langs = ["mixed", "mixed", "ur", "ur", "en"]
            for expected in expected_langs:
                await ws.send_bytes(b"\x10\x20\x30\x40")
                await ws.send_json({"type": "utterance_end", "language": "auto"})
                tr = await ws.receive_event()
                assert tr["data"]["type"] == "transcript"
                assert tr["data"]["language"] == expected
                asst = await ws.receive_event()
                assert asst["data"]["type"] == "assistant_text"
                assert asst["data"]["language"] == expected
                assert (await ws.receive_event())["data"]["type"] == "audio_start"
                assert (await ws.receive_event())["kind"] == "bytes"
                assert (await ws.receive_event())["data"]["type"] == "audio_end"

            await ws.send_json({"type": "stop"})
            assert (await ws.receive_event())["data"]["type"] == "session_ended"

        # Every Auto turn starts with language_hint=None (auto-detect) so Urdu -> English switching works cleanly
        assert stt_calls == [None, None, None, None, None]
        assert tts_calls == ["en", "mixed", "mixed", "ur", "ur", "en"]

        # Verify AIOrchestrator prompts used Roman Urdu / Urdu / English matching each turn
        assert "Roman Urdu" in mock_llm.calls[0]["messages"][0].content
        assert "Roman Urdu" in mock_llm.calls[1]["messages"][0].content
        assert "اردو رسم الخط" in mock_llm.calls[2]["messages"][0].content
        assert "اردو رسم الخط" in mock_llm.calls[3]["messages"][0].content
        assert "professional English" in mock_llm.calls[4]["messages"][0].content

        async with async_session_factory() as db:
            conv = await conversation_repository.get_by_id(db, business_id=biz_id, conversation_id=cid)
            assert conv is not None
            assert conv.language == "en"  # Reflects final switched language
    finally:
        monkeypatch.setattr(voice_service, "orchestrator", None)
        monkeypatch.setattr(voice_service, "stt_provider_factory", None)
        monkeypatch.setattr(voice_service, "tts_provider_factory", None)
        if sid is not None:
            await voice_session_store.release_session(business_id=biz_id, session_id=sid)
        await _cleanup([biz_id], [owner_id])


@pytest.mark.asyncio
async def test_voice_websocket_devanagari_urdu_fallback_and_explicit_modes(
    async_client: AsyncClient,
    monkeypatch,
):
    """Verify Auto Devanagari fallback -> Nova-3 Urdu, explicit 'ur'/'mixed', and reset back to 'auto'."""
    from app.orchestrator.language import contains_devanagari
    from app.providers.stt.base import STTConfig, STTProvider, STTTranscriptEvent
    from app.providers.tts.base import TTSAudioResult, TTSProvider, TTSRequest

    monkeypatch.setattr(settings, "VOICE_WS_TOKEN_SECRET", SecretStr(TEST_VOICE_SECRET))
    monkeypatch.setattr(settings, "CORS_ORIGINS", ["http://localhost:3000"])
    monkeypatch.setattr(settings, "STT_PROVIDER", "deepgram")
    monkeypatch.setattr(settings, "TTS_PROVIDER", "elevenlabs")

    stt_hints: List[Optional[str]] = []
    tts_langs: List[Optional[str]] = []

    class _FallbackAndExplicitSTT(STTProvider):
        provider_name = "deepgram"

        def __init__(self) -> None:
            self.turn_idx = 0

        async def open_session(self, config: STTConfig):
            raise NotImplementedError

        async def transcribe_audio(self, audio: bytes, config: STTConfig) -> STTTranscriptEvent:
            stt_hints.append(config.language_hint)
            if config.language_hint is None and self.turn_idx == 0:
                # Turn 1 Auto pass 1 returns Devanagari -> triggers immediate 'ur' retry on same audio
                return STTTranscriptEvent(
                    text="मुझे ज्ञान नहीं दिमाग कि math की book की price बताओ.",
                    is_final=True,
                    language="hi",
                    confidence=0.80,
                    is_speech_final=True,
                    provider="deepgram",
                )
            if config.language_hint == "ur" and self.turn_idx == 0:
                self.turn_idx += 1
                return STTTranscriptEvent(
                    text="مجھے گیارہویں کلاس کی math کی book کی price بتاؤ",
                    is_final=True,
                    language="ur",
                    confidence=0.95,
                    is_speech_final=True,
                    provider="deepgram",
                )
            if self.turn_idx == 1:
                # Turn 2 Explicit Roman Urdu ('mixed')
                self.turn_idx += 1
                return STTTranscriptEvent(
                    text="Acha thank you, aur physics ki kitab?",
                    is_final=True,
                    language="en",
                    confidence=0.94,
                    is_speech_final=True,
                    provider="deepgram",
                )
            if self.turn_idx == 2:
                # Turn 3 Explicit Urdu ('ur')
                self.turn_idx += 1
                return STTTranscriptEvent(
                    text="کیا آپ ہفتہ کو کھلتے ہیں؟",
                    is_final=True,
                    language="ur",
                    confidence=0.97,
                    is_speech_final=True,
                    provider="deepgram",
                )
            # Turn 4 switched back to 'auto' -> English
            return STTTranscriptEvent(
                text="Great, what are your Sunday hours?",
                is_final=True,
                language="en",
                confidence=0.98,
                is_speech_final=True,
                provider="deepgram",
            )

    class _RecordingTTS(TTSProvider):
        provider_name = "elevenlabs"

        async def synthesize(self, request: TTSRequest) -> TTSAudioResult:
            tts_langs.append(request.language)
            return TTSAudioResult(
                audio_bytes=b"ID3_MOCK_MP3",
                content_type="audio/mpeg",
                voice_id=request.voice_id or "EXAVITQu4vr4xnSDxMaL",
                provider="elevenlabs",
            )

        async def stream_synthesize(self, request: TTSRequest):
            yield b"ID3_MOCK_MP3"

    mock_llm = MockLLMProvider()
    mock_llm.add_response("گیارہویں کلاس کی Mathematics کی کتاب 850 روپے کی ہے۔")
    mock_llm.add_response("Ji zaroor, physics ki kitab 900 rupay ki hai.")
    mock_llm.add_response("جی ہاں، ہم ہفتہ کو صبح نو بجے سے شام چھ بجے تک کھلتے ہیں۔")
    mock_llm.add_response("We are closed on Sundays.")

    stt_provider = _FallbackAndExplicitSTT()
    monkeypatch.setattr(voice_service, "orchestrator", AIOrchestrator(llm_provider=mock_llm))
    monkeypatch.setattr(voice_service, "stt_provider_factory", lambda _s: stt_provider)
    monkeypatch.setattr(voice_service, "tts_provider_factory", lambda _s: _RecordingTTS())

    owner_id, owner_token, biz_id = await _create_owner_business(async_client)
    sid: Optional[uuid.UUID] = None
    try:
        resp = await async_client.post(
            "/api/v1/voice/session",
            json={"language": "auto"},
            headers={"Authorization": f"Bearer {owner_token}"},
        )
        assert resp.status_code == 201, resp.text
        data = resp.json()
        sid = uuid.UUID(data["session_id"])

        async with _AsgiWebSocketHarness(
            query_string=f"token={data['ws_token']}",
            headers=[(b"origin", b"http://localhost:3000")],
        ) as ws:
            assert (await ws.receive_event())["data"]["type"] == "session_started"
            await ws.send_json({"type": "start", "language": "auto"})
            assert (await ws.receive_event())["data"]["type"] == "assistant_text"  # greeting
            assert (await ws.receive_event())["data"]["type"] == "audio_start"
            assert (await ws.receive_event())["kind"] == "bytes"
            assert (await ws.receive_event())["data"]["type"] == "audio_end"

            turns = [
                ("auto", "ur"),
                ("mixed", "mixed"),
                ("ur", "ur"),
                ("auto", "en"),
            ]
            for req_lang, expected_lang in turns:
                await ws.send_bytes(b"\x1a\x45\xdf\xa3")
                await ws.send_json({"type": "utterance_end", "language": req_lang})
                tr = await ws.receive_event()
                assert tr["data"]["type"] == "transcript"
                assert tr["data"]["language"] == expected_lang
                assert not contains_devanagari(tr["data"]["text"])
                asst = await ws.receive_event()
                assert asst["data"]["type"] == "assistant_text"
                assert asst["data"]["language"] == expected_lang
                assert (await ws.receive_event())["data"]["type"] == "audio_start"
                assert (await ws.receive_event())["kind"] == "bytes"
                assert (await ws.receive_event())["data"]["type"] == "audio_end"

            await ws.send_json({"type": "stop"})
            assert (await ws.receive_event())["data"]["type"] == "session_ended"

        # Turn 1 auto (None) -> Devanagari triggered retry ('ur'), Turn 2 mixed (None), Turn 3 ur ('ur'), Turn 4 auto reset (None)
        assert stt_hints == [None, "ur", None, "ur", None]
        assert tts_langs == ["en", "ur", "mixed", "ur", "en"]
    finally:
        monkeypatch.setattr(voice_service, "orchestrator", None)
        monkeypatch.setattr(voice_service, "stt_provider_factory", None)
        monkeypatch.setattr(voice_service, "tts_provider_factory", None)
        if sid is not None:
            await voice_session_store.release_session(business_id=biz_id, session_id=sid)
        await _cleanup([biz_id], [owner_id])


@pytest.mark.asyncio
async def test_voice_websocket_urdu_tts_delivery_tts_failure_and_auto_empty_retry(
    async_client: AsyncClient,
    monkeypatch,
):
    """Verify real ElevenLabs Urdu model upgrade, TTS error text preservation, and Auto empty/switching."""
    import httpx
    from app.providers.stt.base import STTConfig, STTProvider, STTTranscriptEvent
    from app.providers.tts.elevenlabs_provider import ElevenLabsTTSProvider

    monkeypatch.setattr(settings, "VOICE_WS_TOKEN_SECRET", SecretStr(TEST_VOICE_SECRET))
    monkeypatch.setattr(settings, "CORS_ORIGINS", ["http://localhost:3000"])
    monkeypatch.setattr(settings, "STT_PROVIDER", "deepgram")
    monkeypatch.setattr(settings, "TTS_PROVIDER", "elevenlabs")

    stt_hints: List[Optional[str]] = []
    tts_requests: List[Dict[str, Any]] = []
    fail_tts_on_call: Dict[str, bool] = {"fail": False}

    class _AutoAndExplicitSTT(STTProvider):
        provider_name = "deepgram"

        def __init__(self) -> None:
            self.step = 0

        async def open_session(self, config: STTConfig):
            raise NotImplementedError

        async def transcribe_audio(self, audio: bytes, config: STTConfig) -> STTTranscriptEvent:
            stt_hints.append(config.language_hint)
            if self.step == 0 and config.language_hint is None:
                # Auto Urdu turn where Pass 1 returns empty -> triggers Nova-3 Urdu retry
                return STTTranscriptEvent(
                    text="",
                    is_final=True,
                    language=None,
                    confidence=0.0,
                    is_speech_final=True,
                    provider="deepgram",
                )
            if self.step == 0 and config.language_hint == "ur":
                self.step += 1
                return STTTranscriptEvent(
                    text="مجھے گیارہویں کلاس کی کتاب چاہیے",
                    is_final=True,
                    language="ur",
                    confidence=0.95,
                    is_speech_final=True,
                    provider="deepgram",
                )
            if self.step == 1:
                # Auto English turn immediately after Urdu (must use None, not sticky 'ur')
                self.step += 1
                return STTTranscriptEvent(
                    text="Do you have chemistry books in stock?",
                    is_final=True,
                    language="en",
                    confidence=0.98,
                    is_speech_final=True,
                    provider="deepgram",
                )
            if self.step == 2:
                # Explicit Urdu turn triggering ElevenLabs TTS failure while keeping Urdu text
                self.step += 1
                return STTTranscriptEvent(
                    text="قیمت بتائیں",
                    is_final=True,
                    language="ur",
                    confidence=0.96,
                    is_speech_final=True,
                    provider="deepgram",
                )
            # Final turn returns empty on both Pass 1 and retry -> empty_transcript error event
            return STTTranscriptEvent(
                text="",
                is_final=True,
                language=None,
                confidence=0.0,
                is_speech_final=True,
                provider="deepgram",
            )

    def _elevenlabs_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        tts_requests.append(body)
        if fail_tts_on_call["fail"]:
            return httpx.Response(402, json={"detail": {"status": "quota_exceeded"}})
        return httpx.Response(
            200,
            headers={"Content-Type": "audio/mpeg"},
            content=b"ID3_URDU_V3_AUDIO",
        )

    el_provider = ElevenLabsTTSProvider(
        api_key="sk_test_secret_123",
        model_id="eleven_multilingual_v2",
        default_voice_id="EXAVITQu4vr4xnSDxMaL",
        transport=httpx.MockTransport(_elevenlabs_handler),
    )

    mock_llm = MockLLMProvider()
    mock_llm.add_response("جی ہاں، گیارہویں کلاس کی کتاب دستیاب ہے۔")
    mock_llm.add_response("Yes, chemistry books are in stock.")
    mock_llm.add_response("اس کتاب کی قیمت آٹھ سو پچاس روپے ہے۔")

    stt_instance = _AutoAndExplicitSTT()
    monkeypatch.setattr(voice_service, "orchestrator", AIOrchestrator(llm_provider=mock_llm))
    monkeypatch.setattr(voice_service, "stt_provider_factory", lambda _s: stt_instance)
    monkeypatch.setattr(voice_service, "tts_provider_factory", lambda _s: el_provider)

    owner_id, owner_token, biz_id = await _create_owner_business(async_client)
    sid: Optional[uuid.UUID] = None
    try:
        resp = await async_client.post(
            "/api/v1/voice/session",
            json={"language": "auto"},
            headers={"Authorization": f"Bearer {owner_token}"},
        )
        assert resp.status_code == 201, resp.text
        data = resp.json()
        sid = uuid.UUID(data["session_id"])

        async with _AsgiWebSocketHarness(
            query_string=f"token={data['ws_token']}",
            headers=[(b"origin", b"http://localhost:3000")],
        ) as ws:
            assert (await ws.receive_event())["data"]["type"] == "session_started"
            await ws.send_json({"type": "start", "language": "auto"})
            assert (await ws.receive_event())["data"]["type"] == "assistant_text"
            assert (await ws.receive_event())["data"]["type"] == "audio_start"
            assert (await ws.receive_event())["kind"] == "bytes"
            assert (await ws.receive_event())["data"]["type"] == "audio_end"

            # Turn 1: Auto empty Pass 1 -> Urdu retry -> Urdu response + eleven_v3 audio
            await ws.send_bytes(b"\x1a\x45\xdf\xa3")
            await ws.send_json({"type": "utterance_end", "language": "auto"})
            tr1 = await ws.receive_event()
            assert tr1["data"]["language"] == "ur"
            assert tr1["data"]["text"] == "مجھے گیارہویں کلاس کی کتاب چاہیے"
            asst1 = await ws.receive_event()
            assert asst1["data"]["language"] == "ur"
            a_start = await ws.receive_event()
            assert a_start["data"]["content_type"] == "audio/mpeg"
            a_bytes = await ws.receive_event()
            assert a_bytes["bytes"] == b"ID3_URDU_V3_AUDIO"
            assert (await ws.receive_event())["data"]["type"] == "audio_end"

            # Turn 2: Auto English after Urdu
            await ws.send_bytes(b"\x1a\x45\xdf\xa3")
            await ws.send_json({"type": "utterance_end", "language": "auto"})
            tr2 = await ws.receive_event()
            assert tr2["data"]["language"] == "en"
            asst2 = await ws.receive_event()
            assert asst2["data"]["language"] == "en"
            assert (await ws.receive_event())["data"]["type"] == "audio_start"
            assert (await ws.receive_event())["kind"] == "bytes"
            assert (await ws.receive_event())["data"]["type"] == "audio_end"

            # Turn 3: Explicit Urdu with TTS failure preserves assistant Urdu text & emits recoverable error
            fail_tts_on_call["fail"] = True
            await ws.send_bytes(b"\x1a\x45\xdf\xa3")
            await ws.send_json({"type": "utterance_end", "language": "ur"})
            tr3 = await ws.receive_event()
            assert tr3["data"]["language"] == "ur"
            asst3 = await ws.receive_event()
            assert asst3["data"]["type"] == "assistant_text"
            assert asst3["data"]["text"] == "اس کتاب کی قیمت آٹھ سو پچاس روپے ہے۔"
            err3 = await ws.receive_event()
            assert err3["data"]["type"] == "error"
            assert err3["data"]["code"] == "tts_unavailable"
            assert err3["data"]["recoverable"] is True

            # Turn 4: Auto empty Pass 1 + empty retry emits recoverable empty_transcript error
            await ws.send_bytes(b"\x1a\x45\xdf\xa3")
            await ws.send_json({"type": "utterance_end", "language": "auto"})
            err4 = await ws.receive_event()
            assert err4["data"]["type"] == "error"
            assert err4["data"]["code"] == "empty_transcript"
            assert err4["data"]["recoverable"] is True

            await ws.send_json({"type": "stop"})
            assert (await ws.receive_event())["data"]["type"] == "session_ended"

        # Greeting=en (v2), Turn1=ur (upgraded to eleven_v3!), Turn2=en (v2), Turn3=ur (upgraded to eleven_v3!)
        assert tts_requests[0]["model_id"] == "eleven_multilingual_v2"
        assert tts_requests[1]["model_id"] == "eleven_v3"
        assert tts_requests[1]["language_code"] == "ur"
        assert tts_requests[2]["model_id"] == "eleven_multilingual_v2"
        assert tts_requests[3]["model_id"] == "eleven_v3"
        assert tts_requests[3]["language_code"] == "ur"
        # Turn1=[None, ur], Turn2=[None], Turn3=[ur], Turn4=[None, ur]
        assert stt_hints == [None, "ur", None, "ur", None, "ur"]
    finally:
        monkeypatch.setattr(voice_service, "orchestrator", None)
        monkeypatch.setattr(voice_service, "stt_provider_factory", None)
        monkeypatch.setattr(voice_service, "tts_provider_factory", None)
        if sid is not None:
            await voice_session_store.release_session(business_id=biz_id, session_id=sid)
        await _cleanup([biz_id], [owner_id])
