"""Cryptographic and password security utilities for AgentDesk."""

import hashlib
import hmac
import secrets
from typing import Optional
import uuid
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, VerificationError, InvalidHash, Argon2Error

from app.core.validators import validate_password_strength

__all__ = [
    "dummy_verify_password",
    "generate_reset_token",
    "generate_session_token",
    "generate_verification_code",
    "hash_password",
    "hash_reset_token",
    "hash_session_token",
    "hash_verification_code",
    "validate_password_strength",
    "verify_password",
    "verify_verification_code",
]

# Argon2id password hasher instance with recommended parameters
_password_hasher = PasswordHasher(
    time_cost=2,
    memory_cost=65536,  # 64 MB
    parallelism=2,
    hash_len=32,
    salt_len=16,
)

# Precomputed dummy hash for constant-time comparison when an email does not exist
# Prevents user enumeration via timing attacks
_DUMMY_ARGON2_HASH = _password_hasher.hash("dummy_constant_time_salt_password_12345!")


def hash_password(password: str) -> str:
    """Hashes a plaintext password using Argon2id."""
    return _password_hasher.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verifies a plaintext password against an Argon2id hash safely."""
    if not hashed_password or not plain_password:
        return False
    try:
        return _password_hasher.verify(hashed_password, plain_password)
    except (VerifyMismatchError, VerificationError, InvalidHash, Argon2Error):
        return False


def dummy_verify_password() -> None:
    """Performs a dummy Argon2id verification to equalize response timing."""
    try:
        _password_hasher.verify(_DUMMY_ARGON2_HASH, "incorrect_dummy_guess")
    except (VerifyMismatchError, VerificationError, InvalidHash, Argon2Error):
        pass


def generate_session_token() -> str:
    """Generates a cryptographically secure 256-bit random URL-safe session token."""
    return secrets.token_urlsafe(32)


def hash_session_token(token: str) -> str:
    """Computes SHA-256 digest of a session token for secure database persistence."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_verification_code() -> str:
    """Generates a cryptographically secure 6-digit numeric email verification code."""
    return f"{secrets.randbelow(1_000_000):06d}"


def hash_verification_code(code: str, user_id: uuid.UUID) -> str:
    """Hashes a 6-digit verification code with a per-challenge random salt and user binding."""
    salt = secrets.token_hex(16)
    digest = hashlib.sha256(f"{salt}:{user_id}:{code}".encode("utf-8")).hexdigest()
    return f"{salt}:{digest}"


def verify_verification_code(
    code: str,
    stored_hash: Optional[str],
    user_id: uuid.UUID,
) -> bool:
    """Constant-time verification of a 6-digit code against its stored salted hash."""
    if not code or not stored_hash or ":" not in stored_hash:
        return False
    salt, expected_digest = stored_hash.split(":", 1)
    if not salt or not expected_digest:
        return False
    candidate_digest = hashlib.sha256(f"{salt}:{user_id}:{code}".encode("utf-8")).hexdigest()
    return hmac.compare_digest(candidate_digest, expected_digest)


def generate_reset_token() -> str:
    """Generates a cryptographically secure 256-bit single-use password reset token."""
    return secrets.token_urlsafe(32)


def hash_reset_token(token: str) -> str:
    """Computes SHA-256 digest of a password reset token for secure lookup."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
