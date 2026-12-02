"""Internal server-to-server HMAC-SHA256 authentication & Redis replay protection.

Security protocol (Phase 7B.1.4):
- Shared server-only secret `INTERNAL_WIDGET_CONFIG_SECRET` (>= 32 characters).
- Canonical signing string:
  `v1\\nGET\\n/api/v1/internal/widget/embed-config\\n<canonical-public-widget-uuid>\\n<unix-timestamp>\\n<nonce>`
- Signature: lowercase HMAC-SHA256 hex digest verified with `hmac.compare_digest`.
- Timestamp window: +/- 60 seconds from server UTC epoch seconds.
- Replay prevention: atomic Redis `SET internal_widget_config:nonce:{nonce} "1" EX 120 NX`
  executed ONLY after signature & timestamp verification succeed.
- Fails closed with sanitized HTTP 503 if the signing secret is missing/weak or Redis is unavailable.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import time
from typing import Optional, Union
import uuid

from fastapi import HTTPException, status
from pydantic import SecretStr
from redis.exceptions import RedisError

from app.core.config import get_settings
from app.core.logging import logger
from app.core.redis import get_redis_client

INTERNAL_AUTH_PROTOCOL_VERSION = "v1"
INTERNAL_WIDGET_EMBED_CONFIG_PATH = "/api/v1/internal/widget/embed-config"
INTERNAL_TIMESTAMP_HEADER = "X-AgentDesk-Internal-Timestamp"
INTERNAL_NONCE_HEADER = "X-AgentDesk-Internal-Nonce"
INTERNAL_SIGNATURE_HEADER = "X-AgentDesk-Internal-Signature"

MIN_INTERNAL_SECRET_LENGTH = 32
INTERNAL_TIMESTAMP_SKEW_SECONDS = 60
INTERNAL_NONCE_TTL_SECONDS = 120

_TIMESTAMP_PATTERN = re.compile(r"^\d{1,12}$")
_NONCE_PATTERN = re.compile(r"^[A-Za-z0-9_-]{24,128}$")
_HEX_SIGNATURE_PATTERN = re.compile(r"^[0-9a-f]{64}$")


def _resolve_internal_secret(secret_override: Optional[Union[str, SecretStr]] = None) -> str:
    """Extracts and validates the internal HMAC secret, failing closed with HTTP 503."""
    raw = (
        secret_override
        if secret_override is not None
        else get_settings().INTERNAL_WIDGET_CONFIG_SECRET
    )

    if isinstance(raw, SecretStr):
        secret_str = raw.get_secret_value()
    elif isinstance(raw, str):
        secret_str = raw
    else:
        secret_str = ""

    stripped = secret_str.strip()
    if len(stripped) < MIN_INTERNAL_SECRET_LENGTH:
        logger.error("INTERNAL_WIDGET_CONFIG_SECRET is missing or shorter than 32 characters.")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Internal widget configuration authentication is temporarily unavailable.",
            headers={"Retry-After": "5"},
        )

    return stripped


def build_internal_embed_config_canonical_message(
    *,
    method: str = "GET",
    path: str = INTERNAL_WIDGET_EMBED_CONFIG_PATH,
    public_widget_id: uuid.UUID,
    timestamp: Union[int, str],
    nonce: str,
) -> str:
    """Builds the deterministic canonical signing payload shared between Python and Node.js."""
    canonical_method = method.strip().upper()
    canonical_path = path.strip()
    canonical_widget_id = str(public_widget_id).lower()
    canonical_timestamp = str(timestamp).strip()
    canonical_nonce = nonce.strip()

    return (
        f"{INTERNAL_AUTH_PROTOCOL_VERSION}\n"
        f"{canonical_method}\n"
        f"{canonical_path}\n"
        f"{canonical_widget_id}\n"
        f"{canonical_timestamp}\n"
        f"{canonical_nonce}"
    )


def sign_internal_embed_config_request(
    *,
    secret: Union[str, SecretStr],
    public_widget_id: uuid.UUID,
    timestamp: Union[int, str],
    nonce: str,
    method: str = "GET",
    path: str = INTERNAL_WIDGET_EMBED_CONFIG_PATH,
) -> str:
    """Computes the lowercase HMAC-SHA256 hex signature for an internal embed-config call."""
    validated_secret = _resolve_internal_secret(secret_override=secret)
    canonical_message = build_internal_embed_config_canonical_message(
        method=method,
        path=path,
        public_widget_id=public_widget_id,
        timestamp=timestamp,
        nonce=nonce,
    )
    return hmac.new(
        validated_secret.encode("utf-8"),
        canonical_message.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


async def _consume_nonce_atomically(nonce: str, redis_client: Optional[object] = None) -> None:
    """Atomically stores nonce in Redis with 120s TTL or rejects replays with HTTP 401.

    Fails closed with sanitized HTTP 503 if Redis is unavailable.
    """
    nonce_key = f"internal_widget_config:nonce:{nonce}"
    try:
        client = redis_client if redis_client is not None else get_redis_client()
        if client is None:
            raise RedisError("Redis client is not initialized.")

        acquired = await client.set(
            nonce_key,
            "1",
            ex=INTERNAL_NONCE_TTL_SECONDS,
            nx=True,
        )
    except HTTPException:
        raise
    except (RedisError, OSError, TimeoutError, ValueError, TypeError) as exc:
        logger.error(f"Redis unavailable during internal widget nonce verification: {exc}")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Internal widget authentication service temporarily unavailable. Please retry shortly.",
            headers={"Retry-After": "5"},
        ) from exc
    except Exception as exc:
        logger.error(f"Unexpected Redis failure during internal widget nonce verification: {exc}")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Internal widget authentication service temporarily unavailable. Please retry shortly.",
            headers={"Retry-After": "5"},
        ) from exc

    if not acquired:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or replayed internal authentication credentials.",
        )


async def verify_internal_widget_config_request(
    *,
    public_widget_id: uuid.UUID,
    timestamp_header: Optional[str],
    nonce_header: Optional[str],
    signature_header: Optional[str],
    method: str = "GET",
    path: str = INTERNAL_WIDGET_EMBED_CONFIG_PATH,
    now_epoch_seconds: Optional[int] = None,
    secret_override: Optional[Union[str, SecretStr]] = None,
    redis_client: Optional[object] = None,
) -> None:
    """Authenticates and replay-protects an internal embed-config request.

    Verification sequence:
    1. Validate internal HMAC secret presence and entropy (HTTP 503 if missing/weak).
    2. Require timestamp, nonce, and lowercase hex signature headers (HTTP 401 if missing/malformed).
    3. Verify Unix timestamp falls within +/- 60 seconds of current UTC time (HTTP 401).
    4. Verify lowercase HMAC-SHA256 digest via constant-time compare_digest (HTTP 401).
    5. Atomically reserve the nonce in Redis via SET NX EX 120 (HTTP 401 on replay, 503 on outage).
    """
    secret = _resolve_internal_secret(secret_override=secret_override)

    if not timestamp_header or not nonce_header or not signature_header:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing internal authentication credentials.",
        )

    raw_ts = timestamp_header.strip()
    raw_nonce = nonce_header.strip()
    raw_sig = signature_header.strip()

    if not _TIMESTAMP_PATTERN.fullmatch(raw_ts):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid internal authentication timestamp.",
        )

    if not _NONCE_PATTERN.fullmatch(raw_nonce):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid internal authentication nonce.",
        )

    if not _HEX_SIGNATURE_PATTERN.fullmatch(raw_sig):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid internal authentication signature.",
        )

    parsed_ts = int(raw_ts)
    current_ts = int(time.time()) if now_epoch_seconds is None else int(now_epoch_seconds)
    if abs(current_ts - parsed_ts) > INTERNAL_TIMESTAMP_SKEW_SECONDS:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Expired or invalid internal authentication timestamp.",
        )

    canonical_message = build_internal_embed_config_canonical_message(
        method=method,
        path=path,
        public_widget_id=public_widget_id,
        timestamp=raw_ts,
        nonce=raw_nonce,
    )
    expected_sig = hmac.new(
        secret.encode("utf-8"),
        canonical_message.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(raw_sig, expected_sig):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid internal authentication signature.",
        )

    await _consume_nonce_atomically(raw_nonce, redis_client=redis_client)
