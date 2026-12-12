"""Focused tests for Phase 12 Stage 2: Voice Service, Session Store, and Option A Orchestrator Routing."""

from datetime import datetime, timedelta, timezone
import uuid
from zoneinfo import ZoneInfo

from pydantic import SecretStr
import pytest

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.core.exceptions import VoiceDisabledError
from app.core.voice_security import (
    VoiceOriginError,
    VoiceTokenExpiredError,
    VoiceTokenInvalidSignatureError,
    format_spoken_response,
    generate_voice_ws_token,
    validate_voice_ws_origin,
    verify_voice_ws_token,
)
from app.models.agent_config import AgentConfig as AgentConfigModel
from app.models.business import WEEKDAY_KEYS, default_operating_hours
from app.models.business_member import BusinessMember, MemberRole
from app.models.conversation import ConversationChannel, ConversationStatus
from app.models.message import MessageRole
from app.models.user import User
from app.orchestrator.prompts import build_system_prompt
from app.orchestrator.routing import resolve_agent, select_agent
from app.orchestrator.schemas import (
    AgentConfig,
    AgentTurnOutput,
    AgentType,
    ChannelType,
    IntentType,
    LanguageCode,
)
from app.orchestrator.service import AIOrchestrator
from app.providers.stt import MockSTTProvider, STTConfig
from app.providers.tts import MockTTSProvider
from app.repositories import (
    agent_config_repository,
    business_repository,
    conversation_repository,
    message_repository,
)
from app.services.voice_service import (
    VoiceConcurrencyError,
    VoiceService,
    VoiceSessionAuthError,
    resolve_voice_turn_language,
)
from app.services.voice_session_store import VoiceSessionStore

settings = get_settings()
TEST_VOICE_SECRET = "test_voice_ws_signing_secret_minimum_32_chars_012345"


async def _create_owner_and_business(
    *,
    voice_enabled: bool = True,
    lead_enabled: bool = True,
    greeting: str | None = None,
    voice_id: str | None = "custom_voice_01",
    language_priority: list[str] | None = None,
) -> tuple[uuid.UUID, uuid.UUID]:
    async with async_session_factory() as db:
        user = User(
            email=f"voice_svc_{uuid.uuid4().hex[:10]}@example.com",
            password_hash="hashed_test_password",
            full_name="Voice Owner",
            is_active=True,
        )
        db.add(user)
        await db.flush()

        biz = await business_repository.create_business(
            db,
            name="Voice Test Clinic",
            slug=f"voice-clinic-{uuid.uuid4().hex[:8]}",
        )
        db.add(
            BusinessMember(
                business_id=biz.id,
                user_id=user.id,
                role=MemberRole.OWNER.value,
            )
        )
        hours = default_operating_hours()
        for day_key in WEEKDAY_KEYS:
            hours[day_key] = {"is_open": True, "intervals": [{"open": "09:00", "close": "18:00"}]}
        biz.operating_hours = hours
        biz.timezone = "Asia/Karachi"

        await agent_config_repository.create_default(db, business_id=biz.id)
        await agent_config_repository.update(
            db,
            business_id=biz.id,
            voice_enabled=voice_enabled,
            lead_enabled=lead_enabled,
            greeting=greeting,
            voice_id=voice_id,
            language_priority=language_priority or ["en", "ur"],
        )
        await db.commit()
        return user.id, biz.id


async def _cleanup_user_and_biz(user_id: uuid.UUID, business_id: uuid.UUID) -> None:
    async with async_session_factory() as db:
        biz = await business_repository.get_by_id(db, business_id)
        if biz is not None:
            await db.delete(biz)
        u = await db.get(User, user_id)
        if u is not None:
            await db.delete(u)
        await db.commit()


def test_option_a_voice_routing_preserves_faq_lead_and_booking():
    cfg_all = AgentConfig(voice_enabled=True, lead_enabled=True)
    assert select_agent(IntentType.FAQ, ChannelType.VOICE, cfg_all) == AgentType.VOICE
    assert select_agent(IntentType.GENERAL, ChannelType.VOICE, cfg_all) == AgentType.VOICE
    assert select_agent(IntentType.UNKNOWN, ChannelType.VOICE, cfg_all) == AgentType.VOICE
    assert select_agent(IntentType.LEAD, ChannelType.VOICE, cfg_all) == AgentType.LEAD
    assert select_agent(IntentType.APPOINTMENT, ChannelType.VOICE, cfg_all) == AgentType.BOOKING

    cfg_no_lead = AgentConfig(voice_enabled=True, lead_enabled=False)
    assert select_agent(IntentType.LEAD, ChannelType.VOICE, cfg_no_lead) == AgentType.VOICE

    booking_prompt = build_system_prompt(
        business_name="Apex Clinic",
        channel=ChannelType.VOICE,
        language=LanguageCode.EN,
        agent_instructions="BOOKING AGENT DIRECTIVES",
    )
    assert "VOICE CHANNEL SPOKEN OUTPUT DIRECTIVES" in booking_prompt
    assert "STRICT NO-MARKDOWN RULE" in booking_prompt

    assert format_spoken_response("## **Clinic Hours**\n- Mon-Fri: `9am - 5pm`") == "Clinic Hours Mon-Fri: 9am - 5pm"
    assert format_spoken_response("**جی بالکل**، ہم صبح 9 بجے کھلتے ہیں۔") == "جی بالکل، ہم صبح 9 بجے کھلتے ہیں۔"


def test_voice_ws_token_and_origin_validation(monkeypatch):
    monkeypatch.setattr(settings, "VOICE_WS_TOKEN_SECRET", SecretStr(TEST_VOICE_SECRET))
    sid, bid, uid, cid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    tok = generate_voice_ws_token(session_id=sid, business_id=bid, user_id=uid, conversation_id=cid)
    payload = verify_voice_ws_token(tok)
    assert payload.session_id == sid
    assert payload.business_id == bid
    assert payload.user_id == uid
    assert payload.conversation_id == cid

    tampered_tok = tok[:-1] + ("A" if tok[-1] != "A" else "B")
    with pytest.raises(VoiceTokenInvalidSignatureError):
        verify_voice_ws_token(tampered_tok)

    expired_tok = generate_voice_ws_token(
        session_id=sid,
        business_id=bid,
        user_id=uid,
        conversation_id=cid,
        expire_seconds=10,
        issued_at=datetime.now(timezone.utc) - timedelta(seconds=60),
    )
    with pytest.raises(VoiceTokenExpiredError):
        verify_voice_ws_token(expired_tok)

    assert validate_voice_ws_origin("http://localhost:3000", allowed_origins=["http://localhost:3000"]) == "http://localhost:3000"
    with pytest.raises(VoiceOriginError):
        validate_voice_ws_origin(None, allowed_origins=["http://localhost:3000"])
    with pytest.raises(VoiceOriginError):
        validate_voice_ws_origin("https://evil.example.com", allowed_origins=["http://localhost:3000"])


@pytest.mark.asyncio
async def test_voice_service_session_lifecycle_multilingual_turns_and_persistence(monkeypatch):
    monkeypatch.setattr(settings, "VOICE_WS_TOKEN_SECRET", SecretStr(TEST_VOICE_SECRET))
    monkeypatch.setattr(settings, "VOICE_WS_MAX_CONCURRENT_SESSIONS_PER_BUSINESS", 1)

    user_id, biz_id = await _create_owner_and_business(
        voice_enabled=True,
        lead_enabled=True,
        greeting="Welcome to **Apex Clinic**! How can I assist you?",
        voice_id="voice_sarah_pk",
    )

    store = VoiceSessionStore()
    svc = VoiceService(session_store=store)

    async def _fake_handle_turn(self, db, turn_input, **kwargs):
        assert turn_input.channel == ChannelType.VOICE
        if turn_input.language == LanguageCode.UR or "اوقات" in turn_input.message:
            return AgentTurnOutput(
                agent=AgentType.VOICE,
                intent=IntentType.FAQ,
                language=LanguageCode.UR,
                response="**ہمارا کلینک** صبح 9 بجے سے شام 6 بجے تک کھلا رہتا ہے۔",
            )
        if "book" in turn_input.message.lower():
            return AgentTurnOutput(
                agent=AgentType.BOOKING,
                intent=IntentType.APPOINTMENT,
                language=LanguageCode.EN,
                response="- Your appointment request for tomorrow at 10 AM is ready to confirm.",
            )
        return AgentTurnOutput(
            agent=AgentType.LEAD,
            intent=IntentType.LEAD,
            language=LanguageCode.MIXED,
            response="Ji zaroor, hamare basic package ki keemat 5000 PKR hai.",
        )

    monkeypatch.setattr(AIOrchestrator, "handle_turn", _fake_handle_turn)

    session_resp = None
    try:
        async with async_session_factory() as db:
            session_resp = await svc.create_voice_session(
                db, business_id=biz_id, user_id=user_id, requested_language="en"
            )
            assert session_resp.voice_enabled is True
            assert session_resp.stt_provider == "mock"
            assert session_resp.tts_provider == "mock"

            # Concurrency limit = 1 -> second active session rejected
            with pytest.raises(VoiceConcurrencyError):
                await svc.create_voice_session(db, business_id=biz_id, user_id=user_id)

        # Verify handshake succeeds once, then single-use JTI blocks replay
        verified = await svc.verify_and_consume_ws_handshake(ws_token=session_resp.ws_token)
        assert verified.token_payload.business_id == biz_id
        with pytest.raises(VoiceSessionAuthError):
            await svc.verify_and_consume_ws_handshake(ws_token=session_resp.ws_token)

        # Greeting synthesis strips markdown and emits playable WAV
        greeting_res = await svc.synthesize_greeting(
            business_id=biz_id,
            conversation_id=session_resp.conversation_id,
            greeting=verified.greeting,
            voice_id=verified.voice_id,
            language_priority=verified.language_priority,
            tts_provider=MockTTSProvider(),
        )
        assert "**" not in greeting_res.text
        assert greeting_res.tts_result is not None
        assert greeting_res.tts_result.audio_bytes[:4] == b"RIFF"

        # Turn 1: Urdu FAQ (STT -> Orchestrator -> Postgres -> TTS)
        ur_turn = await svc.process_voice_turn(
            business_id=biz_id,
            conversation_id=session_resp.conversation_id,
            audio_bytes=b"\x01\x02\x03\x04",
            stt_config=STTConfig(language_hint="ur", simulated_transcript="آپ کے اوقات کیا ہیں؟"),
            voice_id=verified.voice_id,
            stt_provider=MockSTTProvider(),
            tts_provider=MockTTSProvider(),
        )
        assert ur_turn.language == LanguageCode.UR
        assert ur_turn.agent == AgentType.VOICE
        assert "**" not in ur_turn.assistant_text
        assert ur_turn.tts_result is not None and ur_turn.tts_result.audio_bytes[:4] == b"RIFF"

        # Turn 2: Roman Urdu Lead pricing
        mixed_turn = await svc.process_voice_turn(
            business_id=biz_id,
            conversation_id=session_resp.conversation_id,
            audio_bytes=b"\x01\x02\x03\x04",
            stt_config=STTConfig(language_hint="mixed", simulated_transcript="Package price kya hai?"),
            voice_id=verified.voice_id,
            stt_provider=MockSTTProvider(),
            tts_provider=MockTTSProvider(),
        )
        assert mixed_turn.language == LanguageCode.MIXED
        assert mixed_turn.agent == AgentType.LEAD

        # Turn 3: English Booking
        book_turn = await svc.process_voice_turn(
            business_id=biz_id,
            conversation_id=session_resp.conversation_id,
            audio_bytes=b"\x01\x02\x03\x04",
            stt_config=STTConfig(language_hint="en", simulated_transcript="I want to book tomorrow"),
            voice_id=verified.voice_id,
            stt_provider=MockSTTProvider(),
            tts_provider=MockTTSProvider(),
        )
        assert book_turn.agent == AgentType.BOOKING
        assert not book_turn.assistant_text.startswith("-")

        # Complete session -> Conversation marked COMPLETED, Redis slot released
        await svc.complete_voice_session(
            session_id=session_resp.session_id,
            business_id=biz_id,
            conversation_id=session_resp.conversation_id,
            outcome="completed_by_user",
        )
        assert await store.get_session(session_resp.session_id) is None
        assert await store.count_active_sessions(biz_id) == 0

        async with async_session_factory() as db:
            conv = await conversation_repository.get_by_id(
                db, business_id=biz_id, conversation_id=session_resp.conversation_id
            )
            assert conv is not None
            assert conv.channel == ConversationChannel.VOICE.value
            assert conv.status == ConversationStatus.COMPLETED.value
            msgs = await message_repository.get_messages_for_conversation(
                db, business_id=biz_id, conversation_id=session_resp.conversation_id
            )
            assert len(msgs) == 7  # greeting + 3 user turns + 3 assistant replies
    finally:
        if session_resp is not None:
            await store.release_session(business_id=biz_id, session_id=session_resp.session_id)
        await _cleanup_user_and_biz(user_id, biz_id)


@pytest.mark.asyncio
async def test_voice_service_rejects_when_voice_disabled(monkeypatch):
    monkeypatch.setattr(settings, "VOICE_WS_TOKEN_SECRET", SecretStr(TEST_VOICE_SECRET))
    user_id, biz_id = await _create_owner_and_business(voice_enabled=False)
    svc = VoiceService()
    try:
        async with async_session_factory() as db:
            with pytest.raises(VoiceDisabledError):
                await svc.create_voice_session(db, business_id=biz_id, user_id=user_id)
    finally:
        await _cleanup_user_and_biz(user_id, biz_id)


def test_voice_language_resolution_urdu_roman_urdu_mixed_persistence_and_switching():
    priority = ["en", "ur"]

    # 1. Native Urdu script -> UR (even if STT returned empty or 'hi')
    assert (
        resolve_voice_turn_language(
            transcript_text="مجھے گیارہویں کلاس کی ریاضی کی کتاب چاہیے۔",
            stt_detected_language="ur",
            explicit_language=None,
            previous_language=None,
            language_priority=priority,
        )
        == LanguageCode.UR
    )

    # 2. Roman Urdu in Latin script MUST override Deepgram's false 'en' label -> MIXED
    for phrase in (
        "Mujhe 11th class ki mathematics book chahiye.",
        "Yeh math ki kitab kitne ki hai?",
        "Assalam o alaikum bhai price batao",
        "Kya aap ke pas physics ki kitaab mil jayegi?",
    ):
        assert (
            resolve_voice_turn_language(
                transcript_text=phrase,
                stt_detected_language="en",
                explicit_language=None,
                previous_language=None,
                language_priority=priority,
            )
            == LanguageCode.MIXED
        ), f"Failed Roman Urdu override for: {phrase}"

    # 3. Devanagari / Hindi STT output for Urdu voice -> UR (or MIXED with multi-word English)
    assert (
        resolve_voice_turn_language(
            transcript_text="मुझे किताब की कीमत बताएं",
            stt_detected_language="hi",
            explicit_language=None,
            previous_language=None,
            language_priority=priority,
        )
        == LanguageCode.UR
    )
    assert (
        resolve_voice_turn_language(
            transcript_text="मुझे 11th class mathematics book चाहिए",
            stt_detected_language="hi",
            explicit_language=None,
            previous_language=None,
            language_priority=priority,
        )
        == LanguageCode.MIXED
    )

    # 4. Pure English speech -> EN
    assert (
        resolve_voice_turn_language(
            transcript_text="I need an 11th class mathematics book.",
            stt_detected_language="en",
            explicit_language=None,
            previous_language=None,
            language_priority=priority,
        )
        == LanguageCode.EN
    )

    # 5. Neutral short acks & isolated loanwords preserve customer's existing session language
    assert (
        resolve_voice_turn_language(
            transcript_text="Okay",
            stt_detected_language="en",
            explicit_language=None,
            previous_language="mixed",
            language_priority=priority,
        )
        == LanguageCode.MIXED
    )
    assert (
        resolve_voice_turn_language(
            transcript_text="850",
            stt_detected_language="en",
            explicit_language=None,
            previous_language="ur",
            language_priority=priority,
        )
        == LanguageCode.UR
    )
    assert (
        resolve_voice_turn_language(
            transcript_text="Mathematics",
            stt_detected_language="en",
            explicit_language=None,
            previous_language="ur",
            language_priority=priority,
        )
        == LanguageCode.UR
    )

    # 6. Clear multi-word English sentence switches session back to EN
    assert (
        resolve_voice_turn_language(
            transcript_text="What is your opening time on Saturday?",
            stt_detected_language="en",
            explicit_language=None,
            previous_language="mixed",
            language_priority=priority,
        )
        == LanguageCode.EN
    )

    # 7. Explicit user language choice overrides auto detection
    assert (
        resolve_voice_turn_language(
            transcript_text="Hello",
            stt_detected_language="en",
            explicit_language="ur",
            previous_language="en",
            language_priority=priority,
        )
        == LanguageCode.UR
    )

    # 8. Urdu STT output with embedded English book/subject terms stays UR when Urdu dominates
    assert (
        resolve_voice_turn_language(
            transcript_text="مجھے گیارہویں کلاس کی math کی book کی price بتاؤ",
            stt_detected_language="ur",
            explicit_language=None,
            previous_language=None,
            language_priority=priority,
            urdu_fallback_used=True,
        )
        == LanguageCode.UR
    )


@pytest.mark.asyncio
async def test_voice_service_devanagari_triggers_urdu_stt_fallback_and_never_leaks_hindi(monkeypatch):
    from app.orchestrator.language import contains_devanagari
    from app.providers.stt.base import STTProvider, STTProviderError, STTTranscriptEvent
    from app.providers.tts.base import TTSAudioResult, TTSProvider, TTSRequest

    monkeypatch.setattr(settings, "VOICE_WS_TOKEN_SECRET", SecretStr(TEST_VOICE_SECRET))
    user_id, biz_id = await _create_owner_and_business(voice_enabled=True)
    store = VoiceSessionStore()
    svc = VoiceService(session_store=store)

    recorded_stt_calls: list[tuple[bytes, str | None]] = []
    recorded_tts_langs: list[str | None] = []
    recorded_orch_langs: list[LanguageCode | None] = []

    class _DevanagariThenUrduSTT(STTProvider):
        provider_name = "deepgram"

        async def open_session(self, config: STTConfig):
            raise NotImplementedError

        async def transcribe_audio(self, audio: bytes, config: STTConfig) -> STTTranscriptEvent:
            recorded_stt_calls.append((audio, config.language_hint))
            if config.language_hint is None:
                return STTTranscriptEvent(
                    text="मुझे ज्ञान नहीं दिमाग कि math की book की price बताओ.",
                    is_final=True,
                    language="hi",
                    confidence=0.81,
                    is_speech_final=True,
                    provider="deepgram",
                )
            assert config.language_hint == "ur"
            return STTTranscriptEvent(
                text="مجھے گیارہویں کلاس کی math کی book کی price بتاؤ",
                is_final=True,
                language="ur",
                confidence=0.95,
                is_speech_final=True,
                provider="deepgram",
            )

    class _AlwaysDevanagariSTT(STTProvider):
        provider_name = "deepgram"

        async def open_session(self, config: STTConfig):
            raise NotImplementedError

        async def transcribe_audio(self, audio: bytes, config: STTConfig) -> STTTranscriptEvent:
            return STTTranscriptEvent(
                text="मुझे किताब चाहिए",
                is_final=True,
                language="hi",
                confidence=0.7,
                is_speech_final=True,
                provider="deepgram",
            )

    class _StubTTS(TTSProvider):
        provider_name = "elevenlabs"

        async def synthesize(self, request: TTSRequest) -> TTSAudioResult:
            recorded_tts_langs.append(request.language)
            return TTSAudioResult(
                audio_bytes=b"ID3_URDU",
                content_type="audio/mpeg",
                voice_id=request.voice_id or "EXAVITQu4vr4xnSDxMaL",
                provider="elevenlabs",
            )

        async def stream_synthesize(self, request: TTSRequest):
            yield b"ID3_URDU"

    async def _fake_turn(self, db, turn_input, **kwargs):
        recorded_orch_langs.append(turn_input.language)
        assert not contains_devanagari(turn_input.message)
        return AgentTurnOutput(
            agent=AgentType.VOICE,
            intent=IntentType.FAQ,
            language=turn_input.language or LanguageCode.UR,
            response="گیارہویں کلاس کی Mathematics کی کتاب 850 روپے کی ہے۔",
        )

    monkeypatch.setattr(AIOrchestrator, "handle_turn", _fake_turn)
    session_resp = None
    try:
        async with async_session_factory() as db:
            session_resp = await svc.create_voice_session(db, business_id=biz_id, user_id=user_id)

        audio_sample = b"\x1a\x45\xdf\xa3fake_webm_audio"
        res = await svc.process_voice_turn(
            business_id=biz_id,
            conversation_id=session_resp.conversation_id,
            audio_bytes=audio_sample,
            stt_config=STTConfig(language_hint=None, language_priority=("en", "ur")),
            stt_provider=_DevanagariThenUrduSTT(),
            tts_provider=_StubTTS(),
        )
        assert len(recorded_stt_calls) == 2
        assert recorded_stt_calls[0] == (audio_sample, None)
        assert recorded_stt_calls[1] == (audio_sample, "ur")
        assert not contains_devanagari(res.transcript.text)
        assert "مجھے" in res.transcript.text
        assert "math" in res.transcript.text
        assert res.language == LanguageCode.UR
        assert res.transcript.language == "ur"
        assert recorded_orch_langs == [LanguageCode.UR]
        assert recorded_tts_langs == ["ur"]

        # Verify persisted DB user message has Urdu script, not Devanagari
        async with async_session_factory() as db:
            msgs = await message_repository.get_messages_for_conversation(
                db, business_id=biz_id, conversation_id=session_resp.conversation_id
            )
            user_msgs = [m for m in msgs if m.role == MessageRole.USER.value]
            assert len(user_msgs) == 1
            assert not contains_devanagari(user_msgs[0].content)
            assert "مجھے" in user_msgs[0].content

        # Verify if retry cannot escape Devanagari, Devanagari is rejected safely instead of shown
        with pytest.raises(STTProviderError) as err_info:
            await svc.process_voice_turn(
                business_id=biz_id,
                conversation_id=session_resp.conversation_id,
                audio_bytes=audio_sample,
                stt_config=STTConfig(language_hint=None, language_priority=("en", "ur")),
                stt_provider=_AlwaysDevanagariSTT(),
                tts_provider=_StubTTS(),
            )
        assert err_info.value.error_code == "stt_urdu_retry_failed"
    finally:
        if session_resp is not None:
            await store.release_session(business_id=biz_id, session_id=session_resp.session_id)
        await _cleanup_user_and_biz(user_id, biz_id)


@pytest.mark.asyncio
async def test_voice_service_auto_empty_stt_retry_failures_and_tts_text_preservation(monkeypatch):
    from app.providers.stt.base import (
        STTProvider,
        STTProviderError,
        STTTimeoutError,
        STTTranscriptEvent,
    )
    from app.providers.tts.base import TTSAudioResult, TTSProvider, TTSRequest, TTSUnavailableError

    monkeypatch.setattr(settings, "VOICE_WS_TOKEN_SECRET", SecretStr(TEST_VOICE_SECRET))
    user_id, biz_id = await _create_owner_and_business(voice_enabled=True)
    store = VoiceSessionStore()
    svc = VoiceService(session_store=store)

    class _EmptyThenUrduSTT(STTProvider):
        provider_name = "deepgram"

        def __init__(self) -> None:
            self.calls: list[str | None] = []

        async def open_session(self, config: STTConfig):
            raise NotImplementedError

        async def transcribe_audio(self, audio: bytes, config: STTConfig) -> STTTranscriptEvent:
            self.calls.append(config.language_hint)
            if config.language_hint is None:
                return STTTranscriptEvent(
                    text="",
                    is_final=True,
                    language=None,
                    confidence=0.0,
                    is_speech_final=True,
                    provider="deepgram",
                )
            return STTTranscriptEvent(
                text="گیارہویں کلاس کی کتاب کتنے کی ہے؟",
                is_final=True,
                language="ur",
                confidence=0.96,
                is_speech_final=True,
                provider="deepgram",
            )

    class _AlwaysEmptySTT(STTProvider):
        provider_name = "deepgram"

        def __init__(self) -> None:
            self.calls: list[str | None] = []

        async def open_session(self, config: STTConfig):
            raise NotImplementedError

        async def transcribe_audio(self, audio: bytes, config: STTConfig) -> STTTranscriptEvent:
            self.calls.append(config.language_hint)
            return STTTranscriptEvent(
                text="",
                is_final=True,
                language=None,
                confidence=0.0,
                is_speech_final=True,
                provider="deepgram",
            )

    class _FirstPassFailsSTT(STTProvider):
        provider_name = "deepgram"

        async def open_session(self, config: STTConfig):
            raise NotImplementedError

        async def transcribe_audio(self, audio: bytes, config: STTConfig) -> STTTranscriptEvent:
            raise STTTimeoutError("Deepgram speech recognition request timed out.", provider_name="deepgram")

    class _DevanagariThenRetryFailsSTT(STTProvider):
        provider_name = "deepgram"

        async def open_session(self, config: STTConfig):
            raise NotImplementedError

        async def transcribe_audio(self, audio: bytes, config: STTConfig) -> STTTranscriptEvent:
            if config.language_hint is None:
                return STTTranscriptEvent(
                    text="मुझे किताब चाहिए",
                    is_final=True,
                    language="hi",
                    confidence=0.75,
                    is_speech_final=True,
                    provider="deepgram",
                )
            raise STTTimeoutError("Urdu fallback timed out.", provider_name="deepgram")

    class _FailingTTS(TTSProvider):
        provider_name = "elevenlabs"

        async def synthesize(self, request: TTSRequest) -> TTSAudioResult:
            raise TTSUnavailableError("TTS down", provider_name="elevenlabs")

        async def stream_synthesize(self, request: TTSRequest):
            if False:
                yield b""

    async def _fake_turn(self, db, turn_input, **kwargs):
        return AgentTurnOutput(
            agent=AgentType.VOICE,
            intent=IntentType.FAQ,
            language=turn_input.language or LanguageCode.UR,
            response="گیارہویں کلاس کی کتاب 850 روپے کی ہے۔",
        )

    monkeypatch.setattr(AIOrchestrator, "handle_turn", _fake_turn)
    session_resp = None
    try:
        async with async_session_factory() as db:
            session_resp = await svc.create_voice_session(db, business_id=biz_id, user_id=user_id)

        audio_sample = b"\x1a\x45\xdf\xa3audio_payload"

        # 1. Empty initial Auto transcript triggers Urdu retry and preserves text even if TTS fails
        empty_then_urdu = _EmptyThenUrduSTT()
        res = await svc.process_voice_turn(
            business_id=biz_id,
            conversation_id=session_resp.conversation_id,
            audio_bytes=audio_sample,
            stt_config=STTConfig(language_hint=None, language_priority=("en", "ur")),
            stt_provider=empty_then_urdu,
            tts_provider=_FailingTTS(),
        )
        assert empty_then_urdu.calls == [None, "ur"]
        assert res.transcript.text == "گیارہویں کلاس کی کتاب کتنے کی ہے؟"
        assert res.language == LanguageCode.UR
        assert res.assistant_text == "گیارہویں کلاس کی کتاب 850 روپے کی ہے۔"
        assert res.tts_result is None
        assert res.tts_error is not None

        # 2. If both Pass 1 and Urdu retry are empty, raises empty_transcript cleanly
        always_empty = _AlwaysEmptySTT()
        with pytest.raises(STTProviderError) as empty_exc:
            await svc.process_voice_turn(
                business_id=biz_id,
                conversation_id=session_resp.conversation_id,
                audio_bytes=audio_sample,
                stt_config=STTConfig(language_hint=None, language_priority=("en", "ur")),
                stt_provider=always_empty,
                tts_provider=_FailingTTS(),
            )
        assert always_empty.calls == [None, "ur"]
        assert empty_exc.value.error_code == "empty_transcript"

        # 3. Initial STTProviderError is never silently discarded
        with pytest.raises(STTTimeoutError):
            await svc.process_voice_turn(
                business_id=biz_id,
                conversation_id=session_resp.conversation_id,
                audio_bytes=audio_sample,
                stt_config=STTConfig(language_hint=None, language_priority=("en", "ur")),
                stt_provider=_FirstPassFailsSTT(),
                tts_provider=_FailingTTS(),
            )

        # 4. Retry STTProviderError is never silently discarded
        with pytest.raises(STTTimeoutError):
            await svc.process_voice_turn(
                business_id=biz_id,
                conversation_id=session_resp.conversation_id,
                audio_bytes=audio_sample,
                stt_config=STTConfig(language_hint=None, language_priority=("en", "ur")),
                stt_provider=_DevanagariThenRetryFailsSTT(),
                tts_provider=_FailingTTS(),
            )
    finally:
        if session_resp is not None:
            await store.release_session(business_id=biz_id, session_id=session_resp.session_id)
        await _cleanup_user_and_biz(user_id, biz_id)


@pytest.mark.asyncio
async def test_voice_conversation_and_messages_persistence_and_tenant_isolation(monkeypatch):
    """Explicitly verify PostgreSQL voice conversation/message fields, reply threading, and tenant scoping."""
    monkeypatch.setattr(settings, "VOICE_WS_TOKEN_SECRET", SecretStr(TEST_VOICE_SECRET))
    user_id, biz_id = await _create_owner_and_business(
        voice_enabled=True,
        greeting="Welcome to Apex Bookstore!",
    )
    other_user_id, other_biz_id = await _create_owner_and_business(voice_enabled=True)

    store = VoiceSessionStore()
    svc = VoiceService(session_store=store)

    async def _fake_turn(self, db, turn_input, **kwargs):
        return AgentTurnOutput(
            agent=AgentType.VOICE,
            intent=IntentType.FAQ,
            language=LanguageCode.UR,
            response="گیارہویں کلاس کی کتاب دستیاب ہے۔",
        )

    monkeypatch.setattr(AIOrchestrator, "handle_turn", _fake_turn)
    session_resp = None
    try:
        async with async_session_factory() as db:
            session_resp = await svc.create_voice_session(
                db, business_id=biz_id, user_id=user_id, requested_language="en"
            )
            cid = session_resp.conversation_id
            active_conv = await conversation_repository.get_by_id(
                db, business_id=biz_id, conversation_id=cid
            )
            assert active_conv is not None
            assert active_conv.business_id == biz_id
            assert active_conv.channel == ConversationChannel.VOICE.value
            assert active_conv.status == ConversationStatus.ACTIVE.value
            assert active_conv.language == "en"

        greeting_res = await svc.synthesize_greeting(
            business_id=biz_id,
            conversation_id=cid,
            greeting=session_resp.greeting,
            voice_id=session_resp.voice_id,
            language_priority=session_resp.language_priority,
            tts_provider=MockTTSProvider(),
        )

        turn_res = await svc.process_voice_turn(
            business_id=biz_id,
            conversation_id=cid,
            audio_bytes=b"\x01\x02\x03\x04",
            stt_config=STTConfig(language_hint="ur", simulated_transcript="مجھے کتاب چاہیے"),
            voice_id=session_resp.voice_id,
            explicit_language="ur",
            stt_provider=MockSTTProvider(),
            tts_provider=MockTTSProvider(),
        )

        await svc.complete_voice_session(
            session_id=session_resp.session_id,
            business_id=biz_id,
            conversation_id=cid,
            outcome="stopped_by_client",
        )

        async with async_session_factory() as db:
            saved_conv = await conversation_repository.get_by_id(
                db, business_id=biz_id, conversation_id=cid
            )
            assert saved_conv is not None
            assert saved_conv.id == cid
            assert saved_conv.business_id == biz_id
            assert saved_conv.channel == "voice"
            assert saved_conv.language == "ur"
            assert saved_conv.status == ConversationStatus.COMPLETED.value
            assert saved_conv.ended_at is not None
            assert saved_conv.outcome == "stopped_by_client"

            saved_msgs = await message_repository.get_messages_for_conversation(
                db, business_id=biz_id, conversation_id=cid
            )
            assert len(saved_msgs) == 3
            for msg in saved_msgs:
                assert msg.business_id == biz_id
                assert msg.conversation_id == cid

            greeting_msg, user_msg, assistant_msg = saved_msgs
            assert greeting_msg.id == greeting_res.message_id
            assert greeting_msg.role == MessageRole.ASSISTANT.value
            assert greeting_msg.content == "Welcome to Apex Bookstore!"
            assert greeting_msg.reply_to_id is None

            assert user_msg.id == turn_res.user_message_id
            assert user_msg.role == MessageRole.USER.value
            assert user_msg.content == "مجھے کتاب چاہیے"
            assert user_msg.reply_to_id is None

            assert assistant_msg.id == turn_res.assistant_message_id
            assert assistant_msg.role == MessageRole.ASSISTANT.value
            assert assistant_msg.content == "گیارہویں کلاس کی کتاب دستیاب ہے۔"
            assert assistant_msg.reply_to_id == user_msg.id

            # Cross-tenant isolation: second business must never read another tenant's voice thread or messages
            assert (
                await conversation_repository.get_by_id(
                    db, business_id=other_biz_id, conversation_id=cid
                )
                is None
            )
            assert (
                await message_repository.get_messages_for_conversation(
                    db, business_id=other_biz_id, conversation_id=cid
                )
                == []
            )
    finally:
        if session_resp is not None:
            await store.release_session(business_id=biz_id, session_id=session_resp.session_id)
        await _cleanup_user_and_biz(user_id, biz_id)
        await _cleanup_user_and_biz(other_user_id, other_biz_id)
