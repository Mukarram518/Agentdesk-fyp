"""Versioned tenant-bound AES-256-GCM secret encryption utility (Phase 10 Step 1)."""

import base64
import binascii
import logging
import os
from typing import Optional, Union
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import SecretStr

from app.core.config import get_settings
from app.core.exceptions import AgentDeskException, ConfigurationError

logger = logging.getLogger(__name__)

CURRENT_KEY_VERSION = "v1"
KEY_SIZE_BYTES = 32
NONCE_SIZE_BYTES = 12
GCM_TAG_SIZE_BYTES = 16
AAD_PREFIX = "agentdesk:v1:business:"


class SecretEncryptionError(AgentDeskException):
    """Base error for secret encryption/decryption failures without exposing secrets."""

    def __init__(
        self,
        message: str = "Secret encryption operation failed",
        status_code: int = 500,
    ) -> None:
        super().__init__(message=message, status_code=status_code)


class EncryptionConfigurationError(ConfigurationError, SecretEncryptionError):
    """Raised when ENCRYPTION_KEY is missing, empty, or malformed."""

    def __init__(self, message: str = "Encryption key is not properly configured") -> None:
        super().__init__(message=message)


class EncryptionOperationError(SecretEncryptionError):
    """Raised when encryption/decryption inputs, AAD, or ciphertext fail validation."""

    def __init__(self, message: str = "Failed to process encrypted secret") -> None:
        super().__init__(message=message, status_code=500)


def _extract_raw_key_string(
    encryption_key: Optional[Union[str, SecretStr]],
) -> Optional[str]:
    if encryption_key is None:
        return None
    if isinstance(encryption_key, SecretStr):
        return encryption_key.get_secret_value()
    if isinstance(encryption_key, str):
        return encryption_key
    raise EncryptionConfigurationError("Encryption key must be provided as a string or SecretStr")


def parse_encryption_key(
    encryption_key: Union[str, SecretStr, bytes],
) -> bytes:
    """Decode and strictly validate a 32-byte encryption key.

    Supports:
    - Raw 32-byte `bytes`
    - 64-character hexadecimal string
    - Standard or URL-safe Base64 encoding of exactly 32 bytes
    """
    if isinstance(encryption_key, bytes):
        if len(encryption_key) != KEY_SIZE_BYTES:
            raise EncryptionConfigurationError("Encryption key must decode to exactly 32 bytes")
        return encryption_key

    raw_str = _extract_raw_key_string(encryption_key)
    if raw_str is None or not raw_str.strip():
        raise EncryptionConfigurationError("ENCRYPTION_KEY is missing or empty")

    candidate = raw_str.strip()
    decoded: Optional[bytes] = None

    if len(candidate) == KEY_SIZE_BYTES * 2:
        try:
            decoded = bytes.fromhex(candidate)
        except ValueError:
            decoded = None

    if decoded is None:
        normalized = candidate.replace("-", "+").replace("_", "/")
        remainder = len(normalized) % 4
        if remainder == 1:
            raise EncryptionConfigurationError("ENCRYPTION_KEY is not valid base64 or hex")
        if remainder:
            normalized = normalized + ("=" * (4 - remainder))
        try:
            decoded = base64.b64decode(normalized, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise EncryptionConfigurationError("ENCRYPTION_KEY is not valid base64 or hex") from exc

    if len(decoded) != KEY_SIZE_BYTES:
        raise EncryptionConfigurationError("ENCRYPTION_KEY must decode to exactly 32 bytes")

    return decoded


def resolve_encryption_key(
    encryption_key: Optional[Union[str, SecretStr, bytes]] = None,
) -> bytes:
    """Resolve and validate the active 32-byte encryption key, failing closed if absent."""
    if encryption_key is not None:
        return parse_encryption_key(encryption_key)

    settings = get_settings()
    configured = getattr(settings, "ENCRYPTION_KEY", None)
    if configured is None:
        raise EncryptionConfigurationError("ENCRYPTION_KEY must be configured before encrypting or decrypting secrets")

    return parse_encryption_key(configured)


def _build_tenant_aad(business_id: Union[UUID, str]) -> bytes:
    """Build canonical tenant-bound Additional Authenticated Data for AES-GCM."""
    if business_id is None:
        raise EncryptionOperationError("business_id is required for tenant-bound encryption")

    if isinstance(business_id, UUID):
        canonical_id = str(business_id)
    elif isinstance(business_id, str):
        stripped = business_id.strip()
        if not stripped:
            raise EncryptionOperationError("business_id cannot be empty")
        try:
            canonical_id = str(UUID(stripped))
        except ValueError:
            canonical_id = stripped
    else:
        raise EncryptionOperationError("business_id must be a UUID or non-empty string")

    return f"{AAD_PREFIX}{canonical_id}".encode("utf-8")


def encrypt_secret(
    plaintext: str,
    *,
    business_id: Union[UUID, str],
    encryption_key: Optional[Union[str, SecretStr, bytes]] = None,
) -> str:
    """Encrypt a secret using AES-256-GCM bound to `business_id` as AAD.

    Output format: `v1:<urlsafe_base64(nonce_12_bytes || ciphertext || tag_16_bytes)>`.
    Never logs plaintext, key material, or decrypted secrets.
    """
    if not isinstance(plaintext, str) or not plaintext:
        raise EncryptionOperationError("Plaintext secret must be a non-empty string")

    key_bytes = resolve_encryption_key(encryption_key)
    aad = _build_tenant_aad(business_id)
    nonce = os.urandom(NONCE_SIZE_BYTES)

    try:
        aesgcm = AESGCM(key_bytes)
        ciphertext_with_tag = aesgcm.encrypt(nonce, plaintext.encode("utf-8"), aad)
    except Exception as exc:
        logger.error("Secret encryption failed due to cipher error")
        raise EncryptionOperationError("Failed to encrypt secret") from exc

    encoded_blob = base64.urlsafe_b64encode(nonce + ciphertext_with_tag).decode("ascii")
    return f"{CURRENT_KEY_VERSION}:{encoded_blob}"


def decrypt_secret(
    encrypted_payload: str,
    *,
    business_id: Union[UUID, str],
    encryption_key: Optional[Union[str, SecretStr, bytes]] = None,
) -> str:
    """Decrypt and authenticate a versioned AES-256-GCM secret payload for `business_id`.

    Rejects malformed payloads, unknown key versions, invalid keys, tampered
    ciphertexts, and mismatched tenant IDs. Never logs plaintext or keys.
    """
    if not isinstance(encrypted_payload, str) or not encrypted_payload.strip():
        raise EncryptionOperationError("Encrypted payload must be a non-empty string")

    parts = encrypted_payload.split(":")
    if len(parts) != 2:
        raise EncryptionOperationError("Malformed encrypted secret payload format")

    version, encoded_blob = parts
    if version != CURRENT_KEY_VERSION:
        raise EncryptionOperationError("Unsupported encrypted secret version")

    if not encoded_blob:
        raise EncryptionOperationError("Malformed encrypted secret payload data")

    key_bytes = resolve_encryption_key(encryption_key)
    aad = _build_tenant_aad(business_id)

    try:
        normalized_blob = encoded_blob.replace("-", "+").replace("_", "/")
        raw_bytes = base64.b64decode(normalized_blob, validate=True)
    except (binascii.Error, ValueError) as exc:
        logger.warning("Rejected malformed base64 encrypted secret payload")
        raise EncryptionOperationError("Malformed encrypted secret payload encoding") from exc

    min_length = NONCE_SIZE_BYTES + GCM_TAG_SIZE_BYTES + 1
    if len(raw_bytes) < min_length:
        logger.warning("Rejected truncated encrypted secret payload")
        raise EncryptionOperationError("Malformed encrypted secret payload length")

    nonce = raw_bytes[:NONCE_SIZE_BYTES]
    ciphertext_with_tag = raw_bytes[NONCE_SIZE_BYTES:]

    try:
        aesgcm = AESGCM(key_bytes)
        plaintext_bytes = aesgcm.decrypt(nonce, ciphertext_with_tag, aad)
        return plaintext_bytes.decode("utf-8")
    except InvalidTag as exc:
        logger.warning("Rejected encrypted secret due to authentication failure")
        raise EncryptionOperationError("Failed to authenticate encrypted secret") from exc
    except UnicodeDecodeError as exc:
        logger.warning("Rejected encrypted secret due to invalid UTF-8 plaintext")
        raise EncryptionOperationError("Decrypted secret is invalid UTF-8") from exc
    except Exception as exc:
        logger.error("Unexpected secret decryption error")
        raise EncryptionOperationError("Failed to decrypt secret") from exc
