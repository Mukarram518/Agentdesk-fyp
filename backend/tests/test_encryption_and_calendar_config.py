"""Unit tests for Phase 10 Step 1: AES-256-GCM secret encryption and configuration."""

import base64
import logging
import os
import secrets
from uuid import uuid4

import pytest
from pydantic import SecretStr, ValidationError

from app.core.config import Settings, get_settings
from app.core.encryption import (
    CURRENT_KEY_VERSION,
    EncryptionConfigurationError,
    EncryptionOperationError,
    decrypt_secret,
    encrypt_secret,
    parse_encryption_key,
    resolve_encryption_key,
)


def _generate_base64_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")


class TestEncryptionKeyValidation:
    def test_accepts_base64_urlsafe_and_hex_32_byte_keys(self):
        raw_key = os.urandom(32)
        std_b64 = base64.b64encode(raw_key).decode("ascii")
        url_b64 = base64.urlsafe_b64encode(raw_key).decode("ascii")
        unpadded_url_b64 = url_b64.rstrip("=")
        hex_key = raw_key.hex()

        assert parse_encryption_key(std_b64) == raw_key
        assert parse_encryption_key(url_b64) == raw_key
        assert parse_encryption_key(unpadded_url_b64) == raw_key
        assert parse_encryption_key(hex_key) == raw_key
        assert parse_encryption_key(SecretStr(url_b64)) == raw_key
        assert parse_encryption_key(raw_key) == raw_key

    @pytest.mark.parametrize(
        "bad_key",
        [
            "",
            "   ",
            "short-secret",
            base64.urlsafe_b64encode(b"too-short-16byte").decode("ascii"),
            base64.urlsafe_b64encode(os.urandom(31)).decode("ascii"),
            base64.urlsafe_b64encode(os.urandom(33)).decode("ascii"),
            "z" * 64,
            "not!valid!base64!",
        ],
    )
    def test_rejects_malformed_or_wrong_length_keys(self, bad_key):
        with pytest.raises(EncryptionConfigurationError):
            parse_encryption_key(bad_key)

    def test_fail_closed_when_encryption_key_missing(self, monkeypatch):
        monkeypatch.setattr(get_settings(), "ENCRYPTION_KEY", None)
        with pytest.raises(EncryptionConfigurationError):
            resolve_encryption_key()
        with pytest.raises(EncryptionConfigurationError):
            encrypt_secret("refresh-token-value", business_id=uuid4())
        with pytest.raises(EncryptionConfigurationError):
            decrypt_secret("v1:AAAA", business_id=uuid4())


class TestSecretEncryptionDecryption:
    def test_round_trip_ascii_and_unicode_with_uuid_and_str_business_id(self):
        key = _generate_base64_key()
        business_uuid = uuid4()
        secret_value = "1//0gRefreshToken-Urdu-\u0633\u0644\u0627\u0645"

        encrypted = encrypt_secret(
            secret_value,
            business_id=business_uuid,
            encryption_key=key,
        )

        assert encrypted.startswith(f"{CURRENT_KEY_VERSION}:")
        assert secret_value not in encrypted
        assert decrypt_secret(encrypted, business_id=business_uuid, encryption_key=key) == secret_value
        assert (
            decrypt_secret(
                encrypted,
                business_id=str(business_uuid).upper(),
                encryption_key=key,
            )
            == secret_value
        )

    def test_fresh_nonce_produces_distinct_ciphertexts_per_call(self):
        key = _generate_base64_key()
        business_id = uuid4()
        plaintext = "same-oauth-refresh-token"

        cipher_one = encrypt_secret(plaintext, business_id=business_id, encryption_key=key)
        cipher_two = encrypt_secret(plaintext, business_id=business_id, encryption_key=key)

        assert cipher_one != cipher_two

        nonce_one = base64.urlsafe_b64decode(cipher_one.split(":", 1)[1])[:12]
        nonce_two = base64.urlsafe_b64decode(cipher_two.split(":", 1)[1])[:12]
        assert len(nonce_one) == 12
        assert len(nonce_two) == 12
        assert nonce_one != nonce_two

        assert decrypt_secret(cipher_one, business_id=business_id, encryption_key=key) == plaintext
        assert decrypt_secret(cipher_two, business_id=business_id, encryption_key=key) == plaintext

    def test_wrong_key_is_rejected(self):
        key_a = _generate_base64_key()
        key_b = _generate_base64_key()
        business_id = uuid4()
        encrypted = encrypt_secret("secret-token", business_id=business_id, encryption_key=key_a)

        with pytest.raises(EncryptionOperationError):
            decrypt_secret(encrypted, business_id=business_id, encryption_key=key_b)

    def test_wrong_business_id_aad_is_rejected(self):
        key = _generate_base64_key()
        business_a = uuid4()
        business_b = uuid4()
        encrypted = encrypt_secret("tenant-a-token", business_id=business_a, encryption_key=key)

        with pytest.raises(EncryptionOperationError):
            decrypt_secret(encrypted, business_id=business_b, encryption_key=key)

    def test_tampered_ciphertext_is_rejected(self):
        key = _generate_base64_key()
        business_id = uuid4()
        encrypted = encrypt_secret("sensitive-token", business_id=business_id, encryption_key=key)

        version, encoded_blob = encrypted.split(":", 1)
        raw = bytearray(base64.urlsafe_b64decode(encoded_blob))
        raw[-1] ^= 0xFF
        tampered = f"{version}:{base64.urlsafe_b64encode(bytes(raw)).decode('ascii')}"

        with pytest.raises(EncryptionOperationError):
            decrypt_secret(tampered, business_id=business_id, encryption_key=key)

    @pytest.mark.parametrize(
        "malformed_payload",
        [
            "",
            "   ",
            "no-version-delimiter",
            "v2:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
            "v1:",
            "v1:not-valid-base64!!!",
            f"v1:{base64.urlsafe_b64encode(b'short-payload').decode('ascii')}",
            f"v1:{base64.urlsafe_b64encode(os.urandom(28)).decode('ascii')}",
        ],
    )
    def test_malformed_payloads_are_rejected(self, malformed_payload):
        key = _generate_base64_key()
        with pytest.raises(EncryptionOperationError):
            decrypt_secret(malformed_payload, business_id=uuid4(), encryption_key=key)

    def test_empty_plaintext_and_empty_business_id_are_rejected(self):
        key = _generate_base64_key()
        with pytest.raises(EncryptionOperationError):
            encrypt_secret("", business_id=uuid4(), encryption_key=key)
        with pytest.raises(EncryptionOperationError):
            encrypt_secret("valid-secret", business_id="   ", encryption_key=key)

    def test_never_logs_or_raises_secrets_or_keys(self, caplog):
        key = secrets.token_hex(32)
        secret_plaintext = "top-secret-refresh-token-do-not-leak"
        business_id = uuid4()

        with caplog.at_level(logging.DEBUG, logger="app.core.encryption"):
            encrypted = encrypt_secret(secret_plaintext, business_id=business_id, encryption_key=key)
            assert decrypt_secret(encrypted, business_id=business_id, encryption_key=key) == secret_plaintext

            with pytest.raises(EncryptionOperationError) as wrong_tenant_exc:
                decrypt_secret(encrypted, business_id=uuid4(), encryption_key=key)
            assert secret_plaintext not in str(wrong_tenant_exc.value)
            assert key not in str(wrong_tenant_exc.value)

        log_output = caplog.text
        assert secret_plaintext not in log_output
        assert key not in log_output


class TestCalendarAndEncryptionSettings:
    def test_backward_compatible_startup_without_encryption_key(self, monkeypatch):
        monkeypatch.delenv("ENCRYPTION_KEY", raising=False)
        monkeypatch.delenv("CALENDAR_PROVIDER", raising=False)
        monkeypatch.delenv("GOOGLE_CALENDAR_REDIRECT_URI", raising=False)
        monkeypatch.delenv("GOOGLE_CALENDAR_TIMEOUT_SECONDS", raising=False)

        settings = Settings(_env_file=None)
        assert settings.ENCRYPTION_KEY is None
        assert settings.CALENDAR_PROVIDER == "mock"
        assert (
            settings.GOOGLE_CALENDAR_REDIRECT_URI
            == "http://localhost:8000/api/v1/integrations/google-calendar/callback"
        )
        assert settings.GOOGLE_CALENDAR_TIMEOUT_SECONDS == 8.0
        assert settings.GOOGLE_REDIRECT_URI == "http://localhost:8000/api/v1/auth/google/callback"

    def test_empty_encryption_key_string_normalizes_to_none(self):
        settings = Settings(_env_file=None, ENCRYPTION_KEY="   ")
        assert settings.ENCRYPTION_KEY is None

    def test_settings_uses_env_encryption_key_via_get_settings(self, monkeypatch):
        key = _generate_base64_key()
        monkeypatch.setenv("ENCRYPTION_KEY", key)
        loaded_settings = Settings(_env_file=None)
        assert loaded_settings.ENCRYPTION_KEY is not None

        monkeypatch.setattr(get_settings(), "ENCRYPTION_KEY", loaded_settings.ENCRYPTION_KEY)
        business_id = uuid4()
        encrypted = encrypt_secret("env-bound-secret", business_id=business_id)
        assert decrypt_secret(encrypted, business_id=business_id) == "env-bound-secret"

    def test_calendar_settings_validation(self):
        valid_google = Settings(
            _env_file=None,
            CALENDAR_PROVIDER=" Google ",
            GOOGLE_CALENDAR_REDIRECT_URI="https://api.example.com/api/v1/integrations/google-calendar/callback",
            GOOGLE_CALENDAR_TIMEOUT_SECONDS=12.5,
        )
        assert valid_google.CALENDAR_PROVIDER == "google"
        assert valid_google.GOOGLE_CALENDAR_TIMEOUT_SECONDS == 12.5

        with pytest.raises(ValidationError):
            Settings(_env_file=None, CALENDAR_PROVIDER="outlook")

        with pytest.raises(ValidationError):
            Settings(_env_file=None, GOOGLE_CALENDAR_TIMEOUT_SECONDS=0)

        with pytest.raises(ValidationError):
            Settings(_env_file=None, GOOGLE_CALENDAR_TIMEOUT_SECONDS=61.0)

        with pytest.raises(ValidationError):
            Settings(_env_file=None, GOOGLE_CALENDAR_REDIRECT_URI="ftp://example.com/callback")

        with pytest.raises(ValidationError):
            Settings(_env_file=None, ENCRYPTION_KEY="invalid-key")
