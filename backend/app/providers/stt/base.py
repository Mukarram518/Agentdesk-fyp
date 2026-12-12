"""Abstract Speech-to-Text (STT) provider interfaces and typed models (Phase 12 Stage 1)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Dict, Optional, Tuple

from app.core.exceptions import AgentDeskException, ConfigurationError
from app.core.voice_security import sanitize_voice_error_message

MAX_STT_AUDIO_BYTES = 10 * 1024 * 1024  # 10 MB safety limit per utterance


class STTProviderError(AgentDeskException):
    """Base exception for STT provider failures with automatic secret redaction."""

    def __init__(
        self,
        message: str = "Speech-to-text provider error.",
        *,
        provider_name: Optional[str] = None,
        status_code: int = 502,
        error_code: str = "stt_provider_error",
    ) -> None:
        clean_msg = sanitize_voice_error_message(message)
        super().__init__(clean_msg, status_code=status_code)
        self.message = clean_msg
        self.provider_name = provider_name
        self.error_code = error_code


class STTConfigurationError(ConfigurationError, STTProviderError, ValueError):
    """Raised when STT provider selection or credentials are missing/invalid."""

    def __init__(
        self,
        message: str = "Speech-to-text provider is not properly configured.",
        *,
        provider_name: Optional[str] = None,
    ) -> None:
        clean_msg = sanitize_voice_error_message(message)
        ConfigurationError.__init__(self, clean_msg)
        self.message = clean_msg
        self.provider_name = provider_name
        self.error_code = "stt_configuration_error"


class STTValidationError(STTProviderError, ValueError):
    """Raised when STT audio input or session configuration is invalid."""

    def __init__(
        self,
        message: str = "Invalid audio input for speech recognition.",
        *,
        provider_name: Optional[str] = None,
    ) -> None:
        super().__init__(
            message,
            provider_name=provider_name,
            status_code=400,
            error_code="stt_validation_error",
        )


class STTAuthenticationError(STTProviderError):
    """Raised when STT API authentication fails (401/403)."""

    def __init__(
        self,
        message: str = "Speech-to-text authentication failed.",
        *,
        provider_name: Optional[str] = None,
    ) -> None:
        super().__init__(
            message,
            provider_name=provider_name,
            status_code=401,
            error_code="stt_authentication_error",
        )


class STTRateLimitError(STTProviderError):
    """Raised when STT provider enforces rate limits (429)."""

    def __init__(
        self,
        message: str = "Speech-to-text provider rate limit exceeded.",
        *,
        provider_name: Optional[str] = None,
        retry_after: Optional[float] = None,
    ) -> None:
        super().__init__(
            message,
            provider_name=provider_name,
            status_code=429,
            error_code="stt_rate_limit",
        )
        self.retry_after = retry_after


class STTTimeoutError(STTProviderError):
    """Raised when an STT request or stream times out."""

    def __init__(
        self,
        message: str = "Speech-to-text request timed out.",
        *,
        provider_name: Optional[str] = None,
    ) -> None:
        super().__init__(
            message,
            provider_name=provider_name,
            status_code=504,
            error_code="stt_timeout",
        )


class STTUnavailableError(STTProviderError):
    """Raised when STT upstream service is unreachable or returns 5xx."""

    def __init__(
        self,
        message: str = "Speech-to-text service is temporarily unavailable.",
        *,
        provider_name: Optional[str] = None,
    ) -> None:
        super().__init__(
            message,
            provider_name=provider_name,
            status_code=503,
            error_code="stt_unavailable",
        )


class STTResponseError(STTProviderError):
    """Raised when STT returns malformed or unparseable responses."""

    def __init__(
        self,
        message: str = "Speech-to-text provider returned an invalid response.",
        *,
        provider_name: Optional[str] = None,
    ) -> None:
        super().__init__(
            message,
            provider_name=provider_name,
            status_code=502,
            error_code="stt_invalid_response",
        )


@dataclass(frozen=True)
class STTConfig:
    """Normalized speech-recognition configuration independent of provider SDKs."""

    language_hint: Optional[str] = None
    language_priority: Tuple[str, ...] = ("en", "ur")
    encoding: Optional[str] = None
    content_type: str = "audio/webm"
    sample_rate: int = 16000
    channels: int = 1
    model: Optional[str] = None
    simulated_transcript: Optional[str] = None

    def __post_init__(self) -> None:
        if self.sample_rate <= 0:
            raise STTValidationError("sample_rate must be positive.")
        if self.channels not in (1, 2):
            raise STTValidationError("channels must be 1 or 2.")
        if self.language_hint is not None:
            cleaned = self.language_hint.strip().lower()
            if cleaned not in ("en", "ur", "mixed"):
                raise STTValidationError("language_hint must be 'en', 'ur', or 'mixed'.")
            object.__setattr__(self, "language_hint", cleaned)


@dataclass(frozen=True)
class STTTranscriptEvent:
    """Normalized interim or final transcript event emitted by an STTProvider."""

    text: str
    is_final: bool = True
    language: Optional[str] = None
    confidence: Optional[float] = None
    is_speech_final: bool = True
    provider: str = "unknown"
    metadata: Dict[str, Any] = field(default_factory=dict)


class STTSession(ABC):
    """Active streaming speech-recognition session interface."""

    @abstractmethod
    async def send_audio(self, chunk: bytes) -> None:
        """Forward a raw audio chunk to the active STT stream."""

    @abstractmethod
    async def finalize(self) -> Optional[STTTranscriptEvent]:
        """Signal end of current customer utterance and flush final transcript if buffered."""

    @abstractmethod
    def receive_transcripts(self) -> AsyncIterator[STTTranscriptEvent]:
        """Async iterator yielding interim and final transcript events."""

    @abstractmethod
    async def close(self) -> None:
        """Close the STT stream and release upstream connections."""


class STTProvider(ABC):
    """Abstract interface implemented by MockSTTProvider and DeepgramSTTProvider."""

    provider_name: str = "base"

    @abstractmethod
    async def open_session(self, config: STTConfig) -> STTSession:
        """Open a stateful streaming STT session."""

    @abstractmethod
    async def transcribe_audio(
        self,
        audio: bytes,
        config: STTConfig,
    ) -> STTTranscriptEvent:
        """Transcribe a complete buffered audio utterance."""
