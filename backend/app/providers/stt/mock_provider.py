"""Deterministic offline MockSTTProvider for zero-credential development and tests."""

from __future__ import annotations

import asyncio
from typing import AsyncIterator, Optional

from app.providers.stt.base import (
    MAX_STT_AUDIO_BYTES,
    STTAuthenticationError,
    STTConfig,
    STTProvider,
    STTRateLimitError,
    STTResponseError,
    STTSession,
    STTTimeoutError,
    STTTranscriptEvent,
    STTUnavailableError,
    STTValidationError,
)


def _raise_for_failure_mode(
    provider_name: str,
    failure_mode: Optional[str],
    failure_message: Optional[str],
) -> None:
    if not failure_mode:
        return
    mode = failure_mode.strip().lower()
    if mode == "auth":
        raise STTAuthenticationError(
            failure_message or "Mock STT authentication failed.",
            provider_name=provider_name,
        )
    if mode == "rate_limit":
        raise STTRateLimitError(
            failure_message or "Mock STT rate limit exceeded.",
            provider_name=provider_name,
            retry_after=2.0,
        )
    if mode == "timeout":
        raise STTTimeoutError(
            failure_message or "Mock STT request timed out.",
            provider_name=provider_name,
        )
    if mode == "unavailable":
        raise STTUnavailableError(
            failure_message or "Mock STT service unavailable.",
            provider_name=provider_name,
        )
    if mode == "validation":
        raise STTValidationError(
            failure_message or "Mock STT validation failed.",
            provider_name=provider_name,
        )
    raise STTResponseError(
        failure_message or "Mock STT returned invalid response.",
        provider_name=provider_name,
    )


def _resolve_mock_transcript_text(config: STTConfig) -> tuple[str, str]:
    if config.simulated_transcript and config.simulated_transcript.strip():
        lang = config.language_hint or (
            config.language_priority[0] if config.language_priority else "en"
        )
        return config.simulated_transcript.strip(), lang

    lang = config.language_hint or (
        config.language_priority[0] if config.language_priority else "en"
    )
    if lang == "ur":
        return "آپ کے کاروبار کے اوقات کیا ہیں؟", "ur"
    if lang == "mixed":
        return "Assalam o Alaikum, aap ki timings aur pricing kya hain?", "mixed"
    return "Hello, what are your business hours and services?", "en"


class MockSTTSession(STTSession):
    """In-memory streaming STT session emitting deterministic interim/final transcripts."""

    def __init__(
        self,
        config: STTConfig,
        *,
        provider_name: str = "mock",
        failure_mode: Optional[str] = None,
        failure_message: Optional[str] = None,
    ) -> None:
        self._config = config
        self._provider_name = provider_name
        self._failure_mode = failure_mode
        self._failure_message = failure_message
        self._buffer = bytearray()
        self._closed = False
        self._queue: asyncio.Queue[Optional[STTTranscriptEvent]] = asyncio.Queue()

    async def send_audio(self, chunk: bytes) -> None:
        if self._closed:
            raise STTValidationError(
                "Cannot send audio to a closed STT session.",
                provider_name=self._provider_name,
            )
        if not isinstance(chunk, (bytes, bytearray)) or len(chunk) == 0:
            raise STTValidationError(
                "Audio chunk must be non-empty bytes.",
                provider_name=self._provider_name,
            )
        _raise_for_failure_mode(self._provider_name, self._failure_mode, self._failure_message)
        if len(self._buffer) + len(chunk) > MAX_STT_AUDIO_BYTES:
            raise STTValidationError(
                "Audio stream exceeds maximum allowed size.",
                provider_name=self._provider_name,
            )
        self._buffer.extend(chunk)
        text, lang = _resolve_mock_transcript_text(self._config)
        preview = text.split(" ", 1)[0]
        await self._queue.put(
            STTTranscriptEvent(
                text=preview,
                is_final=False,
                language=lang,
                confidence=0.82,
                is_speech_final=False,
                provider=self._provider_name,
            )
        )

    async def finalize(self) -> Optional[STTTranscriptEvent]:
        if self._closed:
            return None
        _raise_for_failure_mode(self._provider_name, self._failure_mode, self._failure_message)
        if len(self._buffer) == 0 and not self._config.simulated_transcript:
            return None
        self._buffer.clear()
        text, lang = _resolve_mock_transcript_text(self._config)
        event = STTTranscriptEvent(
            text=text,
            is_final=True,
            language=lang,
            confidence=0.98,
            is_speech_final=True,
            provider=self._provider_name,
        )
        await self._queue.put(event)
        return event

    async def receive_transcripts(self) -> AsyncIterator[STTTranscriptEvent]:
        while True:
            item = await self._queue.get()
            if item is None:
                break
            yield item

    async def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._buffer.clear()
            await self._queue.put(None)


class MockSTTProvider(STTProvider):
    """Deterministic local STT provider requiring zero external credentials."""

    provider_name = "mock"

    def __init__(
        self,
        *,
        failure_mode: Optional[str] = None,
        failure_message: Optional[str] = None,
    ) -> None:
        self.failure_mode = failure_mode
        self.failure_message = failure_message

    async def open_session(self, config: STTConfig) -> STTSession:
        if not isinstance(config, STTConfig):
            raise STTValidationError(
                "config must be an STTConfig instance.",
                provider_name=self.provider_name,
            )
        _raise_for_failure_mode(self.provider_name, self.failure_mode, self.failure_message)
        return MockSTTSession(
            config,
            provider_name=self.provider_name,
            failure_mode=self.failure_mode,
            failure_message=self.failure_message,
        )

    async def transcribe_audio(
        self,
        audio: bytes,
        config: STTConfig,
    ) -> STTTranscriptEvent:
        if not isinstance(config, STTConfig):
            raise STTValidationError(
                "config must be an STTConfig instance.",
                provider_name=self.provider_name,
            )
        if not isinstance(audio, (bytes, bytearray)) or len(audio) == 0:
            raise STTValidationError(
                "Audio payload must be non-empty bytes.",
                provider_name=self.provider_name,
            )
        if len(audio) > MAX_STT_AUDIO_BYTES:
            raise STTValidationError(
                "Audio payload exceeds maximum allowed size.",
                provider_name=self.provider_name,
            )
        _raise_for_failure_mode(self.provider_name, self.failure_mode, self.failure_message)
        text, lang = _resolve_mock_transcript_text(config)
        return STTTranscriptEvent(
            text=text,
            is_final=True,
            language=lang,
            confidence=0.98,
            is_speech_final=True,
            provider=self.provider_name,
        )
