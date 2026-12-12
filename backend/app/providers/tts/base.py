"""Abstract Text-to-Speech (TTS) provider interfaces and typed models (Phase 12 Stage 1)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import AsyncIterator, Dict, Optional

from app.core.exceptions import AgentDeskException, ConfigurationError
from app.core.voice_security import (
    normalize_and_validate_voice_id,
    sanitize_voice_error_message,
)

MAX_TTS_TEXT_LENGTH = 4096
MAX_TTS_AUDIO_BYTES = 10 * 1024 * 1024  # 10 MB upper safety bound


class TTSProviderError(AgentDeskException):
    """Base exception for TTS provider failures with automatic secret redaction."""

    def __init__(
        self,
        message: str = "Text-to-speech provider error.",
        *,
        provider_name: Optional[str] = None,
        status_code: int = 502,
        error_code: str = "tts_provider_error",
    ) -> None:
        clean_msg = sanitize_voice_error_message(message)
        super().__init__(clean_msg, status_code=status_code)
        self.message = clean_msg
        self.provider_name = provider_name
        self.error_code = error_code


class TTSConfigurationError(ConfigurationError, TTSProviderError, ValueError):
    """Raised when TTS provider selection or credentials are missing/invalid."""

    def __init__(
        self,
        message: str = "Text-to-speech provider is not properly configured.",
        *,
        provider_name: Optional[str] = None,
    ) -> None:
        clean_msg = sanitize_voice_error_message(message)
        ConfigurationError.__init__(self, clean_msg)
        self.message = clean_msg
        self.provider_name = provider_name
        self.error_code = "tts_configuration_error"


class TTSValidationError(TTSProviderError, ValueError):
    """Raised when TTS text, language, or voice_id validation fails."""

    def __init__(
        self,
        message: str = "Invalid text-to-speech request parameters.",
        *,
        provider_name: Optional[str] = None,
    ) -> None:
        super().__init__(
            message,
            provider_name=provider_name,
            status_code=400,
            error_code="tts_validation_error",
        )


class TTSAuthenticationError(TTSProviderError):
    """Raised when TTS API authentication fails (401/403)."""

    def __init__(
        self,
        message: str = "Text-to-speech authentication failed.",
        *,
        provider_name: Optional[str] = None,
    ) -> None:
        super().__init__(
            message,
            provider_name=provider_name,
            status_code=401,
            error_code="tts_authentication_error",
        )


class TTSRateLimitError(TTSProviderError):
    """Raised when TTS upstream provider enforces rate limits (429)."""

    def __init__(
        self,
        message: str = "Text-to-speech provider rate limit exceeded.",
        *,
        provider_name: Optional[str] = None,
        retry_after: Optional[float] = None,
    ) -> None:
        super().__init__(
            message,
            provider_name=provider_name,
            status_code=429,
            error_code="tts_rate_limit",
        )
        self.retry_after = retry_after


class TTSTimeoutError(TTSProviderError):
    """Raised when a TTS synthesis request times out."""

    def __init__(
        self,
        message: str = "Text-to-speech synthesis request timed out.",
        *,
        provider_name: Optional[str] = None,
    ) -> None:
        super().__init__(
            message,
            provider_name=provider_name,
            status_code=504,
            error_code="tts_timeout",
        )


class TTSUnavailableError(TTSProviderError):
    """Raised when TTS service is unreachable or returns 5xx."""

    def __init__(
        self,
        message: str = "Text-to-speech service is temporarily unavailable.",
        *,
        provider_name: Optional[str] = None,
    ) -> None:
        super().__init__(
            message,
            provider_name=provider_name,
            status_code=503,
            error_code="tts_unavailable",
        )


class TTSResponseError(TTSProviderError):
    """Raised when TTS returns empty or invalid audio responses."""

    def __init__(
        self,
        message: str = "Text-to-speech provider returned an invalid response.",
        *,
        provider_name: Optional[str] = None,
    ) -> None:
        super().__init__(
            message,
            provider_name=provider_name,
            status_code=502,
            error_code="tts_invalid_response",
        )


@dataclass(frozen=True)
class TTSRequest:
    """Normalized synthesis request independent of provider SDKs."""

    text: str
    voice_id: Optional[str] = None
    language: Optional[str] = None
    model_id: Optional[str] = None
    output_format: str = "mp3_44100_128"

    def __post_init__(self) -> None:
        if not isinstance(self.text, str) or not self.text.strip():
            raise TTSValidationError("TTS text must be a non-empty string.")
        cleaned_text = self.text.strip()
        if len(cleaned_text) > MAX_TTS_TEXT_LENGTH:
            raise TTSValidationError(
                f"TTS text cannot exceed {MAX_TTS_TEXT_LENGTH} characters."
            )
        object.__setattr__(self, "text", cleaned_text)

        if self.voice_id is not None:
            try:
                normalized_voice = normalize_and_validate_voice_id(self.voice_id)
            except ValueError as exc:
                raise TTSValidationError(str(exc)) from exc
            object.__setattr__(self, "voice_id", normalized_voice)

        if self.language is not None:
            lang = self.language.strip().lower()
            if lang not in ("en", "ur", "mixed"):
                raise TTSValidationError("language must be 'en', 'ur', or 'mixed'.")
            object.__setattr__(self, "language", lang)


@dataclass(frozen=True)
class TTSAudioResult:
    """Synthesized audio payload and metadata."""

    audio_bytes: bytes
    content_type: str
    voice_id: str
    provider: str
    sample_rate_hz: Optional[int] = None
    duration_ms: Optional[int] = None
    metadata: Dict[str, str] = field(default_factory=dict)


class TTSProvider(ABC):
    """Abstract interface implemented by MockTTSProvider and ElevenLabsTTSProvider."""

    provider_name: str = "base"

    @abstractmethod
    async def synthesize(self, request: TTSRequest) -> TTSAudioResult:
        """Synthesize spoken audio bytes for a single assistant response."""

    @abstractmethod
    async def stream_synthesize(self, request: TTSRequest) -> AsyncIterator[bytes]:
        """Yield synthesized audio chunks suitable for progressive WebSocket delivery."""
