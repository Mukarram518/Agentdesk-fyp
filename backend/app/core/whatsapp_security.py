"""Security utilities for Meta WhatsApp Cloud API webhook verification and payloads (Phase 11 Stage 3)."""

from __future__ import annotations

import hashlib
import hmac
import re
from typing import Optional, Union

from fastapi import HTTPException, Request, status
from pydantic import SecretStr

from app.core.config import get_settings
from app.core.logging import logger

WHATSAPP_SIGNATURE_HEADER = "X-Hub-Signature-256"
MAX_WHATSAPP_WEBHOOK_PAYLOAD_BYTES = 262_144  # 256 KB
MAX_WHATSAPP_CHALLENGE_LENGTH = 512

_SIGNATURE_PATTERN = re.compile(r"^sha256=([0-9a-f]{64})$", re.IGNORECASE)


def _extract_secret_value(raw: Optional[Union[str, SecretStr]]) -> str:
    if raw is None:
        return ""
    if isinstance(raw, SecretStr):
        return raw.get_secret_value().strip()
    if isinstance(raw, str):
        return raw.strip()
    return ""


def verify_whatsapp_challenge(
    *,
    mode: Optional[str],
    verify_token: Optional[str],
    challenge: Optional[str],
    configured_verify_token: Optional[Union[str, SecretStr]] = None,
) -> str:
    """Verify Meta webhook subscription GET parameters using constant-time comparison.

    Security rules:
    - Fails closed with HTTP 503 if `WHATSAPP_VERIFY_TOKEN` is not configured.
    - Rejects missing/blank parameters with HTTP 400.
    - Rejects non-'subscribe' mode or mismatched verify token with HTTP 403.
    - Never logs tokens or secret values.
    """
    expected_token = _extract_secret_value(
        configured_verify_token
        if configured_verify_token is not None
        else getattr(get_settings(), "WHATSAPP_VERIFY_TOKEN", None)
    )
    if not expected_token:
        logger.error("WhatsApp webhook GET verification rejected: WHATSAPP_VERIFY_TOKEN is unset.")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="WhatsApp webhook verification is not configured.",
        )

    if not isinstance(mode, str) or not mode.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing hub.mode parameter.",
        )
    if not isinstance(verify_token, str) or not verify_token.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing hub.verify_token parameter.",
        )
    if not isinstance(challenge, str) or not challenge.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing hub.challenge parameter.",
        )
    if len(challenge) > MAX_WHATSAPP_CHALLENGE_LENGTH:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid hub.challenge parameter.",
        )

    if mode.strip() != "subscribe":
        logger.warning("Rejected WhatsApp webhook GET challenge due to invalid hub.mode.")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Webhook verification failed.",
        )

    if not hmac.compare_digest(verify_token.strip(), expected_token):
        logger.warning("Rejected WhatsApp webhook GET challenge due to token mismatch.")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Webhook verification failed.",
        )

    return challenge


async def read_bounded_raw_body(
    request: Request,
    *,
    max_bytes: int = MAX_WHATSAPP_WEBHOOK_PAYLOAD_BYTES,
) -> bytes:
    """Read raw request body bytes while enforcing a strict maximum size limit."""
    raw_content_length = request.headers.get("content-length")
    if raw_content_length is not None:
        try:
            declared_length = int(raw_content_length.strip())
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid Content-Length header.",
            )
        if declared_length < 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid Content-Length header.",
            )
        if declared_length > max_bytes:
            logger.warning("Rejected oversized WhatsApp webhook payload (Content-Length=%s).", declared_length)
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Webhook payload exceeds maximum allowed size.",
            )

    chunks = bytearray()
    async for chunk in request.stream():
        if not chunk:
            continue
        if len(chunks) + len(chunk) > max_bytes:
            logger.warning("Rejected oversized WhatsApp webhook payload during body stream.")
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Webhook payload exceeds maximum allowed size.",
            )
        chunks.extend(chunk)

    return bytes(chunks)


def verify_whatsapp_signature(
    *,
    raw_body: bytes,
    signature_header: Optional[str],
    app_secret: Optional[Union[str, SecretStr]] = None,
) -> None:
    """Verify Meta `X-Hub-Signature-256` HMAC-SHA256 signature over exact raw body bytes.

    Security rules:
    - Fails closed with HTTP 503 if `WHATSAPP_APP_SECRET` is not configured.
    - Rejects missing header with HTTP 401.
    - Rejects malformed or mismatched signature with HTTP 403.
    - Uses `hmac.compare_digest` and never logs secrets or signatures.
    """
    secret = _extract_secret_value(
        app_secret
        if app_secret is not None
        else getattr(get_settings(), "WHATSAPP_APP_SECRET", None)
    )
    if not secret:
        logger.error("WhatsApp webhook POST rejected: WHATSAPP_APP_SECRET is unset.")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="WhatsApp webhook signature validation is not configured.",
        )

    if not isinstance(signature_header, str) or not signature_header.strip():
        logger.warning("Rejected WhatsApp webhook POST missing X-Hub-Signature-256 header.")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing webhook signature.",
        )

    match = _SIGNATURE_PATTERN.fullmatch(signature_header.strip())
    if match is None:
        logger.warning("Rejected WhatsApp webhook POST with malformed signature header format.")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid webhook signature.",
        )

    provided_digest = match.group(1).lower()
    expected_digest = hmac.new(
        secret.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(provided_digest, expected_digest):
        logger.warning("Rejected WhatsApp webhook POST due to HMAC signature mismatch.")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid webhook signature.",
        )
