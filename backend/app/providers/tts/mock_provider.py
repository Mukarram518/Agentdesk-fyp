"""Deterministic offline MockTTSProvider emitting valid playable WAV audio."""

from __future__ import annotations

import io
import math
import struct
from typing import AsyncIterator, List, Optional
import wave

from app.providers.tts.base import (
    TTSAudioResult,
    TTSAuthenticationError,
    TTSProvider,
    TTSRateLimitError,
    TTSRequest,
    TTSResponseError,
    TTSTimeoutError,
    TTSUnavailableError,
    TTSValidationError,
)


def generate_playable_wav_audio(
    *,
    text: str,
    sample_rate_hz: int = 16000,
    frequency_hz: float = 440.0,
) -> tuple[bytes, int]:
    """Generate a valid RIFF/WAVE PCM16 mono buffer playable in all browsers."""
    # Scale chime duration gently between 280ms and 700ms based on response length
    word_count = max(1, len(text.split()))
    duration_ms = min(700, max(280, 220 + word_count * 25))
    num_frames = int(sample_rate_hz * (duration_ms / 1000.0))

    # Gentle soft-envelope sine wave (two-note chime) so playback is pleasant & unmistakable
    pcm_samples = bytearray()
    fade_frames = max(1, int(sample_rate_hz * 0.03))
    amplitude = 3800  # ~12% full scale (-32768..32767)
    midpoint = num_frames // 2

    for i in range(num_frames):
        freq = frequency_hz if i < midpoint else frequency_hz * 1.25
        env = 1.0
        if i < fade_frames:
            env = i / fade_frames
        elif i >= num_frames - fade_frames:
            env = max(0.0, (num_frames - 1 - i) / fade_frames)
        sample = int(amplitude * env * math.sin(2.0 * math.pi * freq * (i / sample_rate_hz)))
        pcm_samples.extend(struct.pack("<h", sample))

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate_hz)
        wav_file.writeframes(bytes(pcm_samples))

    return buf.getvalue(), duration_ms


def _raise_for_failure_mode(
    provider_name: str,
    failure_mode: Optional[str],
    failure_message: Optional[str],
) -> None:
    if not failure_mode:
        return
    mode = failure_mode.strip().lower()
    if mode == "auth":
        raise TTSAuthenticationError(
            failure_message or "Mock TTS authentication failed.",
            provider_name=provider_name,
        )
    if mode == "rate_limit":
        raise TTSRateLimitError(
            failure_message or "Mock TTS rate limit exceeded.",
            provider_name=provider_name,
            retry_after=2.0,
        )
    if mode == "timeout":
        raise TTSTimeoutError(
            failure_message or "Mock TTS request timed out.",
            provider_name=provider_name,
        )
    if mode == "unavailable":
        raise TTSUnavailableError(
            failure_message or "Mock TTS service unavailable.",
            provider_name=provider_name,
        )
    if mode == "validation":
        raise TTSValidationError(
            failure_message or "Mock TTS validation error.",
            provider_name=provider_name,
        )
    raise TTSResponseError(
        failure_message or "Mock TTS returned invalid audio.",
        provider_name=provider_name,
    )


class MockTTSProvider(TTSProvider):
    """Offline TTS provider generating valid playable RIFF WAV audio without credentials."""

    provider_name = "mock"

    def __init__(
        self,
        *,
        default_voice_id: str = "mock_voice_default",
        failure_mode: Optional[str] = None,
        failure_message: Optional[str] = None,
    ) -> None:
        self._default_voice_id = default_voice_id
        self.failure_mode = failure_mode
        self.failure_message = failure_message
        self.synthesized_requests: List[TTSRequest] = []

    def reset(self) -> None:
        self.synthesized_requests.clear()
        self.failure_mode = None
        self.failure_message = None

    async def synthesize(self, request: TTSRequest) -> TTSAudioResult:
        if not isinstance(request, TTSRequest):
            raise TTSValidationError(
                "request must be a TTSRequest instance.",
                provider_name=self.provider_name,
            )
        _raise_for_failure_mode(self.provider_name, self.failure_mode, self.failure_message)

        effective_voice = request.voice_id or self._default_voice_id
        freq = 523.25 if request.language == "ur" else 440.0
        wav_bytes, duration_ms = generate_playable_wav_audio(
            text=request.text,
            sample_rate_hz=16000,
            frequency_hz=freq,
        )
        self.synthesized_requests.append(request)
        return TTSAudioResult(
            audio_bytes=wav_bytes,
            content_type="audio/wav",
            voice_id=effective_voice,
            provider=self.provider_name,
            sample_rate_hz=16000,
            duration_ms=duration_ms,
        )

    async def stream_synthesize(self, request: TTSRequest) -> AsyncIterator[bytes]:
        result = await self.synthesize(request)
        chunk_size = 8192
        data = result.audio_bytes
        for offset in range(0, len(data), chunk_size):
            yield data[offset : offset + chunk_size]
