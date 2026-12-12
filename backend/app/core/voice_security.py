"""Voice security, WebSocket token/Origin verification, and spoken formatting utilities (Phase 12)."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import re
import secrets
from typing import Iterable, Optional
import uuid

from pydantic import BaseModel, ConfigDict, SecretStr

from app.core.config import get_settings
from app.core.widget_auth import normalize_origin

VALID_VOICE_ID_REGEX = re.compile(r"^[A-Za-z0-9_-]{2,100}$")
MIN_VOICE_TOKEN_SECRET_LENGTH = 32


class VoiceSecurityError(Exception):
    """Base exception for voice token and WebSocket origin security checks."""


class VoiceTokenConfigurationError(VoiceSecurityError):
    """Raised when the voice WebSocket signing secret is unset or weak."""


class VoiceTokenError(VoiceSecurityError):
    """Raised when a voice WebSocket token is malformed or invalid."""


class VoiceTokenExpiredError(VoiceTokenError):
    """Raised when a voice WebSocket token has expired."""


class VoiceTokenInvalidSignatureError(VoiceTokenError):
    """Raised when a voice WebSocket token HMAC signature fails."""


class VoiceOriginError(VoiceSecurityError):
    """Raised when the WebSocket handshake Origin header is missing or disallowed."""


class VoiceTokenPayload(BaseModel):
    """Verified payload extracted from a short-lived, single-use voice WS token."""

    model_config = ConfigDict(frozen=True)

    session_id: uuid.UUID
    business_id: uuid.UUID
    user_id: uuid.UUID
    conversation_id: uuid.UUID
    jti: str
    issued_at: datetime
    expires_at: datetime


def sanitize_voice_error_message(message: str) -> str:
    """Redact API keys, bearer/token headers, and session secrets from error messages."""
    if not message:
        return ""
    sanitized = re.sub(
        r"((?:Bearer|Token)\s+)[A-Za-z0-9._~+/=-]+",
        r"\1[REDACTED]",
        message,
        flags=re.IGNORECASE,
    )
    sanitized = re.sub(
        r"(xi-api-key|deepgram_api_key|elevenlabs_api_key|api_key|access_token|token|secret)(\s*[:=]\s*)[^\s,;\"']+",
        r"\1\2[REDACTED]",
        sanitized,
        flags=re.IGNORECASE,
    )
    sanitized = re.sub(r"sk_[A-Za-z0-9]{12,}", "[REDACTED_API_KEY]", sanitized)
    sanitized = re.sub(r"dg_[A-Za-z0-9]{12,}", "[REDACTED_API_KEY]", sanitized)
    return sanitized


def normalize_and_validate_voice_id(voice_id: Optional[str]) -> Optional[str]:
    """Normalize optional voice_id and enforce safe identifier constraints."""
    if voice_id is None:
        return None
    if not isinstance(voice_id, str):
        raise ValueError("voice_id must be a string.")
    cleaned = voice_id.strip()
    if not cleaned:
        return None
    if len(cleaned) > 100:
        raise ValueError("Voice ID cannot exceed 100 characters.")
    if not VALID_VOICE_ID_REGEX.fullmatch(cleaned):
        raise ValueError(
            "Voice ID must be 2 to 100 characters and contain only letters, digits, hyphens, or underscores."
        )
    return cleaned


def format_spoken_response(text: str) -> str:
    """Remove residual Markdown syntax so assistant text reads naturally via TTS."""
    if not isinstance(text, str):
        return ""
    cleaned = text.strip()
    if not cleaned:
        return ""
    # Strip markdown links `[label](url)` -> `label`
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
    # Strip fenced code block markers and inline code backticks
    cleaned = re.sub(r"```[A-Za-z0-9_-]*\n?", "", cleaned)
    cleaned = cleaned.replace("```", "").replace("`", "")
    # Strip headings, bold/italic markers, and leading bullet/numbered markers per line
    lines = []
    for raw_line in cleaned.splitlines():
        line = re.sub(r"^\s{0,3}#{1,6}\s+", "", raw_line)
        line = re.sub(r"^\s*[-*•]\s+", "", line)
        line = re.sub(r"^\s*\d+\.\s+", "", line)
        line = line.replace("**", "").replace("__", "")
        line = re.sub(r"(?<!\w)\*([^*]+)\*(?!\w)", r"\1", line)
        line = line.strip()
        if line:
            lines.append(line)
    normalized = " ".join(lines)
    return re.sub(r"\s{2,}", " ", normalized).strip()


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(encoded: str) -> bytes:
    padding = "=" * ((4 - (len(encoded) % 4)) % 4)
    return base64.urlsafe_b64decode((encoded + padding).encode("ascii"))


def _resolve_voice_signing_secret(secret_override: Optional[str] = None) -> str:
    if secret_override is not None:
        raw = secret_override.strip()
    else:
        settings = get_settings()
        ws_secret = getattr(settings, "VOICE_WS_TOKEN_SECRET", None)
        if isinstance(ws_secret, SecretStr):
            raw = ws_secret.get_secret_value().strip()
        elif isinstance(ws_secret, str):
            raw = ws_secret.strip()
        else:
            raw = ""
        if not raw:
            widget_secret = getattr(settings, "WIDGET_TOKEN_SECRET", None)
            raw = widget_secret.strip() if isinstance(widget_secret, str) else ""

    if not raw or len(raw) < MIN_VOICE_TOKEN_SECRET_LENGTH:
        raise VoiceTokenConfigurationError(
            "VOICE_WS_TOKEN_SECRET (or WIDGET_TOKEN_SECRET) must be at least 32 characters."
        )
    return raw


def generate_voice_ws_token(
    *,
    session_id: uuid.UUID,
    business_id: uuid.UUID,
    user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    expire_seconds: Optional[int] = None,
    issued_at: Optional[datetime] = None,
    secret: Optional[str] = None,
) -> str:
    """Create a short-lived HMAC-SHA256 signed WebSocket session token."""
    signing_secret = _resolve_voice_signing_secret(secret)
    settings = get_settings()
    ttl = int(
        expire_seconds
        if expire_seconds is not None
        else getattr(settings, "VOICE_WS_TOKEN_EXPIRE_SECONDS", 120)
    )
    if ttl <= 0:
        raise ValueError("expire_seconds must be positive.")

    now = issued_at or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    exp = now + timedelta(seconds=ttl)

    payload_dict = {
        "typ": "voice_ws",
        "sid": str(session_id),
        "bid": str(business_id),
        "uid": str(user_id),
        "cid": str(conversation_id),
        "jti": secrets.token_hex(16),
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    encoded_payload = _b64url_encode(
        json.dumps(payload_dict, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    signature = hmac.new(
        signing_secret.encode("utf-8"),
        encoded_payload.encode("ascii"),
        hashlib.sha256,
    ).digest()
    return f"{encoded_payload}.{_b64url_encode(signature)}"


def verify_voice_ws_token(
    token: str,
    *,
    secret: Optional[str] = None,
    now: Optional[datetime] = None,
) -> VoiceTokenPayload:
    """Verify voice WebSocket token signature, scope, and expiration."""
    if not isinstance(token, str) or "." not in token.strip():
        raise VoiceTokenError("Malformed voice WebSocket token.")
    parts = token.strip().split(".")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise VoiceTokenError("Malformed voice WebSocket token format.")

    signing_secret = _resolve_voice_signing_secret(secret)
    encoded_payload, encoded_sig = parts
    expected_sig = hmac.new(
        signing_secret.encode("utf-8"),
        encoded_payload.encode("ascii"),
        hashlib.sha256,
    ).digest()
    expected_sig_b64 = _b64url_encode(expected_sig)
    try:
        provided_sig = _b64url_decode(encoded_sig)
    except Exception as exc:
        raise VoiceTokenError("Malformed voice WebSocket token signature.") from exc

    # Verify both raw digest and canonical unpadded base64url encoding to prevent
    # non-canonical trailing-bit malleability on 32-byte HMAC-SHA256 signatures.
    try:
        encoded_sig_ascii = encoded_sig.encode("ascii")
    except UnicodeEncodeError as exc:
        raise VoiceTokenError("Malformed voice WebSocket token signature.") from exc

    if not (
        hmac.compare_digest(provided_sig, expected_sig)
        and hmac.compare_digest(encoded_sig_ascii, expected_sig_b64.encode("ascii"))
    ):
        raise VoiceTokenInvalidSignatureError("Invalid voice WebSocket token signature.")

    try:
        payload_data = json.loads(_b64url_decode(encoded_payload).decode("utf-8"))
    except Exception as exc:
        raise VoiceTokenError("Malformed voice WebSocket token payload.") from exc

    if not isinstance(payload_data, dict) or payload_data.get("typ") != "voice_ws":
        raise VoiceTokenError("Invalid voice WebSocket token scope.")

    current_time = now or datetime.now(timezone.utc)
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=timezone.utc)

    try:
        iat_ts = int(payload_data["iat"])
        exp_ts = int(payload_data["exp"])
        session_id = uuid.UUID(str(payload_data["sid"]))
        business_id = uuid.UUID(str(payload_data["bid"]))
        user_id = uuid.UUID(str(payload_data["uid"]))
        conversation_id = uuid.UUID(str(payload_data["cid"]))
        jti = str(payload_data["jti"]).strip()
    except Exception as exc:
        raise VoiceTokenError("Incomplete voice WebSocket token claims.") from exc

    if not jti:
        raise VoiceTokenError("Missing voice WebSocket token nonce.")

    if int(current_time.timestamp()) >= exp_ts:
        raise VoiceTokenExpiredError("Voice WebSocket token has expired.")

    return VoiceTokenPayload(
        session_id=session_id,
        business_id=business_id,
        user_id=user_id,
        conversation_id=conversation_id,
        jti=jti,
        issued_at=datetime.fromtimestamp(iat_ts, tz=timezone.utc),
        expires_at=datetime.fromtimestamp(exp_ts, tz=timezone.utc),
    )


def validate_voice_ws_origin(
    raw_origin: Optional[str],
    *,
    allowed_origins: Optional[Iterable[str]] = None,
) -> str:
    """Validate WebSocket handshake Origin against configured dashboard origins."""
    if not isinstance(raw_origin, str) or not raw_origin.strip():
        raise VoiceOriginError("Missing WebSocket Origin header.")
    normalized = normalize_origin(raw_origin)
    if not normalized:
        raise VoiceOriginError("Invalid WebSocket Origin header.")

    configured = (
        allowed_origins
        if allowed_origins is not None
        else getattr(get_settings(), "CORS_ORIGINS", [])
    )
    allowed_set = {
        norm
        for entry in (configured or ())
        if isinstance(entry, str) and entry.strip() != "*"
        for norm in (normalize_origin(entry),)
        if norm
    }
    if normalized not in allowed_set:
        raise VoiceOriginError("Origin is not authorized for voice WebSocket sessions.")
    return normalized
