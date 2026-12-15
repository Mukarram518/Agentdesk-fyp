"""Pydantic schemas for Voice REST session creation and WebSocket messages (Phase 12)."""

from typing import List, Literal, Optional
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator


class VoiceSessionCreateRequest(BaseModel):
    """Request body for authenticated dashboard owner creating a voice simulator session."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    language: Optional[str] = Field(
        default=None,
        description="Optional initial language hint ('en', 'ur', 'mixed', or 'auto').",
    )

    @field_validator("language")
    @classmethod
    def validate_language(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip().lower()
        if not cleaned or cleaned == "auto":
            return None
        if cleaned not in ("en", "ur", "mixed"):
            raise ValueError("language must be 'en', 'ur', 'mixed', or 'auto'.")
        return cleaned


class VoiceSessionCreateResponse(BaseModel):
    """Sanitized response containing short-lived WebSocket token and safe tenant voice config."""

    model_config = ConfigDict(extra="forbid")

    session_id: uuid.UUID
    conversation_id: uuid.UUID
    ws_token: str
    ws_url: str
    expires_in_seconds: int
    voice_enabled: bool
    voice_id: Optional[str] = None
    tone: str
    greeting: Optional[str] = None
    language_priority: List[str]
    stt_provider: str
    tts_provider: str


ALLOWED_VOICE_ENCODINGS = frozenset(
    {"linear16", "opus", "mulaw", "alaw", "flac", "mp3", "ogg-opus", "webm-opus"}
)

ALLOWED_VOICE_CONTENT_TYPES = frozenset(
    {
        "audio/webm",
        "audio/webm;codecs=opus",
        "audio/ogg",
        "audio/ogg;codecs=opus",
        "audio/wav",
        "audio/x-wav",
        "audio/wave",
        "audio/mpeg",
        "audio/mp3",
        "audio/mp4",
        "audio/flac",
        "audio/l16",
        "audio/pcm",
        "application/octet-stream",
    }
)


class VoiceClientControlMessage(BaseModel):
    """Validated JSON control message sent by the browser over /ws/v1/voice."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    type: Literal["start", "utterance_end", "interrupt", "stop", "ping"]
    language: Optional[str] = None
    encoding: Optional[str] = Field(default=None, max_length=64)
    content_type: Optional[str] = Field(default=None, max_length=64)
    sample_rate: Optional[int] = Field(default=None, ge=8000, le=48000)
    simulated_transcript: Optional[str] = Field(default=None, max_length=2000)

    @field_validator("encoding")
    @classmethod
    def validate_encoding(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        if not isinstance(v, str) or any(ord(c) < 32 or ord(c) == 127 for c in v):
            raise ValueError("Invalid audio encoding format.")
        cleaned = v.strip().lower()
        if not cleaned:
            return None
        if len(cleaned) > 64 or cleaned not in ALLOWED_VOICE_ENCODINGS:
            raise ValueError("Unsupported voice audio encoding.")
        return cleaned

    @field_validator("content_type")
    @classmethod
    def validate_content_type(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        if not isinstance(v, str) or any(ord(c) < 32 or ord(c) == 127 for c in v):
            raise ValueError("Invalid audio content_type format.")
        cleaned = v.strip().lower()
        if not cleaned:
            return None
        normalized = ";".join(part.strip() for part in cleaned.split(";") if part.strip())
        if len(normalized) > 64 or normalized not in ALLOWED_VOICE_CONTENT_TYPES:
            raise ValueError("Unsupported voice audio content_type.")
        return normalized

    @field_validator("language")
    @classmethod
    def validate_language(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip().lower()
        if not cleaned:
            return None
        if cleaned not in ("en", "ur", "mixed", "auto"):
            raise ValueError("language must be 'en', 'ur', 'mixed', or 'auto'.")
        return cleaned
