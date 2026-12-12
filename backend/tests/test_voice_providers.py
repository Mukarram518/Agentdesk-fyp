"""Focused unit tests for Phase 12 Stage 1: Voice STT/TTS Providers and Config."""

import io
import json
import wave

import httpx
from pydantic import SecretStr, ValidationError
import pytest

from app.core.config import Settings
from app.core.voice_security import (
    normalize_and_validate_voice_id,
    sanitize_voice_error_message,
)
from app.providers.stt import (
    DeepgramSTTProvider,
    MAX_STT_AUDIO_BYTES,
    MockSTTProvider,
    STTAuthenticationError,
    STTConfig,
    STTConfigurationError,
    STTRateLimitError,
    STTResponseError,
    STTTimeoutError,
    STTUnavailableError,
    STTValidationError,
    clear_stt_provider_cache,
    get_stt_provider,
)
from app.providers.tts import (
    ElevenLabsTTSProvider,
    MockTTSProvider,
    TTSAuthenticationError,
    TTSConfigurationError,
    TTSRateLimitError,
    TTSRequest,
    TTSResponseError,
    TTSTimeoutError,
    TTSUnavailableError,
    TTSValidationError,
    clear_tts_provider_cache,
    get_tts_provider,
)


def test_voice_config_defaults_and_validators():
    cfg = Settings(_env_file=None, ENVIRONMENT="development")
    assert cfg.STT_PROVIDER == "mock"
    assert cfg.TTS_PROVIDER == "mock"
    assert cfg.DEEPGRAM_MODEL == "nova-2"
    assert cfg.ELEVENLABS_MODEL_ID == "eleven_multilingual_v2"
    assert cfg.ELEVENLABS_DEFAULT_VOICE_ID == "21m00Tcm4TlvDq8ikWAM"

    with pytest.raises(ValidationError):
        Settings(_env_file=None, STT_PROVIDER="invalid_stt")

    with pytest.raises(ValidationError):
        Settings(_env_file=None, TTS_PROVIDER="invalid_tts")

    with pytest.raises(ValidationError):
        Settings(_env_file=None, ELEVENLABS_DEFAULT_VOICE_ID="../bad/voice?x=1")


def test_voice_id_validation_and_secret_redaction():
    assert normalize_and_validate_voice_id(None) is None
    assert normalize_and_validate_voice_id("   ") is None
    assert normalize_and_validate_voice_id(" 21m00Tcm4TlvDq8ikWAM ") == "21m00Tcm4TlvDq8ikWAM"
    assert normalize_and_validate_voice_id("eleven_labs-sarah_1") == "eleven_labs-sarah_1"

    for bad in ("../secret", "voice/path", "voice?token=1", "has space", "a", "x" * 101):
        with pytest.raises(ValueError):
            normalize_and_validate_voice_id(bad)

    leaked = (
        "Auth header Token dg_secretkey1234567890, xi-api-key=sk_1234567890abcdef1234, "
        "Bearer my.jwt.token failed"
    )
    redacted = sanitize_voice_error_message(leaked)
    assert "dg_secretkey" not in redacted
    assert "sk_1234567890abcdef1234" not in redacted
    assert "my.jwt.token" not in redacted


def test_provider_factories_select_mock_by_default_and_real_when_configured():
    clear_stt_provider_cache()
    clear_tts_provider_cache()
    try:
        assert isinstance(get_stt_provider(), MockSTTProvider)
        assert isinstance(get_tts_provider(), MockTTSProvider)

        dev_cfg = Settings(
            _env_file=None,
            ENVIRONMENT="development",
            STT_PROVIDER="deepgram",
            DEEPGRAM_API_KEY=SecretStr("dg_test_key_1234567890"),
            TTS_PROVIDER="elevenlabs",
            ELEVENLABS_API_KEY=SecretStr("sk_test_key_1234567890"),
        )
        assert isinstance(get_stt_provider(settings=dev_cfg), DeepgramSTTProvider)
        assert isinstance(get_tts_provider(settings=dev_cfg), ElevenLabsTTSProvider)

        with pytest.raises(STTConfigurationError):
            get_stt_provider("unknown_stt", settings=dev_cfg)
        with pytest.raises(TTSConfigurationError):
            get_tts_provider("unknown_tts", settings=dev_cfg)

        missing_live_cfg = Settings(
            _env_file=None,
            ENVIRONMENT="development",
            STT_PROVIDER="deepgram",
            TTS_PROVIDER="elevenlabs",
        )
        with pytest.raises(STTConfigurationError) as stt_missing_exc:
            get_stt_provider(settings=missing_live_cfg)
        assert "DEEPGRAM_API_KEY" in str(stt_missing_exc.value)

        with pytest.raises(TTSConfigurationError) as tts_missing_exc:
            get_tts_provider(settings=missing_live_cfg)
        assert "ELEVENLABS_API_KEY" in str(tts_missing_exc.value)
    finally:
        clear_stt_provider_cache()
        clear_tts_provider_cache()


@pytest.mark.asyncio
async def test_mock_stt_provider_streaming_languages_and_failures():
    provider = MockSTTProvider()

    en_event = await provider.transcribe_audio(
        b"\x01\x02\x03\x04",
        STTConfig(language_hint="en"),
    )
    assert en_event.is_final is True
    assert en_event.language == "en"
    assert len(en_event.text) > 0

    ur_event = await provider.transcribe_audio(
        b"\x01\x02",
        STTConfig(language_hint="ur", simulated_transcript="مجھے اپائنٹمنٹ بک کرنی ہے"),
    )
    assert ur_event.language == "ur"
    assert ur_event.text == "مجھے اپائنٹمنٹ بک کرنی ہے"

    mixed_event = await provider.transcribe_audio(
        b"\x01\x02",
        STTConfig(language_hint="mixed"),
    )
    assert mixed_event.language == "mixed"
    assert "timings" in mixed_event.text.lower()

    session = await provider.open_session(STTConfig(simulated_transcript="Hello clinic team"))
    await session.send_audio(b"\x00\x01\x02\x03")
    final_ev = await session.finalize()
    await session.close()
    assert final_ev is not None and final_ev.text == "Hello clinic team"

    collected = []
    async for ev in session.receive_transcripts():
        collected.append(ev)
    assert any(not ev.is_final for ev in collected)
    assert any(ev.is_final and ev.text == "Hello clinic team" for ev in collected)

    with pytest.raises(STTValidationError):
        await provider.transcribe_audio(b"", STTConfig())
    with pytest.raises(STTValidationError):
        await provider.transcribe_audio(b"a" * (MAX_STT_AUDIO_BYTES + 1), STTConfig())

    for mode, exc_cls in (
        ("auth", STTAuthenticationError),
        ("rate_limit", STTRateLimitError),
        ("timeout", STTTimeoutError),
        ("unavailable", STTUnavailableError),
        ("validation", STTValidationError),
        ("other", STTResponseError),
    ):
        failing = MockSTTProvider(failure_mode=mode)
        with pytest.raises(exc_cls):
            await failing.transcribe_audio(b"abc", STTConfig())


@pytest.mark.asyncio
async def test_deepgram_stt_provider_http_and_streaming_with_secret_protection():
    dg_secret = "dg_super_secret_key_987654321"
    captured: list[dict] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured.append(
            {
                "url": str(request.url),
                "auth": request.headers.get("Authorization"),
                "content_type": request.headers.get("Content-Type"),
            }
        )
        return httpx.Response(
            200,
            json={
                "results": {
                    "channels": [
                        {
                            "detected_language": "ur",
                            "alternatives": [
                                {"transcript": "آپ کی فیس کتنی ہے؟", "confidence": 0.94}
                            ],
                        }
                    ]
                }
            },
        )

    provider = DeepgramSTTProvider(
        api_key=dg_secret,
        transport=httpx.MockTransport(_handler),
    )
    res = await provider.transcribe_audio(
        b"\x1a\x45\xdf\xa3mock_webm",
        STTConfig(language_hint="ur", content_type="audio/webm;codecs=opus"),
    )
    assert res.provider == "deepgram"
    assert res.text == "آپ کی فیس کتنی ہے؟"
    assert res.language == "ur"
    assert captured[0]["auth"] == f"Token {dg_secret}"
    assert captured[0]["content_type"] == "audio/webm"
    assert "language=ur" in captured[0]["url"]
    assert "model=nova-3" in captured[0]["url"]

    # Auto / None / mixed must use detect_language=true instead of forcing English, and normalize region subtags
    auto_provider = DeepgramSTTProvider(
        api_key=dg_secret,
        model="nova-2",
        transport=httpx.MockTransport(
            lambda req: (
                captured.append({"url": str(req.url)})
                or httpx.Response(
                    200,
                    json={
                        "results": {
                            "channels": [
                                {
                                    "detected_language": "en-US",
                                    "alternatives": [{"transcript": "Mujhe book chahiye", "confidence": 0.9}],
                                }
                            ]
                        }
                    },
                )
            )
        ),
    )
    auto_res = await auto_provider.transcribe_audio(
        b"\x1a\x45\xdf\xa3mock_webm",
        STTConfig(language_hint=None, content_type="audio/webm"),
    )
    assert "detect_language=true" in captured[-1]["url"]
    assert "language=" not in captured[-1]["url"].replace("detect_language=", "")
    assert auto_res.language == "en"

    mixed_res = await auto_provider.transcribe_audio(
        b"\x1a\x45\xdf\xa3mock_webm",
        STTConfig(language_hint="mixed", content_type="audio/webm"),
    )
    assert "detect_language=true" in captured[-1]["url"]
    assert mixed_res.text == "Mujhe book chahiye"

    # Test streaming WebSocket path via fake websocket connection
    class _FakeWS:
        def __init__(self) -> None:
            self.sent: list = []
            self.closed = False
            self._msgs = [
                json.dumps(
                    {
                        "is_final": False,
                        "speech_final": False,
                        "channel": {"alternatives": [{"transcript": "Hello", "confidence": 0.8}]},
                    }
                ),
                json.dumps(
                    {
                        "is_final": True,
                        "speech_final": True,
                        "channel": {
                            "detected_language": "en",
                            "alternatives": [{"transcript": "Hello clinic", "confidence": 0.97}],
                        },
                    }
                ),
            ]

        async def send(self, item) -> None:
            self.sent.append(item)

        def __aiter__(self):
            return self

        async def __anext__(self):
            if not self._msgs:
                raise StopAsyncIteration
            return self._msgs.pop(0)

        async def close(self) -> None:
            self.closed = True

    fake_ws = _FakeWS()

    async def _fake_ws_connect(url: str, additional_headers: dict):
        assert url.startswith("wss://api.deepgram.com/v1/listen?")
        assert additional_headers["Authorization"] == f"Token {dg_secret}"
        return fake_ws

    ws_provider = DeepgramSTTProvider(api_key=dg_secret, ws_connect=_fake_ws_connect)
    sess = await ws_provider.open_session(STTConfig(encoding="linear16", sample_rate=16000))
    await sess.send_audio(b"\x01\x02\x03\x04")
    events = [ev async for ev in sess.receive_transcripts()]
    final_ev = await sess.finalize()
    await sess.close()

    assert len(events) == 2
    assert events[0].is_final is False and events[0].text == "Hello"
    assert final_ev is not None and final_ev.text == "Hello clinic"
    assert fake_ws.closed is True

    # Error mappings & secret non-leakage
    for status_code, expected_cls in (
        (401, STTAuthenticationError),
        (429, STTRateLimitError),
        (503, STTUnavailableError),
        (400, STTValidationError),
    ):
        err_provider = DeepgramSTTProvider(
            api_key=dg_secret,
            transport=httpx.MockTransport(lambda req, sc=status_code: httpx.Response(sc, text="err")),
        )
        with pytest.raises(expected_cls) as exc_info:
            await err_provider.transcribe_audio(b"abc", STTConfig())
        assert dg_secret not in str(exc_info.value)

    timeout_provider = DeepgramSTTProvider(
        api_key=dg_secret,
        transport=httpx.MockTransport(
            lambda req: (_ for _ in ()).throw(httpx.ReadTimeout("timed out"))
        ),
    )
    with pytest.raises(STTTimeoutError):
        await timeout_provider.transcribe_audio(b"abc", STTConfig())


@pytest.mark.asyncio
async def test_mock_tts_provider_generates_valid_playable_wav_and_failure_modes():
    provider = MockTTSProvider()
    res = await provider.synthesize(
        TTSRequest(text="Assalam o Alaikum, welcome to our clinic.", language="ur")
    )
    assert res.provider == "mock"
    assert res.content_type == "audio/wav"
    assert res.audio_bytes[:4] == b"RIFF"
    assert res.audio_bytes[8:12] == b"WAVE"

    with wave.open(io.BytesIO(res.audio_bytes), "rb") as wav:
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        assert wav.getframerate() == 16000
        assert wav.getnframes() > 0

    chunks = [chunk async for chunk in provider.stream_synthesize(TTSRequest(text="Hello world"))]
    assert b"".join(chunks)[:4] == b"RIFF"

    for mode, exc_cls in (
        ("auth", TTSAuthenticationError),
        ("rate_limit", TTSRateLimitError),
        ("timeout", TTSTimeoutError),
        ("unavailable", TTSUnavailableError),
        ("validation", TTSValidationError),
        ("other", TTSResponseError),
    ):
        failing = MockTTSProvider(failure_mode=mode)
        with pytest.raises(exc_cls):
            await failing.synthesize(TTSRequest(text="Hello"))


@pytest.mark.asyncio
async def test_elevenlabs_tts_provider_synthesis_validation_and_errors():
    el_secret = "sk_elevenlabs_secret_token_987654321"
    captured: list[dict] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured.append(
            {
                "url": str(request.url),
                "xi_api_key": request.headers.get("xi-api-key"),
                "json": json.loads(request.content.decode("utf-8")),
            }
        )
        return httpx.Response(
            200,
            headers={"Content-Type": "audio/mpeg"},
            content=b"ID3_FAKE_MP3_AUDIO_BYTES",
        )

    provider = ElevenLabsTTSProvider(
        api_key=el_secret,
        transport=httpx.MockTransport(_handler),
    )
    res = await provider.synthesize(
        TTSRequest(
            text="Hum subah 9 bajay open hotay hain.",
            voice_id="custom_voice_ur_01",
            language="ur",
        )
    )
    assert res.provider == "elevenlabs"
    assert res.content_type == "audio/mpeg"
    assert res.voice_id == "custom_voice_ur_01"
    assert res.audio_bytes == b"ID3_FAKE_MP3_AUDIO_BYTES"
    assert "/v1/text-to-speech/custom_voice_ur_01" in captured[0]["url"]
    assert captured[0]["xi_api_key"] == el_secret
    # Urdu automatically selects eleven_v3 because v2/v2.5 models reject language_code='ur' with HTTP 400
    assert captured[0]["json"]["model_id"] == "eleven_v3"
    assert captured[0]["json"]["language_code"] == "ur"

    # English and Mixed keep configured multilingual v2 model (mixed omits language_code)
    await provider.synthesize(TTSRequest(text="Hello there.", language="en"))
    assert captured[1]["json"]["model_id"] == "eleven_multilingual_v2"
    assert captured[1]["json"]["language_code"] == "en"

    await provider.synthesize(TTSRequest(text="Acha shukriya.", language="mixed"))
    assert captured[2]["json"]["model_id"] == "eleven_multilingual_v2"
    assert "language_code" not in captured[2]["json"]

    # flash_v2_5 also upgrades cleanly to eleven_v3 for Urdu
    flash_provider = ElevenLabsTTSProvider(
        api_key=el_secret,
        model_id="eleven_flash_v2_5",
        transport=httpx.MockTransport(_handler),
    )
    await flash_provider.synthesize(TTSRequest(text="جی ہاں", language="ur"))
    assert captured[3]["json"]["model_id"] == "eleven_v3"
    assert captured[3]["json"]["language_code"] == "ur"

    with pytest.raises(TTSValidationError):
        TTSRequest(text="Hi", voice_id="../bad_voice")

    for status_code, expected_cls in (
        (400, TTSValidationError),
        (401, TTSAuthenticationError),
        (402, TTSValidationError),
        (429, TTSRateLimitError),
        (502, TTSUnavailableError),
    ):
        err_provider = ElevenLabsTTSProvider(
            api_key=el_secret,
            transport=httpx.MockTransport(lambda req, sc=status_code: httpx.Response(sc, text="err")),
        )
        with pytest.raises(expected_cls) as exc_info:
            await err_provider.synthesize(TTSRequest(text="Hello"))
        assert el_secret not in str(exc_info.value)

    empty_provider = ElevenLabsTTSProvider(
        api_key=el_secret,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, content=b"")),
    )
    with pytest.raises(TTSResponseError):
        await empty_provider.synthesize(TTSRequest(text="Hello"))
