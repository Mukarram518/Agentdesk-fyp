"""ElevenLabs Text-to-Speech adapter isolated behind TTSProvider (Phase 12 Stage 1)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Dict, Optional, Union
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.core.logging import logger
from app.core.voice_security import normalize_and_validate_voice_id
from app.providers.tts.base import (
    MAX_TTS_AUDIO_BYTES,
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


_ELEVENLABS_URDU_MODEL = "eleven_v3"


def _resolve_elevenlabs_model_id(requested_model: str, language: Optional[str]) -> str:
    """Ensure Urdu synthesis uses an ElevenLabs model supporting language_code='ur'."""
    model = (requested_model or "eleven_multilingual_v2").strip() or "eleven_multilingual_v2"
    if language == "ur":
        lowered = model.lower()
        # ElevenLabs v1/v2/v2.5 models (e.g. eleven_multilingual_v2, eleven_flash_v2_5) reject language_code='ur' with HTTP 400.
        if not any(tag in lowered for tag in ("eleven_v3", "eleven_v4")):
            return _ELEVENLABS_URDU_MODEL
    return model


def _unwrap_secret(value: Optional[Union[str, SecretStr]]) -> str:
    if value is None:
        return ""
    if isinstance(value, SecretStr):
        return value.get_secret_value().strip()
    if isinstance(value, str):
        return value.strip()
    return ""


class ElevenLabsTTSProvider(TTSProvider):
    """ElevenLabs TTS provider using httpx without coupling core services to SDK internals."""

    provider_name = "elevenlabs"

    def __init__(
        self,
        *,
        api_key: Optional[Union[str, SecretStr]],
        default_voice_id: str = "21m00Tcm4TlvDq8ikWAM",
        model_id: str = "eleven_multilingual_v2",
        base_url: str = "https://api.elevenlabs.io",
        timeout_seconds: float = 15.0,
        http_client: Optional[httpx.AsyncClient] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        raw_key = _unwrap_secret(api_key)
        if not raw_key:
            raise TTSConfigurationError(
                "ELEVENLABS_API_KEY is required when TTS_PROVIDER='elevenlabs'.",
                provider_name=self.provider_name,
            )
        try:
            validated_default = normalize_and_validate_voice_id(default_voice_id)
        except ValueError as exc:
            raise TTSConfigurationError(
                f"Invalid ELEVENLABS_DEFAULT_VOICE_ID: {exc}",
                provider_name=self.provider_name,
            ) from exc
        if not validated_default:
            raise TTSConfigurationError(
                "ELEVENLABS_DEFAULT_VOICE_ID is required when TTS_PROVIDER='elevenlabs'.",
                provider_name=self.provider_name,
            )

        clean_base = (base_url or "https://api.elevenlabs.io").strip().rstrip("/")
        if not (clean_base.startswith("https://") or clean_base.startswith("http://")):
            raise TTSConfigurationError(
                "ELEVENLABS_BASE_URL must start with http:// or https://.",
                provider_name=self.provider_name,
            )

        self._api_key = raw_key
        self._default_voice_id = validated_default
        self._model_id = (model_id or "eleven_multilingual_v2").strip() or "eleven_multilingual_v2"
        self._base_url = clean_base
        self._timeout_seconds = float(timeout_seconds)
        self._http_client = http_client
        self._transport = transport

    @asynccontextmanager
    async def _client_session(self) -> AsyncIterator[httpx.AsyncClient]:
        if self._http_client is not None:
            yield self._http_client
            return
        async with httpx.AsyncClient(
            timeout=self._timeout_seconds,
            transport=self._transport,
        ) as client:
            yield client

    def _map_http_error(self, response: httpx.Response) -> TTSProviderError:
        status_code = response.status_code
        retry_after: Optional[float] = None
        if status_code == 429:
            raw_ra = response.headers.get("Retry-After")
            if raw_ra:
                try:
                    parsed = float(raw_ra.strip())
                    if parsed > 0:
                        retry_after = min(parsed, 300.0)
                except ValueError:
                    retry_after = None
            return TTSRateLimitError(
                "Text-to-speech provider rate limit exceeded.",
                provider_name=self.provider_name,
                retry_after=retry_after,
            )
        if status_code in (401, 403):
            return TTSAuthenticationError(
                "ElevenLabs text-to-speech authentication failed.",
                provider_name=self.provider_name,
            )
        if 400 <= status_code < 500:
            return TTSValidationError(
                f"Text-to-speech synthesis request rejected (HTTP {status_code}).",
                provider_name=self.provider_name,
            )
        if 500 <= status_code < 600:
            return TTSUnavailableError(
                f"ElevenLabs text-to-speech temporarily unavailable (HTTP {status_code}).",
                provider_name=self.provider_name,
            )
        return TTSResponseError(
            f"ElevenLabs returned unexpected HTTP status {status_code}.",
            provider_name=self.provider_name,
        )

    def _build_request_params(self, request: TTSRequest) -> tuple[str, Dict[str, Any], Dict[str, str]]:
        raw_voice = request.voice_id or self._default_voice_id
        try:
            validated_voice = normalize_and_validate_voice_id(raw_voice)
        except ValueError as exc:
            raise TTSValidationError(str(exc), provider_name=self.provider_name) from exc
        if not validated_voice:
            raise TTSValidationError("A valid voice_id is required.", provider_name=self.provider_name)

        encoded_voice = quote(validated_voice, safe="")
        output_fmt = (request.output_format or "mp3_44100_128").strip()
        url = (
            f"{self._base_url}/v1/text-to-speech/{encoded_voice}"
            f"?output_format={quote(output_fmt, safe='')}"
        )
        requested_model = (request.model_id or self._model_id).strip() or self._model_id
        effective_model = _resolve_elevenlabs_model_id(requested_model, request.language)
        body: Dict[str, Any] = {
            "text": request.text,
            "model_id": effective_model,
        }
        if request.language in ("en", "ur"):
            body["language_code"] = request.language
        headers = {
            "xi-api-key": self._api_key,
            "Content-Type": "application/json",
            "Accept": "audio/mpeg",
        }
        return validated_voice, body, {"url": url, "headers": headers}

    async def synthesize(self, request: TTSRequest) -> TTSAudioResult:
        if not isinstance(request, TTSRequest):
            raise TTSValidationError(
                "request must be a TTSRequest instance.",
                provider_name=self.provider_name,
            )
        voice_id, body, req_meta = self._build_request_params(request)

        try:
            async with self._client_session() as client:
                response = await client.post(
                    req_meta["url"],
                    json=body,
                    headers=req_meta["headers"],
                    timeout=self._timeout_seconds,
                )
        except httpx.TimeoutException as exc:
            raise TTSTimeoutError(
                "ElevenLabs text-to-speech synthesis timed out.",
                provider_name=self.provider_name,
            ) from exc
        except httpx.RequestError as exc:
            logger.warning("ElevenLabs HTTP transport error error_type=%s", type(exc).__name__)
            raise TTSUnavailableError(
                "Unable to reach ElevenLabs text-to-speech service.",
                provider_name=self.provider_name,
            ) from exc

        if not (200 <= response.status_code < 300):
            raise self._map_http_error(response)

        audio_bytes = response.content
        if not audio_bytes:
            raise TTSResponseError(
                "ElevenLabs returned empty audio output.",
                provider_name=self.provider_name,
            )
        if len(audio_bytes) > MAX_TTS_AUDIO_BYTES:
            raise TTSResponseError(
                "ElevenLabs audio response exceeded safety size limit.",
                provider_name=self.provider_name,
            )

        content_type = (response.headers.get("content-type") or "audio/mpeg").split(";")[0].strip()
        return TTSAudioResult(
            audio_bytes=audio_bytes,
            content_type=content_type or "audio/mpeg",
            voice_id=voice_id,
            provider=self.provider_name,
        )

    async def stream_synthesize(self, request: TTSRequest) -> AsyncIterator[bytes]:
        result = await self.synthesize(request)
        chunk_size = 16384
        for offset in range(0, len(result.audio_bytes), chunk_size):
            yield result.audio_bytes[offset : offset + chunk_size]
