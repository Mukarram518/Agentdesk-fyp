"""Voice Service coordinating voice session lifecycle, STT -> Orchestrator -> TTS turns, and persistence (Phase 12)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import re
from typing import Any, Callable, List, Optional, Sequence
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.database import async_session_factory
from app.core.exceptions import (
    AgentDeskException,
    VoiceDisabledError,
)
from app.core.logging import logger
from app.core.voice_security import (
    VoiceTokenPayload,
    format_spoken_response,
    generate_voice_ws_token,
    normalize_and_validate_voice_id,
    sanitize_voice_error_message,
    verify_voice_ws_token,
)
from app.models.agent_config import AgentConfig as AgentConfigModel
from app.models.conversation import ConversationChannel, ConversationStatus
from app.models.message import MessageRole
from app.orchestrator.language import (
    DEVANAGARI_SCRIPT_REGEX,
    LATIN_REGEX,
    URDU_SCRIPT_REGEX,
    _resolve_priority_fallback,
    contains_devanagari,
    detect_language,
    has_explicit_roman_urdu,
    is_neutral_or_short_ack,
)
from app.orchestrator.schemas import (
    AgentConfig,
    AgentTurnInput,
    AgentTurnOutput,
    AgentType,
    ChannelType,
    IntentType,
    LanguageCode,
)
from app.orchestrator.service import AIOrchestrator
from app.providers.llm.schemas import ChatMessage
from app.providers.stt import (
    STTConfig,
    STTProvider,
    STTProviderError,
    STTTranscriptEvent,
    get_stt_provider,
)
from app.providers.tts import (
    TTSAudioResult,
    TTSProvider,
    TTSProviderError,
    TTSRequest,
    get_tts_provider,
)
from app.repositories import (
    BusinessRepository,
    ConversationRepository,
    MessageRepository,
    UserRepository,
    business_repository as default_business_repository,
    conversation_repository as default_conversation_repository,
    message_repository as default_message_repository,
    user_repository as default_user_repository,
)
from app.schemas.voice import VoiceSessionCreateResponse
from app.services.agent_config_service import (
    AgentConfigService,
    agent_config_service as default_agent_config_service,
)
from app.services.voice_session_store import (
    VoiceSessionState,
    VoiceSessionStore,
    voice_session_store as default_voice_session_store,
)

DEFAULT_VOICE_GREETING_EN = "Hello! Welcome to our business. How can I help you today?"
DEFAULT_VOICE_GREETING_UR = "Assalam-o-Alaikum! Main aapki kis tarah madad kar sakta hoon?"


class VoiceConcurrencyError(AgentDeskException):
    """Raised when a business exceeds its maximum concurrent active voice sessions."""

    def __init__(
        self,
        message: str = "Maximum concurrent voice simulator sessions reached for this business.",
    ) -> None:
        super().__init__(message=message, status_code=429)


class VoiceSessionAuthError(AgentDeskException):
    """Raised when a voice WebSocket session handshake or token fails validation."""

    def __init__(self, message: str = "Invalid or expired voice session.") -> None:
        super().__init__(message=message, status_code=401)


@dataclass(frozen=True)
class VerifiedVoiceHandshake:
    """Verified server-derived context for an accepted WebSocket connection."""

    token_payload: VoiceTokenPayload
    session_state: VoiceSessionState
    voice_id: Optional[str]
    tone: str
    greeting: Optional[str]
    language_priority: List[str]


@dataclass(frozen=True)
class VoiceGreetingResult:
    """Initial greeting text and optional synthesized audio returned after WS start."""

    text: str
    language: str
    tts_result: Optional[TTSAudioResult]
    message_id: Optional[uuid.UUID] = None
    tts_error: Optional[str] = None


@dataclass(frozen=True)
class VoiceTurnResult:
    """Complete result of one STT -> AIOrchestrator -> TTS customer turn."""

    transcript: STTTranscriptEvent
    assistant_text: str
    language: LanguageCode
    intent: IntentType
    agent: AgentType
    user_message_id: uuid.UUID
    assistant_message_id: uuid.UUID
    tts_result: Optional[TTSAudioResult] = None
    tts_error: Optional[str] = None
    sources: List[uuid.UUID] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.sources is None:
            object.__setattr__(self, "sources", [])


def _business_supports_urdu(
    language_priority: Optional[Sequence[str]],
    previous_language: Optional[str] = None,
) -> bool:
    norm_prev = previous_language.strip().lower() if isinstance(previous_language, str) else ""
    if norm_prev in ("ur", "mixed"):
        return True
    if not language_priority:
        return True
    return any(
        str(item).strip().lower()
        in ("ur", "urdu", "mixed", "roman_ur", "roman_urdu", "roman-urdu")
        for item in language_priority
    )


def _should_retry_urdu_stt(
    *,
    transcript_text: str,
    stt_detected_language: Optional[str],
    language_priority: Optional[Sequence[str]],
    previous_language: Optional[str],
    explicit_language: Optional[str],
) -> bool:
    """Trigger an Urdu-specific Nova-3 pass when Auto/Mixed STT emits empty text or Devanagari/Hindi on an Urdu-capable business."""
    norm_explicit = explicit_language.strip().lower() if isinstance(explicit_language, str) else ""
    if norm_explicit in ("en", "ur"):
        return False
    if not _business_supports_urdu(language_priority, previous_language):
        return False
    if not (transcript_text or "").strip():
        return True
    raw_stt = (
        stt_detected_language.strip().lower().split("-", 1)[0]
        if isinstance(stt_detected_language, str) and stt_detected_language.strip()
        else ""
    )
    return contains_devanagari(transcript_text) or raw_stt == "hi"


def resolve_voice_turn_language(
    *,
    transcript_text: str,
    stt_detected_language: Optional[str],
    explicit_language: Optional[str],
    previous_language: Optional[str],
    language_priority: Optional[List[str]] = None,
    urdu_fallback_used: bool = False,
) -> LanguageCode:
    """Determine customer language consistently across STT, AIOrchestrator, and TTS.

    Guarantees:
    - Honors explicit user-selected language ('en', 'ur', 'mixed') when provided.
    - Never assumes Roman Urdu is English because it uses Latin characters.
    - Handles Urdu script (including technical English terms preserved in Urdu sentences),
      Roman Urdu, Hindi-transcribed Urdu from auto-detect STT, mixed Urdu-English speech,
      and short acknowledgements that preserve session language.
    """
    norm_explicit = explicit_language.strip().lower() if isinstance(explicit_language, str) else ""
    if norm_explicit in ("en", "ur", "mixed"):
        return LanguageCode(norm_explicit)

    norm_prev = previous_language.strip().lower() if isinstance(previous_language, str) else ""
    prev_code = LanguageCode(norm_prev) if norm_prev in ("en", "ur", "mixed") else None

    raw_stt = (
        stt_detected_language.strip().lower().split("-", 1)[0]
        if isinstance(stt_detected_language, str) and stt_detected_language.strip()
        else ""
    )

    urdu_chars = len(URDU_SCRIPT_REGEX.findall(transcript_text or ""))
    latin_chars = len(LATIN_REGEX.findall(transcript_text or ""))
    has_dev = contains_devanagari(transcript_text or "")
    has_roman_ur = has_explicit_roman_urdu(transcript_text or "")
    latin_words = re.findall(r"[a-zA-Z]+", transcript_text or "")

    # 1. Native Urdu Arabic script: Urdu dominates (including embedded English book/subject nouns) -> UR;
    #    substantial bilingual English sentences (> Urdu chars) -> MIXED.
    if urdu_chars > 0:
        if (urdu_fallback_used or raw_stt == "ur") and urdu_chars >= latin_chars:
            return LanguageCode.UR
        return detect_language(transcript_text, language_priority=language_priority)

    # 2. Spoken Urdu detected/transcribed as Devanagari ('hi') by Deepgram auto-detect
    if has_dev or raw_stt == "hi":
        if _business_supports_urdu(language_priority, previous_language):
            if len(latin_words) >= 2 and latin_chars > len(DEVANAGARI_SCRIPT_REGEX.findall(transcript_text or "")):
                return LanguageCode.MIXED
            return LanguageCode.UR

    # 3. Roman Urdu in Latin script ALWAYS overrides STT 'en' tag
    if has_roman_ur:
        return LanguageCode.MIXED

    # 4. Explicit 'ur' tag from STT provider
    if raw_stt == "ur":
        if len(latin_words) >= 3:
            return LanguageCode.MIXED
        return LanguageCode.UR

    # 5. Neutral numbers/punctuation or brief acknowledgements keep existing session language
    if is_neutral_or_short_ack(transcript_text):
        if prev_code is not None:
            return prev_code
        return _resolve_priority_fallback(language_priority)

    # 6. Non-Roman-Urdu Latin text: switch to EN on clear multi-word English sentences,
    #    while letting isolated 1-word English loanwords preserve an Urdu/Mixed session.
    if prev_code in (LanguageCode.UR, LanguageCode.MIXED) and len(latin_words) < 2:
        return prev_code

    if latin_words:
        return LanguageCode.EN

    if prev_code is not None:
        return prev_code
    return _resolve_priority_fallback(language_priority)


def _resolve_primary_language(
    requested_language: Optional[str],
    language_priority: Optional[List[str]],
) -> str:
    if requested_language and requested_language.strip().lower() in ("en", "ur", "mixed"):
        return requested_language.strip().lower()
    if language_priority:
        first = str(language_priority[0]).strip().lower()
        if first in ("en", "ur", "mixed"):
            return first
    return "en"


class VoiceService:
    """Service encapsulating voice channel rules, session management, and turn execution."""

    def __init__(
        self,
        *,
        session_factory: Callable[[], AsyncSession] = async_session_factory,
        agent_config_service: Optional[AgentConfigService] = None,
        business_repo: Optional[BusinessRepository] = None,
        conversation_repo: Optional[ConversationRepository] = None,
        message_repo: Optional[MessageRepository] = None,
        user_repo: Optional[UserRepository] = None,
        session_store: Optional[VoiceSessionStore] = None,
        orchestrator: Optional[AIOrchestrator] = None,
        stt_provider_factory: Optional[Callable[[Settings], STTProvider]] = None,
        tts_provider_factory: Optional[Callable[[Settings], TTSProvider]] = None,
        settings_provider: Callable[[], Settings] = get_settings,
    ) -> None:
        self.session_factory = session_factory
        self.agent_config_service = agent_config_service or default_agent_config_service
        self.business_repo = business_repo or default_business_repository
        self.conversation_repo = conversation_repo or default_conversation_repository
        self.message_repo = message_repo or default_message_repository
        self.user_repo = user_repo or default_user_repository
        self.session_store = session_store or default_voice_session_store
        self.orchestrator = orchestrator
        self.stt_provider_factory = stt_provider_factory
        self.tts_provider_factory = tts_provider_factory
        self.settings_provider = settings_provider

    def _get_orchestrator(self) -> AIOrchestrator:
        if self.orchestrator is None:
            self.orchestrator = AIOrchestrator()
        return self.orchestrator

    def resolve_stt_provider(self) -> STTProvider:
        settings = self.settings_provider()
        if self.stt_provider_factory is not None:
            return self.stt_provider_factory(settings)
        return get_stt_provider(settings=settings)

    def resolve_tts_provider(self) -> TTSProvider:
        settings = self.settings_provider()
        if self.tts_provider_factory is not None:
            return self.tts_provider_factory(settings)
        return get_tts_provider(settings=settings)

    async def validate_voice_session_creation(
        self,
        db: AsyncSession,
        business_id: uuid.UUID,
    ) -> AgentConfigModel:
        """Validates that a voice session can be created for the business tenant.

        Guarantees:
        - Strictly verifies tenant configuration.
        - Raises VoiceDisabledError (HTTP 403 Forbidden) if voice_enabled is False.
        - Returns persisted AgentConfig entity containing voice_id, tone, and greeting.
        """
        if not business_id or not isinstance(business_id, uuid.UUID):
            raise ValueError("A valid business_id is required.")

        config = await self.agent_config_service.get_config(db, business_id=business_id)
        voice_enabled = config.voice_enabled if config is not None else True
        if not voice_enabled:
            raise VoiceDisabledError("Voice is currently disabled for this business.")

        return config

    async def create_voice_session(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        user_id: uuid.UUID,
        requested_language: Optional[str] = None,
        redis_client: Optional[Any] = None,
    ) -> VoiceSessionCreateResponse:
        """Create a tenant-bound voice conversation, Redis session, and single-use WS token."""
        settings = self.settings_provider()
        config = await self.validate_voice_session_creation(db, business_id=business_id)

        lang_priority = (
            list(config.language_priority)
            if config is not None and config.language_priority
            else ["en", "ur"]
        )
        explicit_lang = (
            requested_language.strip().lower()
            if isinstance(requested_language, str)
            and requested_language.strip().lower() in ("en", "ur", "mixed")
            else None
        )
        effective_lang = _resolve_primary_language(explicit_lang, lang_priority)
        language_mode = "explicit" if explicit_lang else "auto"
        voice_id = config.voice_id if config is not None else None
        tone = config.tone if config is not None else "helpful"
        greeting = config.greeting if config is not None else None

        session_id = uuid.uuid4()
        max_duration = int(getattr(settings, "VOICE_WS_MAX_DURATION_SECONDS", 600))
        token_expire_seconds = int(getattr(settings, "VOICE_WS_TOKEN_EXPIRE_SECONDS", 120))
        initial_slot_ttl = max(30, token_expire_seconds + 30)
        max_concurrent = int(getattr(settings, "VOICE_WS_MAX_CONCURRENT_SESSIONS_PER_BUSINESS", 5))

        slot_acquired = await self.session_store.acquire_concurrent_slot(
            business_id=business_id,
            session_id=session_id,
            max_concurrent=max_concurrent,
            ttl_seconds=initial_slot_ttl,
            redis_client=redis_client,
        )
        if not slot_acquired:
            raise VoiceConcurrencyError()

        try:
            conversation = await self.conversation_repo.create_conversation(
                db=db,
                business_id=business_id,
                channel=ConversationChannel.VOICE.value,
                language=effective_lang,
                status=ConversationStatus.ACTIVE.value,
            )
            await db.commit()
            await db.refresh(conversation)

            await self.session_store.create_session(
                session_id=session_id,
                business_id=business_id,
                user_id=user_id,
                conversation_id=conversation.id,
                language=effective_lang,
                voice_id=voice_id,
                ttl_seconds=max_duration,
                language_mode=language_mode,
                preferred_language=explicit_lang,
                redis_client=redis_client,
            )

            ws_token = generate_voice_ws_token(
                session_id=session_id,
                business_id=business_id,
                user_id=user_id,
                conversation_id=conversation.id,
            )
        except Exception:
            await self.session_store.release_session(
                business_id=business_id,
                session_id=session_id,
                redis_client=redis_client,
            )
            raise

        stt_provider_name = str(getattr(settings, "STT_PROVIDER", "mock") or "mock").strip().lower()
        tts_provider_name = str(getattr(settings, "TTS_PROVIDER", "mock") or "mock").strip().lower()
        expires_in = int(getattr(settings, "VOICE_WS_TOKEN_EXPIRE_SECONDS", 120))

        return VoiceSessionCreateResponse(
            session_id=session_id,
            conversation_id=conversation.id,
            ws_token=ws_token,
            ws_url="/ws/v1/voice",
            expires_in_seconds=expires_in,
            voice_enabled=True,
            voice_id=voice_id,
            tone=tone,
            greeting=greeting,
            language_priority=lang_priority,
            stt_provider=stt_provider_name,
            tts_provider=tts_provider_name,
        )

    async def verify_and_consume_ws_handshake(
        self,
        *,
        ws_token: str,
        redis_client: Optional[Any] = None,
    ) -> VerifiedVoiceHandshake:
        """Verify WS token, prevent replay via JTI, and re-verify DB tenant/user/voice state."""
        payload = verify_voice_ws_token(ws_token)

        session_state = await self.session_store.get_session(
            payload.session_id,
            redis_client=redis_client,
        )
        if session_state is None:
            raise VoiceSessionAuthError("Voice session has expired or is no longer active.")
        if (
            session_state.business_id != str(payload.business_id)
            or session_state.user_id != str(payload.user_id)
            or session_state.conversation_id != str(payload.conversation_id)
        ):
            raise VoiceSessionAuthError("Voice session identity mismatch.")

        settings = self.settings_provider()
        token_ttl = int(getattr(settings, "VOICE_WS_TOKEN_EXPIRE_SECONDS", 120)) + 60
        jti_fresh = await self.session_store.consume_token_jti(
            payload.jti,
            ttl_seconds=token_ttl,
            redis_client=redis_client,
        )
        if not jti_fresh:
            raise VoiceSessionAuthError("Voice WebSocket token has already been used.")

        try:
            async with self.session_factory() as db:
                business = await self.business_repo.get_by_id(db, payload.business_id)
                if business is None or not business.is_active:
                    raise VoiceSessionAuthError("Business account is inactive or unavailable.")

                user = await self.user_repo.get_by_id(db, payload.user_id)
                if user is None or not user.is_active:
                    raise VoiceSessionAuthError("User account is inactive or unavailable.")

                membership = await self.business_repo.get_membership(
                    db,
                    business_id=payload.business_id,
                    user_id=payload.user_id,
                )
                if membership is None or membership.role != "owner":
                    raise VoiceSessionAuthError("User is not authorized for this business voice session.")

                config = await self.validate_voice_session_creation(db, business_id=payload.business_id)
                conversation = await self.conversation_repo.get_by_id(
                    db,
                    business_id=payload.business_id,
                    conversation_id=payload.conversation_id,
                )
                if (
                    conversation is None
                    or conversation.channel != ConversationChannel.VOICE.value
                    or conversation.status != ConversationStatus.ACTIVE.value
                ):
                    raise VoiceSessionAuthError("Voice conversation is closed or unavailable.")

            max_duration = int(getattr(settings, "VOICE_WS_MAX_DURATION_SECONDS", 600))
            await self.session_store.refresh_concurrent_slot(
                business_id=payload.business_id,
                session_id=payload.session_id,
                ttl_seconds=max_duration,
                redis_client=redis_client,
            )
            await self.session_store.update_session_state(
                payload.session_id,
                connection_status="connected",
                ttl_seconds=max_duration,
                redis_client=redis_client,
            )
        except Exception:
            await self.session_store.release_session(
                business_id=payload.business_id,
                session_id=payload.session_id,
                redis_client=redis_client,
            )
            raise

        lang_priority = (
            list(config.language_priority)
            if config is not None and config.language_priority
            else ["en", "ur"]
        )
        return VerifiedVoiceHandshake(
            token_payload=payload,
            session_state=session_state,
            voice_id=config.voice_id if config is not None else None,
            tone=config.tone if config is not None else "helpful",
            greeting=config.greeting if config is not None else None,
            language_priority=lang_priority,
        )

    async def synthesize_greeting(
        self,
        *,
        business_id: uuid.UUID,
        conversation_id: uuid.UUID,
        greeting: Optional[str],
        voice_id: Optional[str],
        language_priority: List[str],
        requested_language: Optional[str] = None,
        tts_provider: Optional[TTSProvider] = None,
    ) -> VoiceGreetingResult:
        """Prepare spoken initial greeting, persist it once, and synthesize audio."""
        lang = _resolve_primary_language(requested_language, language_priority)
        raw_greeting = (greeting or "").strip()
        if not raw_greeting:
            raw_greeting = (
                DEFAULT_VOICE_GREETING_UR if lang == "ur" else DEFAULT_VOICE_GREETING_EN
            )
        spoken_text = format_spoken_response(raw_greeting)

        async with self.session_factory() as db:
            msg = await self.message_repo.create_message(
                db=db,
                conversation_id=conversation_id,
                business_id=business_id,
                role=MessageRole.ASSISTANT.value,
                content=spoken_text,
            )
            await db.commit()
            await db.refresh(msg)
            msg_id = msg.id

        tts_result: Optional[TTSAudioResult] = None
        tts_error: Optional[str] = None
        try:
            provider = tts_provider or self.resolve_tts_provider()
            safe_voice = normalize_and_validate_voice_id(voice_id)
            tts_result = await provider.synthesize(
                TTSRequest(text=spoken_text, voice_id=safe_voice, language=lang)
            )
        except TTSProviderError as exc:
            tts_error = sanitize_voice_error_message(exc.message)
        except Exception as exc:
            logger.warning("Greeting TTS synthesis failed error=%s", type(exc).__name__)
            tts_error = "Unable to synthesize greeting audio."

        return VoiceGreetingResult(
            text=spoken_text,
            language=lang,
            tts_result=tts_result,
            message_id=msg_id,
            tts_error=tts_error,
        )

    async def process_voice_turn(
        self,
        *,
        business_id: uuid.UUID,
        conversation_id: uuid.UUID,
        audio_bytes: bytes,
        stt_config: STTConfig,
        voice_id: Optional[str] = None,
        explicit_language: Optional[str] = None,
        previous_language: Optional[str] = None,
        stt_provider: Optional[STTProvider] = None,
        tts_provider: Optional[TTSProvider] = None,
        orchestrator: Optional[AIOrchestrator] = None,
        synthesize_audio: bool = True,
    ) -> VoiceTurnResult:
        """Execute STT -> PostgreSQL user save -> AIOrchestrator -> PostgreSQL assistant save -> TTS."""
        stt = stt_provider or self.resolve_stt_provider()
        orch = orchestrator or self._get_orchestrator()

        # 1. Speech-to-Text outside any open DB transaction.
        #    Any STTProviderError from the initial pass propagates directly (never silently discarded).
        transcript_event = await stt.transcribe_audio(audio_bytes, stt_config)
        transcript_text = (transcript_event.text or "").strip()

        # 1b. Controlled single Urdu-specific STT retry (Nova-3 language='ur') when Auto/Mixed detection
        #     returns empty text or Devanagari/Hindi script on an Urdu-capable workspace.
        urdu_retry_used = False
        if (
            stt_config.language_hint is None
            and _should_retry_urdu_stt(
                transcript_text=transcript_text,
                stt_detected_language=transcript_event.language,
                language_priority=stt_config.language_priority,
                previous_language=previous_language,
                explicit_language=explicit_language,
            )
        ):
            urdu_retry_cfg = STTConfig(
                language_hint="ur",
                language_priority=stt_config.language_priority,
                encoding=stt_config.encoding,
                content_type=stt_config.content_type,
                sample_rate=stt_config.sample_rate,
                channels=stt_config.channels,
                model=stt_config.model,
                simulated_transcript=stt_config.simulated_transcript,
            )
            try:
                retry_event = await stt.transcribe_audio(audio_bytes, urdu_retry_cfg)
            except STTProviderError:
                raise
            except Exception as exc:
                logger.warning("Urdu STT fallback retry failed error=%s", type(exc).__name__)
                raise STTProviderError(
                    "Could not clearly transcribe spoken Urdu. Please speak again or select Urdu explicitly.",
                    provider_name=getattr(stt, "provider_name", "stt"),
                    status_code=502,
                    error_code="stt_urdu_retry_failed",
                ) from exc

            retry_text = (retry_event.text or "").strip()
            if retry_text and not contains_devanagari(retry_text):
                transcript_event = retry_event
                transcript_text = retry_text
                urdu_retry_used = True
            elif retry_text and contains_devanagari(retry_text):
                raise STTProviderError(
                    "Could not clearly transcribe spoken Urdu. Please speak again or select Urdu explicitly.",
                    provider_name=getattr(stt, "provider_name", "stt"),
                    status_code=422,
                    error_code="stt_urdu_retry_failed",
                )

        if not transcript_text:
            raise STTProviderError(
                "No speech was detected in the submitted audio.",
                provider_name=getattr(stt, "provider_name", "stt"),
                status_code=422,
                error_code="empty_transcript",
            )

        # Never persist or display Devanagari Hindi script when Urdu transcription failed cleanly
        if (
            contains_devanagari(transcript_text)
            and (explicit_language or "").strip().lower() != "en"
            and _business_supports_urdu(stt_config.language_priority, previous_language)
        ):
            raise STTProviderError(
                "Could not clearly transcribe spoken Urdu. Please speak again or select Urdu explicitly.",
                provider_name=getattr(stt, "provider_name", "stt"),
                status_code=422,
                error_code="stt_urdu_retry_failed",
            )

        # 2. Persist user turn & read recent history in short DB transaction
        recent_history: List[ChatMessage] = []
        async with self.session_factory() as db:
            db_config = await self.validate_voice_session_creation(db, business_id=business_id)
            effective_config = (
                AgentConfig.from_orm_model(db_config)
                if db_config is not None
                else AgentConfig(business_id=business_id)
            )
            prior_msgs = await self.conversation_repo.get_recent_messages(
                db=db,
                business_id=business_id,
                conversation_id=conversation_id,
                limit=16,
            )
            for m in prior_msgs:
                if m.role == MessageRole.USER.value:
                    recent_history.append(ChatMessage.user(m.content))
                elif m.role == MessageRole.ASSISTANT.value:
                    recent_history.append(ChatMessage.assistant(m.content))

            user_msg = await self.message_repo.create_message(
                db=db,
                conversation_id=conversation_id,
                business_id=business_id,
                role=MessageRole.USER.value,
                content=transcript_text,
                request_id=uuid.uuid4(),
            )
            await db.commit()
            await db.refresh(user_msg)
            user_msg_id = user_msg.id

        # 3. Resolve turn language consistently (Roman Urdu / Urdu / Hindi-STT / Mixed / English)
        resolved_language = resolve_voice_turn_language(
            transcript_text=transcript_text,
            stt_detected_language=transcript_event.language,
            explicit_language=explicit_language,
            previous_language=previous_language,
            language_priority=effective_config.language_priority,
            urdu_fallback_used=urdu_retry_used,
        )
        normalized_transcript_event = STTTranscriptEvent(
            text=transcript_text,
            is_final=transcript_event.is_final,
            language=resolved_language.value,
            confidence=transcript_event.confidence,
            is_speech_final=transcript_event.is_speech_final,
            provider=transcript_event.provider,
            metadata=dict(transcript_event.metadata),
        )

        # 4. Run shared AIOrchestrator on ChannelType.VOICE (Option A: FAQ + Lead + Booking)
        async with self.session_factory() as orch_db:
            turn_output: AgentTurnOutput = await orch.handle_turn(
                db=orch_db,
                turn_input=AgentTurnInput(
                    business_id=business_id,
                    conversation_id=conversation_id,
                    channel=ChannelType.VOICE,
                    message=transcript_text,
                    language=resolved_language,
                    history=recent_history,
                ),
                agent_config=effective_config,
            )

        spoken_reply = format_spoken_response(turn_output.response) or turn_output.response.strip()

        # 4. Persist assistant reply in short DB transaction
        async with self.session_factory() as save_db:
            assistant_msg = await self.message_repo.create_message(
                db=save_db,
                conversation_id=conversation_id,
                business_id=business_id,
                role=MessageRole.ASSISTANT.value,
                content=spoken_reply,
                reply_to_id=user_msg_id,
            )
            await self.conversation_repo.update_language(
                db=save_db,
                business_id=business_id,
                conversation_id=conversation_id,
                language=turn_output.language.value,
            )
            await save_db.commit()
            await save_db.refresh(assistant_msg)
            assistant_msg_id = assistant_msg.id

        # 5. Text-to-Speech outside any open DB transaction
        tts_result: Optional[TTSAudioResult] = None
        tts_error: Optional[str] = None
        if synthesize_audio:
            try:
                tts = tts_provider or self.resolve_tts_provider()
                effective_voice = normalize_and_validate_voice_id(voice_id or effective_config.voice_id)
                tts_result = await tts.synthesize(
                    TTSRequest(
                        text=spoken_reply,
                        voice_id=effective_voice,
                        language=turn_output.language.value,
                    )
                )
            except TTSProviderError as exc:
                tts_error = sanitize_voice_error_message(exc.message)
            except Exception as exc:
                logger.warning("Voice turn TTS failed error=%s", type(exc).__name__)
                tts_error = "Audio synthesis temporarily unavailable."

        return VoiceTurnResult(
            transcript=normalized_transcript_event,
            assistant_text=spoken_reply,
            language=turn_output.language,
            intent=turn_output.intent,
            agent=turn_output.agent,
            user_message_id=user_msg_id,
            assistant_message_id=assistant_msg_id,
            tts_result=tts_result,
            tts_error=tts_error,
            sources=list(turn_output.sources or []),
        )

    async def complete_voice_session(
        self,
        *,
        session_id: uuid.UUID,
        business_id: uuid.UUID,
        conversation_id: uuid.UUID,
        outcome: Optional[str] = None,
        redis_client: Optional[Any] = None,
    ) -> None:
        """Finalize voice conversation in PostgreSQL and release Redis ephemeral session/slot."""
        try:
            async with self.session_factory() as db:
                await self.conversation_repo.close_conversation(
                    db=db,
                    business_id=business_id,
                    conversation_id=conversation_id,
                    status=ConversationStatus.COMPLETED.value,
                    outcome=outcome[:100] if outcome else None,
                    ended_at=datetime.now(timezone.utc),
                )
                await db.commit()
        except Exception as exc:
            logger.warning(
                "Failed completing voice conversation session_id=%s error=%s",
                session_id,
                type(exc).__name__,
            )
        finally:
            await self.session_store.release_session(
                business_id=business_id,
                session_id=session_id,
                redis_client=redis_client,
            )


# Default singleton instance
voice_service = VoiceService()
