"""Deepgram Speech-to-Text adapter supporting WebSocket streaming and HTTP transcription."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
from typing import Any, AsyncIterator, Callable, Dict, Optional, Union
from urllib.parse import urlencode

import httpx
from pydantic import SecretStr
import websockets

from app.core.logging import logger
from app.providers.stt.base import (
    MAX_STT_AUDIO_BYTES,
    STTAuthenticationError,
    STTConfig,
    STTConfigurationError,
    STTProvider,
    STTProviderError,
    STTRateLimitError,
    STTResponseError,
    STTSession,
    STTTimeoutError,
    STTTranscriptEvent,
    STTUnavailableError,
    STTValidationError,
)


def _unwrap_secret(value: Optional[Union[str, SecretStr]]) -> str:
    if value is None:
        return ""
    if isinstance(value, SecretStr):
        return value.get_secret_value().strip()
    if isinstance(value, str):
        return value.strip()
    return ""


def _normalize_deepgram_language_hint(hint: Optional[str]) -> Optional[str]:
    if not hint or not isinstance(hint, str):
        return None
    cleaned = hint.strip().lower()
    if not cleaned or cleaned in ("auto", "mixed", "roman_ur", "roman_urdu"):
        return None
    base = cleaned.split("-", 1)[0].strip()
    if base in ("en", "ur"):
        return base
    return None


def _build_deepgram_query_params(config: STTConfig, default_model: str) -> Dict[str, str]:
    raw_model = (config.model or default_model).strip() or "nova-2"
    explicit_lang = _normalize_deepgram_language_hint(config.language_hint)
    # Deepgram Nova-2 rejects language=ur with HTTP 400; Nova-3 natively supports Urdu ('ur').
    if explicit_lang == "ur" and raw_model.lower().startswith("nova-2"):
        raw_model = "nova-3"

    params: Dict[str, str] = {
        "model": raw_model,
        "punctuate": "true",
        "smart_format": "true",
    }
    if explicit_lang in ("en", "ur"):
        params["language"] = explicit_lang
    else:
        params["detect_language"] = "true"
    if config.encoding:
        params["encoding"] = config.encoding.strip()
        params["sample_rate"] = str(config.sample_rate)
        params["channels"] = str(config.channels)
    return params


def _parse_deepgram_listen_payload(
    data: Any,
    *,
    provider_name: str,
    is_final_default: bool = True,
) -> Optional[STTTranscriptEvent]:
    if not isinstance(data, dict):
        raise STTResponseError(
            "Deepgram returned a non-object response payload.",
            provider_name=provider_name,
        )

    channel_obj: Optional[Dict[str, Any]] = None
    results = data.get("results")
    if isinstance(results, dict):
        channels = results.get("channels")
        if isinstance(channels, list) and channels and isinstance(channels[0], dict):
            channel_obj = channels[0]
    elif isinstance(data.get("channel"), dict):
        channel_obj = data["channel"]

    if channel_obj is None:
        return None

    alternatives = channel_obj.get("alternatives")
    if not isinstance(alternatives, list) or not alternatives or not isinstance(alternatives[0], dict):
        return None

    alt = alternatives[0]
    transcript = str(alt.get("transcript") or "").strip()
    confidence_raw = alt.get("confidence")
    confidence = float(confidence_raw) if isinstance(confidence_raw, (int, float)) else None
    detected_lang = channel_obj.get("detected_language")
    lang_str = (
        str(detected_lang).strip().lower().split("-", 1)[0]
        if isinstance(detected_lang, str) and detected_lang.strip()
        else None
    )
    is_final = bool(data.get("is_final", is_final_default))
    speech_final = bool(data.get("speech_final", is_final))
    return STTTranscriptEvent(
        text=transcript,
        is_final=is_final,
        language=lang_str,
        confidence=confidence,
        is_speech_final=speech_final,
        provider=provider_name,
    )


class DeepgramSTTSession(STTSession):
    """Streaming Deepgram WebSocket session wrapper."""

    def __init__(
        self,
        ws_conn: Any,
        *,
        provider_name: str = "deepgram",
    ) -> None:
        self._ws = ws_conn
        self._provider_name = provider_name
        self._closed = False
        self._last_final: Optional[STTTranscriptEvent] = None

    async def send_audio(self, chunk: bytes) -> None:
        if self._closed:
            raise STTValidationError(
                "Cannot send audio to a closed Deepgram STT session.",
                provider_name=self._provider_name,
            )
        if not isinstance(chunk, (bytes, bytearray)) or len(chunk) == 0:
            raise STTValidationError(
                "Audio chunk must be non-empty bytes.",
                provider_name=self._provider_name,
            )
        if len(chunk) > MAX_STT_AUDIO_BYTES:
            raise STTValidationError(
                "Audio chunk exceeds maximum allowed size.",
                provider_name=self._provider_name,
            )
        try:
            await self._ws.send(bytes(chunk))
        except Exception as exc:
            logger.warning("Deepgram WebSocket send failed error_type=%s", type(exc).__name__)
            raise STTUnavailableError(
                "Failed sending audio to speech-to-text stream.",
                provider_name=self._provider_name,
            ) from exc

    async def finalize(self) -> Optional[STTTranscriptEvent]:
        if self._closed:
            return self._last_final
        try:
            await self._ws.send(json.dumps({"type": "Finalize"}))
        except Exception as exc:
            logger.warning("Deepgram WebSocket finalize failed error_type=%s", type(exc).__name__)
            raise STTUnavailableError(
                "Failed finalizing speech-to-text stream.",
                provider_name=self._provider_name,
            ) from exc
        return self._last_final

    async def receive_transcripts(self) -> AsyncIterator[STTTranscriptEvent]:
        try:
            async for raw_msg in self._ws:
                if not isinstance(raw_msg, str):
                    continue
                try:
                    payload = json.loads(raw_msg)
                except ValueError as exc:
                    raise STTResponseError(
                        "Deepgram stream emitted invalid JSON.",
                        provider_name=self._provider_name,
                    ) from exc
                event = _parse_deepgram_listen_payload(
                    payload,
                    provider_name=self._provider_name,
                    is_final_default=False,
                )
                if event is not None and event.text:
                    if event.is_final:
                        self._last_final = event
                    yield event
        except STTProviderError:
            raise
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Deepgram WebSocket receive ended with error=%s", type(exc).__name__)
            raise STTUnavailableError(
                "Speech-to-text stream connection interrupted.",
                provider_name=self._provider_name,
            ) from exc

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            await self._ws.send(json.dumps({"type": "CloseStream"}))
        except Exception:
            pass
        try:
            await self._ws.close()
        except Exception:
            pass


class DeepgramSTTProvider(STTProvider):
    """Deepgram STT provider isolated behind the abstract STTProvider interface."""

    provider_name = "deepgram"

    def __init__(
        self,
        *,
        api_key: Optional[Union[str, SecretStr]],
        model: str = "nova-2",
        base_url: str = "https://api.deepgram.com",
        timeout_seconds: float = 15.0,
        http_client: Optional[httpx.AsyncClient] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        ws_connect: Optional[Callable[..., Any]] = None,
    ) -> None:
        raw_key = _unwrap_secret(api_key)
        if not raw_key:
            raise STTConfigurationError(
                "DEEPGRAM_API_KEY is required when STT_PROVIDER='deepgram'.",
                provider_name=self.provider_name,
            )
        self._api_key = raw_key
        self._model = (model or "nova-2").strip() or "nova-2"
        clean_base = (base_url or "https://api.deepgram.com").strip().rstrip("/")
        if not (clean_base.startswith("https://") or clean_base.startswith("http://")):
            raise STTConfigurationError(
                "DEEPGRAM_BASE_URL must start with http:// or https://.",
                provider_name=self.provider_name,
            )
        self._base_url = clean_base
        self._ws_base_url = (
            clean_base.replace("https://", "wss://", 1)
            if clean_base.startswith("https://")
            else clean_base.replace("http://", "ws://", 1)
        )
        self._timeout_seconds = float(timeout_seconds)
        self._http_client = http_client
        self._transport = transport
        self._ws_connect = ws_connect or websockets.connect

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

    def _map_http_error(self, response: httpx.Response) -> STTProviderError:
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
            return STTRateLimitError(
                "Speech-to-text service rate limit exceeded.",
                provider_name=self.provider_name,
                retry_after=retry_after,
            )
        if status_code in (401, 403):
            return STTAuthenticationError(
                "Deepgram speech-to-text authentication failed.",
                provider_name=self.provider_name,
            )
        if 400 <= status_code < 500:
            return STTValidationError(
                f"Speech-to-text request rejected (HTTP {status_code}).",
                provider_name=self.provider_name,
            )
        if 500 <= status_code < 600:
            return STTUnavailableError(
                f"Deepgram speech-to-text temporarily unavailable (HTTP {status_code}).",
                provider_name=self.provider_name,
            )
        return STTResponseError(
            f"Deepgram returned unexpected HTTP status {status_code}.",
            provider_name=self.provider_name,
        )

    async def open_session(self, config: STTConfig) -> STTSession:
        if not isinstance(config, STTConfig):
            raise STTValidationError(
                "config must be an STTConfig instance.",
                provider_name=self.provider_name,
            )
        params = _build_deepgram_query_params(config, self._model)
        params["interim_results"] = "true"
        params["endpointing"] = "300"
        ws_url = f"{self._ws_base_url}/v1/listen?{urlencode(params)}"
        headers = {"Authorization": f"Token {self._api_key}"}

        try:
            ws_conn = await asyncio.wait_for(
                self._ws_connect(ws_url, additional_headers=headers),
                timeout=self._timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            raise STTTimeoutError(
                "Timed out connecting to Deepgram streaming STT.",
                provider_name=self.provider_name,
            ) from exc
        except Exception as exc:
            logger.warning("Failed opening Deepgram WebSocket error_type=%s", type(exc).__name__)
            raise STTUnavailableError(
                "Unable to establish speech-to-text streaming connection.",
                provider_name=self.provider_name,
            ) from exc

        return DeepgramSTTSession(ws_conn, provider_name=self.provider_name)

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

        params = _build_deepgram_query_params(config, self._model)
        url = f"{self._base_url}/v1/listen"
        base_content_type = (config.content_type or "audio/webm").split(";")[0].strip() or "audio/webm"
        headers = {
            "Authorization": f"Token {self._api_key}",
            "Content-Type": base_content_type,
        }

        try:
            async with self._client_session() as client:
                response = await client.post(
                    url,
                    params=params,
                    headers=headers,
                    content=bytes(audio),
                    timeout=self._timeout_seconds,
                )
        except httpx.TimeoutException as exc:
            raise STTTimeoutError(
                "Deepgram speech recognition request timed out.",
                provider_name=self.provider_name,
            ) from exc
        except httpx.RequestError as exc:
            logger.warning("Deepgram HTTP transport error error_type=%s", type(exc).__name__)
            raise STTUnavailableError(
                "Unable to reach Deepgram speech-to-text service.",
                provider_name=self.provider_name,
            ) from exc

        if not (200 <= response.status_code < 300):
            raise self._map_http_error(response)

        try:
            payload = response.json()
        except ValueError as exc:
            raise STTResponseError(
                "Deepgram returned invalid JSON response.",
                provider_name=self.provider_name,
            ) from exc

        event = _parse_deepgram_listen_payload(
            payload,
            provider_name=self.provider_name,
            is_final_default=True,
        )
        if event is None:
            return STTTranscriptEvent(
                text="",
                is_final=True,
                language=config.language_hint,
                confidence=None,
                is_speech_final=True,
                provider=self.provider_name,
            )
        return event
