"""REST and WebSocket endpoints for Phase 12 Voice Agent & Browser Simulator."""

from __future__ import annotations

import asyncio
from collections import deque
import json
import time
from typing import Any, Dict, Optional, Tuple

from fastapi import (
    APIRouter,
    Body,
    Depends,
    HTTPException,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.business import require_business_owner
from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import ServiceUnavailableError, VoiceDisabledError
from app.core.logging import logger
from app.core.rate_limit import (
    enforce_voice_session_rate_limit,
    enforce_voice_ws_handshake_rate_limit,
)
from app.core.voice_security import (
    VoiceOriginError,
    VoiceTokenConfigurationError,
    VoiceTokenError,
    sanitize_voice_error_message,
    validate_voice_ws_origin,
)
from app.models.business import Business
from app.models.business_member import BusinessMember
from app.providers.stt import MAX_STT_AUDIO_BYTES, STTConfig, STTProviderError
from app.schemas.voice import (
    VoiceClientControlMessage,
    VoiceSessionCreateRequest,
    VoiceSessionCreateResponse,
)
from app.services.voice_service import (
    VoiceConcurrencyError,
    VoiceService,
    VoiceSessionAuthError,
    voice_service,
)

router = APIRouter()
ws_router = APIRouter()

_SILENT_PCM_STUB = b"\x00\x00\x00\x00"


@router.post(
    "/session",
    response_model=VoiceSessionCreateResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an authenticated tenant-scoped voice simulator session",
)
async def create_voice_session(
    payload: Optional[VoiceSessionCreateRequest] = Body(default=None),
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
    service: VoiceService = Depends(lambda: voice_service),
) -> VoiceSessionCreateResponse:
    """Create a voice conversation and mint a short-lived single-use WebSocket token."""
    business, membership = business_and_member
    await enforce_voice_session_rate_limit(membership.user_id, business.id)

    try:
        return await service.create_voice_session(
            db,
            business_id=business.id,
            user_id=membership.user_id,
            requested_language=payload.language if payload else None,
        )
    except VoiceDisabledError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=exc.message,
        ) from exc
    except VoiceConcurrencyError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=exc.message,
        ) from exc
    except (VoiceTokenConfigurationError, ServiceUnavailableError) as exc:
        logger.error("Voice session creation unavailable error=%s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Voice simulator service is temporarily unavailable.",
        ) from exc


def _extract_ws_token(websocket: WebSocket) -> Optional[str]:
    token = websocket.query_params.get("token")
    if token and token.strip():
        return token.strip()
    auth_header = websocket.headers.get("authorization")
    if auth_header and auth_header.strip():
        parts = auth_header.strip().split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
            return parts[1].strip()
    return None


@ws_router.websocket("/ws/v1/voice")
async def voice_websocket_gateway(websocket: WebSocket) -> None:
    """Authenticated WebSocket gateway for browser voice simulator turns."""
    settings = get_settings()

    # 1. Explicit WebSocket Origin validation before accept()
    try:
        validate_voice_ws_origin(websocket.headers.get("origin"))
    except VoiceOriginError:
        logger.warning("Rejected voice WebSocket connection due to disallowed or missing Origin.")
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    # 1b. Pre-accept IP handshake rate limit
    try:
        await enforce_voice_ws_handshake_rate_limit(websocket)
    except HTTPException:
        logger.warning("Rejected voice WebSocket connection due to handshake rate limit.")
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    # 2. Extract and verify short-lived single-use WS token + tenant/user/voice state before accept()
    ws_token = _extract_ws_token(websocket)
    if not ws_token:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    try:
        handshake = await voice_service.verify_and_consume_ws_handshake(ws_token=ws_token)
    except (
        VoiceTokenError,
        VoiceSessionAuthError,
        VoiceDisabledError,
        VoiceTokenConfigurationError,
        ServiceUnavailableError,
    ) as exc:
        logger.warning("Rejected voice WebSocket handshake reason=%s", type(exc).__name__)
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    except Exception as exc:
        logger.error("Unexpected voice WebSocket handshake failure error=%s", type(exc).__name__)
        await websocket.close(code=status.WS_1011_INTERNAL_ERROR)
        return

    await websocket.accept()

    session_id = handshake.token_payload.session_id
    business_id = handshake.token_payload.business_id
    conversation_id = handshake.token_payload.conversation_id

    max_duration = int(getattr(settings, "VOICE_WS_MAX_DURATION_SECONDS", 600))
    idle_timeout = int(getattr(settings, "VOICE_WS_IDLE_TIMEOUT_SECONDS", 60))
    max_msg_bytes = int(getattr(settings, "VOICE_WS_MAX_MESSAGE_BYTES", 65536))
    max_session_audio = int(getattr(settings, "VOICE_WS_MAX_AUDIO_BYTES_PER_SESSION", 10_485_760))
    max_frames_per_sec = int(getattr(settings, "VOICE_WS_MAX_FRAMES_PER_SECOND", 50))
    max_turns_per_minute = int(getattr(settings, "VOICE_WS_MAX_TURNS_PER_MINUTE", 12))
    max_turns_per_session = int(getattr(settings, "VOICE_WS_MAX_TURNS_PER_SESSION", 40))
    stt_provider_name = str(getattr(settings, "STT_PROVIDER", "mock") or "mock").strip().lower()
    tts_provider_name = str(getattr(settings, "TTS_PROVIDER", "mock") or "mock").strip().lower()

    send_lock = asyncio.Lock()
    ws_open = True
    started_at_mono = time.monotonic()
    last_activity_mono = started_at_mono
    frame_timestamps: deque[float] = deque()
    turn_timestamps: deque[float] = deque()
    turn_count = 0
    greeted = False
    end_reason = "client_disconnect"
    total_audio_bytes = 0
    utterance_buffer = bytearray()
    active_language: Optional[str] = handshake.session_state.language
    language_mode: str = getattr(handshake.session_state, "language_mode", "auto") or "auto"
    explicit_language: Optional[str] = getattr(handshake.session_state, "preferred_language", None)
    session_turn_language: Optional[str] = (
        explicit_language if language_mode == "explicit" else None
    )
    active_encoding: Optional[str] = None
    active_content_type: str = "audio/webm"
    active_sample_rate: int = 16000
    pending_sim_transcript: Optional[str] = None
    active_turn_task: Optional[asyncio.Task[None]] = None

    async def safe_send_json(payload: Dict[str, Any]) -> None:
        nonlocal ws_open
        if not ws_open:
            return
        async with send_lock:
            if not ws_open:
                return
            try:
                await websocket.send_json(payload)
            except Exception:
                ws_open = False

    async def safe_send_audio_response(
        *,
        audio_bytes: bytes,
        content_type: str,
        voice_id: str,
        duration_ms: Optional[int],
    ) -> None:
        nonlocal ws_open
        if not ws_open or not audio_bytes:
            return
        async with send_lock:
            if not ws_open:
                return
            try:
                await websocket.send_json(
                    {
                        "type": "audio_start",
                        "content_type": content_type,
                        "voice_id": voice_id,
                        "duration_ms": duration_ms,
                    }
                )
                await websocket.send_bytes(audio_bytes)
                await websocket.send_json({"type": "audio_end"})
            except Exception:
                ws_open = False

    async def cancel_active_turn() -> None:
        nonlocal active_turn_task
        if active_turn_task is not None and not active_turn_task.done():
            active_turn_task.cancel()
            try:
                await active_turn_task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
        active_turn_task = None

    async def run_greeting_task(req_language: Optional[str]) -> None:
        try:
            greeting_res = await voice_service.synthesize_greeting(
                business_id=business_id,
                conversation_id=conversation_id,
                greeting=handshake.greeting,
                voice_id=handshake.voice_id,
                language_priority=handshake.language_priority,
                requested_language=req_language,
            )
            await safe_send_json(
                {
                    "type": "assistant_text",
                    "text": greeting_res.text,
                    "language": greeting_res.language,
                    "agent": "voice",
                    "intent": "general",
                    "is_greeting": True,
                }
            )
            if greeting_res.tts_result is not None:
                await safe_send_audio_response(
                    audio_bytes=greeting_res.tts_result.audio_bytes,
                    content_type=greeting_res.tts_result.content_type,
                    voice_id=greeting_res.tts_result.voice_id,
                    duration_ms=greeting_res.tts_result.duration_ms,
                )
            elif greeting_res.tts_error:
                await safe_send_json(
                    {
                        "type": "error",
                        "code": "tts_unavailable",
                        "message": greeting_res.tts_error,
                        "recoverable": True,
                    }
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Greeting task error session_id=%s err=%s", session_id, type(exc).__name__)
            await safe_send_json(
                {
                    "type": "error",
                    "code": "greeting_error",
                    "message": "Unable to play initial voice greeting.",
                    "recoverable": True,
                }
            )

    async def run_turn_task(
        *,
        turn_audio: bytes,
        turn_stt_language: Optional[str],
        turn_explicit_language: Optional[str],
        turn_previous_language: Optional[str],
        turn_encoding: Optional[str],
        turn_content_type: str,
        turn_sample_rate: int,
        turn_sim_transcript: Optional[str],
    ) -> None:
        nonlocal active_language, session_turn_language
        try:
            stt_cfg = STTConfig(
                language_hint=turn_stt_language,
                language_priority=tuple(handshake.language_priority or ("en", "ur")),
                encoding=turn_encoding,
                content_type=turn_content_type,
                sample_rate=turn_sample_rate,
                simulated_transcript=(
                    turn_sim_transcript if stt_provider_name == "mock" else None
                ),
            )
            turn_res = await voice_service.process_voice_turn(
                business_id=business_id,
                conversation_id=conversation_id,
                audio_bytes=turn_audio,
                stt_config=stt_cfg,
                voice_id=handshake.voice_id,
                explicit_language=turn_explicit_language,
                previous_language=turn_previous_language,
            )
            resolved_lang = turn_res.language.value
            active_language = resolved_lang
            session_turn_language = resolved_lang
            await voice_service.session_store.update_session_state(
                session_id,
                language=resolved_lang,
                language_mode=language_mode,
                preferred_language=explicit_language,
                ttl_seconds=max_duration,
            )
            await safe_send_json(
                {
                    "type": "transcript",
                    "text": turn_res.transcript.text,
                    "is_final": True,
                    "language": resolved_lang,
                }
            )
            await safe_send_json(
                {
                    "type": "assistant_text",
                    "text": turn_res.assistant_text,
                    "language": turn_res.language.value,
                    "agent": turn_res.agent.value,
                    "intent": turn_res.intent.value,
                }
            )
            if turn_res.tts_result is not None:
                await safe_send_audio_response(
                    audio_bytes=turn_res.tts_result.audio_bytes,
                    content_type=turn_res.tts_result.content_type,
                    voice_id=turn_res.tts_result.voice_id,
                    duration_ms=turn_res.tts_result.duration_ms,
                )
            elif turn_res.tts_error:
                await safe_send_json(
                    {
                        "type": "error",
                        "code": "tts_unavailable",
                        "message": turn_res.tts_error,
                        "recoverable": True,
                    }
                )
        except asyncio.CancelledError:
            raise
        except STTProviderError as exc:
            await safe_send_json(
                {
                    "type": "error",
                    "code": exc.error_code,
                    "message": sanitize_voice_error_message(exc.message),
                    "recoverable": True,
                }
            )
        except VoiceDisabledError as exc:
            await safe_send_json(
                {
                    "type": "error",
                    "code": "voice_disabled",
                    "message": exc.message,
                    "recoverable": False,
                }
            )
        except Exception as exc:
            logger.error("Voice turn failed session_id=%s err=%s", session_id, type(exc).__name__)
            await safe_send_json(
                {
                    "type": "error",
                    "code": "voice_turn_error",
                    "message": "Could not process voice turn. Please try speaking again.",
                    "recoverable": True,
                }
            )

    try:
        await safe_send_json(
            {
                "type": "session_started",
                "session_id": str(session_id),
                "conversation_id": str(conversation_id),
                "language": active_language,
                "voice_id": handshake.voice_id,
                "stt_provider": stt_provider_name,
                "tts_provider": tts_provider_name,
                "max_duration_seconds": max_duration,
                "idle_timeout_seconds": idle_timeout,
            }
        )

        while ws_open:
            now_mono = time.monotonic()
            elapsed = now_mono - started_at_mono
            remaining_session = max_duration - elapsed
            if remaining_session <= 0:
                end_reason = "max_duration_exceeded"
                await safe_send_json(
                    {
                        "type": "error",
                        "code": "session_max_duration",
                        "message": "Maximum voice session duration reached.",
                        "recoverable": False,
                    }
                )
                break

            remaining_idle = float(idle_timeout) - (now_mono - last_activity_mono)
            if remaining_idle <= 0:
                end_reason = "idle_timeout"
                await safe_send_json(
                    {
                        "type": "error",
                        "code": "session_idle_timeout",
                        "message": "Voice session closed due to inactivity.",
                        "recoverable": False,
                    }
                )
                break

            recv_timeout = min(remaining_idle, float(remaining_session))
            try:
                frame = await asyncio.wait_for(websocket.receive(), timeout=recv_timeout)
            except asyncio.TimeoutError:
                if (time.monotonic() - started_at_mono) >= max_duration:
                    end_reason = "max_duration_exceeded"
                    code, msg = "session_max_duration", "Maximum voice session duration reached."
                else:
                    end_reason = "idle_timeout"
                    code, msg = "session_idle_timeout", "Voice session closed due to inactivity."
                await safe_send_json(
                    {"type": "error", "code": code, "message": msg, "recoverable": False}
                )
                break

            frame_type = frame.get("type")
            if frame_type == "websocket.disconnect":
                end_reason = "client_disconnect"
                break

            frame_now = time.monotonic()
            while frame_timestamps and (frame_now - frame_timestamps[0]) >= 1.0:
                frame_timestamps.popleft()
            if len(frame_timestamps) >= max_frames_per_sec:
                await safe_send_json(
                    {
                        "type": "error",
                        "code": "rate_limit_exceeded",
                        "message": "Voice connection exceeded frame rate limit.",
                        "recoverable": False,
                    }
                )
                end_reason = "rate_limit_exceeded"
                break
            frame_timestamps.append(frame_now)

            binary_data = frame.get("bytes")
            text_data = frame.get("text")

            if binary_data is not None:
                if len(binary_data) > max_msg_bytes:
                    await safe_send_json(
                        {
                            "type": "error",
                            "code": "frame_too_large",
                            "message": f"Audio chunk exceeds {max_msg_bytes} byte limit.",
                            "recoverable": False,
                        }
                    )
                    end_reason = "frame_too_large"
                    break
                if total_audio_bytes + len(binary_data) > max_session_audio:
                    await safe_send_json(
                        {
                            "type": "error",
                            "code": "session_audio_limit_exceeded",
                            "message": "Maximum session audio volume exceeded.",
                            "recoverable": False,
                        }
                    )
                    end_reason = "audio_limit_exceeded"
                    break
                if len(utterance_buffer) + len(binary_data) > MAX_STT_AUDIO_BYTES:
                    utterance_buffer.clear()
                    await safe_send_json(
                        {
                            "type": "error",
                            "code": "utterance_too_large",
                            "message": "Spoken turn exceeded maximum audio buffer.",
                            "recoverable": True,
                        }
                    )
                    continue
                last_activity_mono = frame_now
                total_audio_bytes += len(binary_data)
                utterance_buffer.extend(binary_data)
                continue

            if text_data is not None:
                if len(text_data.encode("utf-8")) > max_msg_bytes:
                    await safe_send_json(
                        {
                            "type": "error",
                            "code": "frame_too_large",
                            "message": "Control message exceeds maximum size limit.",
                            "recoverable": False,
                        }
                    )
                    end_reason = "frame_too_large"
                    break
                try:
                    raw_obj = json.loads(text_data)
                    ctrl = VoiceClientControlMessage.model_validate(raw_obj)
                except (ValueError, ValidationError):
                    await safe_send_json(
                        {
                            "type": "error",
                            "code": "invalid_message",
                            "message": "Invalid voice WebSocket control message format.",
                            "recoverable": True,
                        }
                    )
                    continue

                if ctrl.type == "ping":
                    await safe_send_json({"type": "pong"})
                    continue

                last_activity_mono = frame_now

                if ctrl.type == "start":
                    if ctrl.language == "auto":
                        language_mode = "auto"
                        explicit_language = None
                        session_turn_language = None
                    elif ctrl.language in ("en", "ur", "mixed"):
                        language_mode = "explicit"
                        explicit_language = ctrl.language
                        active_language = ctrl.language
                        session_turn_language = ctrl.language
                    if ctrl.encoding:
                        active_encoding = ctrl.encoding
                    if ctrl.content_type:
                        active_content_type = ctrl.content_type
                    if ctrl.sample_rate:
                        active_sample_rate = ctrl.sample_rate
                    if ctrl.simulated_transcript and stt_provider_name == "mock":
                        pending_sim_transcript = ctrl.simulated_transcript
                    utterance_buffer.clear()
                    if not greeted:
                        greeted = True
                        await cancel_active_turn()
                        active_turn_task = asyncio.create_task(run_greeting_task(active_language))
                    continue

                if ctrl.type == "interrupt":
                    await cancel_active_turn()
                    utterance_buffer.clear()
                    await safe_send_json({"type": "interrupted"})
                    continue

                if ctrl.type == "stop":
                    end_reason = "stopped_by_client"
                    await cancel_active_turn()
                    break

                if ctrl.type == "utterance_end":
                    if ctrl.language == "auto":
                        if language_mode == "explicit":
                            session_turn_language = None
                        language_mode = "auto"
                        explicit_language = None
                    elif ctrl.language in ("en", "ur", "mixed"):
                        language_mode = "explicit"
                        explicit_language = ctrl.language
                        active_language = ctrl.language
                        session_turn_language = ctrl.language
                    if ctrl.encoding:
                        active_encoding = ctrl.encoding
                    if ctrl.content_type:
                        active_content_type = ctrl.content_type
                    if ctrl.sample_rate:
                        active_sample_rate = ctrl.sample_rate
                    sim_text = (
                        ctrl.simulated_transcript or pending_sim_transcript
                        if stt_provider_name == "mock"
                        else None
                    )
                    pending_sim_transcript = None
                    audio_snapshot = bytes(utterance_buffer)
                    utterance_buffer.clear()

                    if not audio_snapshot:
                        if stt_provider_name == "mock" and sim_text:
                            audio_snapshot = _SILENT_PCM_STUB
                        else:
                            await safe_send_json(
                                {
                                    "type": "error",
                                    "code": "no_audio_captured",
                                    "message": "No microphone audio was received for this turn.",
                                    "recoverable": True,
                                }
                            )
                            continue

                    if language_mode == "explicit" and explicit_language in ("en", "ur"):
                        stt_lang_hint = explicit_language
                    else:
                        # Auto and Mixed modes use auto-detection on each turn so English, Urdu,
                        # and Roman Urdu turns can switch freely without forcing Urdu phonetics on English.
                        stt_lang_hint = None

                    if turn_count >= max_turns_per_session:
                        await cancel_active_turn()
                        await safe_send_json(
                            {
                                "type": "error",
                                "code": "session_turn_limit_exceeded",
                                "message": "Maximum voice turns reached for this session.",
                                "recoverable": False,
                            }
                        )
                        end_reason = "turn_limit_exceeded"
                        break

                    turn_now = time.monotonic()
                    while turn_timestamps and (turn_now - turn_timestamps[0]) >= 60.0:
                        turn_timestamps.popleft()
                    if len(turn_timestamps) >= max_turns_per_minute:
                        await safe_send_json(
                            {
                                "type": "error",
                                "code": "turn_rate_limited",
                                "message": "Too many voice turns. Please wait briefly before speaking again.",
                                "recoverable": True,
                            }
                        )
                        continue

                    turn_count += 1
                    turn_timestamps.append(turn_now)

                    await cancel_active_turn()
                    active_turn_task = asyncio.create_task(
                        run_turn_task(
                            turn_audio=audio_snapshot,
                            turn_stt_language=stt_lang_hint,
                            turn_explicit_language=explicit_language,
                            turn_previous_language=session_turn_language,
                            turn_encoding=active_encoding,
                            turn_content_type=active_content_type,
                            turn_sample_rate=active_sample_rate,
                            turn_sim_transcript=sim_text,
                        )
                    )

    except WebSocketDisconnect:
        end_reason = "client_disconnect"
    except Exception as exc:
        logger.error("Voice WebSocket unexpected error session_id=%s err=%s", session_id, type(exc).__name__)
        end_reason = "server_error"
    finally:
        await cancel_active_turn()
        await safe_send_json(
            {
                "type": "session_ended",
                "session_id": str(session_id),
                "conversation_id": str(conversation_id),
                "reason": end_reason,
            }
        )
        ws_open = False
        try:
            await websocket.close()
        except Exception:
            pass
        await voice_service.complete_voice_session(
            session_id=session_id,
            business_id=business_id,
            conversation_id=conversation_id,
            outcome=end_reason,
        )
