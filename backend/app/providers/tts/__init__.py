"""Text-to-Speech (TTS) provider package exports."""

from app.providers.tts.base import (
    MAX_TTS_AUDIO_BYTES,
    MAX_TTS_TEXT_LENGTH,
    TTSAudioResult,
    TTSAuthenticationError,
    TTSConfigurationError,
    TTSProvider,
    TTSProviderError,
    TTSRateLimitError,
    TTSRequest,
    TTSResponseError,
    TTSTimeoutError,
    TTSUnavailableError,
    TTSValidationError,
)
from app.providers.tts.elevenlabs_provider import ElevenLabsTTSProvider
from app.providers.tts.factory import (
    SUPPORTED_TTS_PROVIDERS,
    clear_tts_provider_cache,
    get_tts_provider,
)
from app.providers.tts.mock_provider import MockTTSProvider, generate_playable_wav_audio

__all__ = [
    "MAX_TTS_AUDIO_BYTES",
    "MAX_TTS_TEXT_LENGTH",
    "TTSAudioResult",
    "TTSAuthenticationError",
    "TTSConfigurationError",
    "TTSProvider",
    "TTSProviderError",
    "TTSRateLimitError",
    "TTSRequest",
    "TTSResponseError",
    "TTSTimeoutError",
    "TTSUnavailableError",
    "TTSValidationError",
    "ElevenLabsTTSProvider",
    "MockTTSProvider",
    "generate_playable_wav_audio",
    "SUPPORTED_TTS_PROVIDERS",
    "clear_tts_provider_cache",
    "get_tts_provider",
]
