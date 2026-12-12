"""Abstract MessagingProvider interface, typed WhatsApp models, and safe exceptions (Phase 11 Stage 2)."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
import re
from typing import Optional
import uuid

from app.core.exceptions import AgentDeskException, ConfigurationError

MAX_WHATSAPP_TEXT_LENGTH = 4096
_PHONE_STRIP_RE = re.compile(r"[\s().-]+")
_DIGITS_ONLY_RE = re.compile(r"^\d{7,15}$")


def sanitize_messaging_error_message(message: str) -> str:
    """Redact bearer tokens, access tokens, app secrets, and encrypted payloads from messages."""
    if not message:
        return ""
    sanitized = re.sub(
        r"(Bearer\s+)[A-Za-z0-9._~+/=-]+",
        r"\1[REDACTED]",
        message,
        flags=re.IGNORECASE,
    )
    sanitized = re.sub(
        r"(access_token|app_secret|verify_token|encryption_key|token|secret)(\s*[:=]\s*)[^\s,;\"']+",
        r"\1\2[REDACTED]",
        sanitized,
        flags=re.IGNORECASE,
    )
    sanitized = re.sub(r"EAA[A-Za-z0-9]{10,}", "[REDACTED_META_TOKEN]", sanitized)
    sanitized = re.sub(r"v1:[A-Za-z0-9_-]{20,}={0,2}", "[REDACTED_SECRET]", sanitized)
    return sanitized


def normalize_whatsapp_recipient(phone: str) -> str:
    """Normalize and validate an E.164 / WhatsApp phone number to digits-only format."""
    if not isinstance(phone, str) or not phone.strip():
        raise MessagingValidationError("recipient_phone must be a non-empty phone number.")
    cleaned = _PHONE_STRIP_RE.sub("", phone.strip())
    if cleaned.startswith("+"):
        cleaned = cleaned[1:]
    if not _DIGITS_ONLY_RE.fullmatch(cleaned):
        raise MessagingValidationError(
            "recipient_phone must contain 7 to 15 digits (optionally prefixed with '+')."
        )
    return cleaned


class MessagingProviderError(AgentDeskException):
    """Base exception for all messaging/WhatsApp provider failures with secret redaction."""

    def __init__(
        self,
        message: str = "Messaging provider error",
        *,
        provider_name: Optional[str] = None,
        status_code: int = 502,
        error_code: Optional[str] = None,
        is_retryable: bool = False,
        is_ambiguous: bool = False,
    ) -> None:
        clean_msg = sanitize_messaging_error_message(message)
        super().__init__(clean_msg, status_code=status_code)
        self.message = clean_msg
        self.provider_name = provider_name
        self.error_code = error_code
        self.is_retryable = bool(is_retryable)
        self.is_ambiguous = bool(is_ambiguous)


class MessagingConfigurationError(ConfigurationError, MessagingProviderError, ValueError):
    """Raised when messaging provider selection or configuration is invalid."""

    def __init__(
        self,
        message: str = "Messaging provider configuration is invalid",
        *,
        provider_name: Optional[str] = None,
    ) -> None:
        clean_msg = sanitize_messaging_error_message(message)
        ConfigurationError.__init__(self, clean_msg)
        self.message = clean_msg
        self.provider_name = provider_name
        self.error_code = "configuration_error"
        self.is_retryable = False
        self.is_ambiguous = False


class MessagingValidationError(MessagingProviderError, ValueError):
    """Raised when caller inputs (recipient phone, message body, credentials) fail validation."""

    def __init__(
        self,
        message: str = "Invalid messaging request parameters",
        *,
        provider_name: Optional[str] = None,
    ) -> None:
        super().__init__(
            message,
            provider_name=provider_name,
            status_code=400,
            error_code="validation_error",
        )


class MessagingAuthenticationError(MessagingProviderError):
    """Raised when business WhatsApp access token or encryption authentication fails."""

    def __init__(
        self,
        message: str = "WhatsApp authentication failed or access token is invalid/expired.",
        *,
        provider_name: Optional[str] = None,
        error_code: Optional[str] = "authentication_failed",
    ) -> None:
        super().__init__(
            message,
            provider_name=provider_name,
            status_code=401,
            error_code=error_code,
        )


class MessagingPermissionError(MessagingProviderError):
    """Raised when the connected WhatsApp Business account lacks permission to send to recipient."""

    def __init__(
        self,
        message: str = "WhatsApp account lacks permission for this messaging operation.",
        *,
        provider_name: Optional[str] = None,
        error_code: Optional[str] = "permission_denied",
    ) -> None:
        super().__init__(
            message,
            provider_name=provider_name,
            status_code=403,
            error_code=error_code,
        )


class MessagingRateLimitError(MessagingProviderError):
    """Raised when WhatsApp Cloud API rejects requests due to rate limiting (HTTP 429)."""

    def __init__(
        self,
        message: str = "WhatsApp messaging rate limit exceeded. Please retry later.",
        *,
        provider_name: Optional[str] = None,
        retry_after: Optional[float] = None,
        error_code: Optional[str] = "rate_limited",
        is_retryable: bool = True,
        is_ambiguous: bool = False,
    ) -> None:
        super().__init__(
            message,
            provider_name=provider_name,
            status_code=429,
            error_code=error_code,
            is_retryable=is_retryable,
            is_ambiguous=is_ambiguous,
        )
        self.retry_after = retry_after


class MessagingTimeoutError(MessagingProviderError):
    """Raised when a messaging provider HTTP call times out (defaults to ambiguous)."""

    def __init__(
        self,
        message: str = "WhatsApp messaging request timed out.",
        *,
        provider_name: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
        error_code: Optional[str] = "timeout",
        is_retryable: bool = False,
        is_ambiguous: bool = True,
    ) -> None:
        super().__init__(
            message,
            provider_name=provider_name,
            status_code=504,
            error_code=error_code,
            is_retryable=is_retryable,
            is_ambiguous=is_ambiguous,
        )
        self.timeout_seconds = timeout_seconds


class MessagingUnavailableError(MessagingProviderError):
    """Raised on network failures or upstream 5xx provider outages (defaults to ambiguous)."""

    def __init__(
        self,
        message: str = "WhatsApp messaging service is temporarily unavailable.",
        *,
        provider_name: Optional[str] = None,
        error_code: Optional[str] = "unavailable",
        is_retryable: bool = False,
        is_ambiguous: bool = True,
    ) -> None:
        super().__init__(
            message,
            provider_name=provider_name,
            status_code=503,
            error_code=error_code,
            is_retryable=is_retryable,
            is_ambiguous=is_ambiguous,
        )


class MessagingResponseError(MessagingProviderError):
    """Raised when the messaging provider returns an unexpected error or malformed response."""

    def __init__(
        self,
        message: str = "WhatsApp provider returned an invalid or failed response.",
        *,
        provider_name: Optional[str] = None,
        error_code: Optional[str] = "invalid_response",
        is_retryable: bool = False,
        is_ambiguous: bool = False,
    ) -> None:
        super().__init__(
            message,
            provider_name=provider_name,
            status_code=502,
            error_code=error_code,
            is_retryable=is_retryable,
            is_ambiguous=is_ambiguous,
        )


@dataclass(frozen=True, repr=False)
class WhatsAppCredentials:
    """Tenant-scoped encrypted WhatsApp Cloud API credentials for a single business."""

    business_id: uuid.UUID
    phone_number_id: str
    encrypted_access_token: str = field(repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.business_id, uuid.UUID):
            raise MessagingValidationError("business_id must be a valid UUID.")
        if not isinstance(self.phone_number_id, str) or not self.phone_number_id.strip():
            raise MessagingValidationError("phone_number_id must be a non-empty string.")
        if (
            not isinstance(self.encrypted_access_token, str)
            or not self.encrypted_access_token.strip()
        ):
            raise MessagingValidationError(
                "encrypted_access_token must be a non-empty encrypted payload."
            )

    def __repr__(self) -> str:
        return (
            f"WhatsAppCredentials(business_id={self.business_id!r}, "
            f"phone_number_id={self.phone_number_id!r})"
        )


@dataclass(frozen=True)
class WhatsAppSendTextRequest:
    """Typed request payload for sending an outbound WhatsApp text message."""

    credentials: WhatsAppCredentials
    recipient_phone: str
    text_body: str
    preview_url: bool = False
    reply_to_message_id: Optional[str] = None

    def __post_init__(self) -> None:
        if not isinstance(self.credentials, WhatsAppCredentials):
            raise MessagingValidationError("credentials must be a WhatsAppCredentials instance.")
        normalized_recipient = normalize_whatsapp_recipient(self.recipient_phone)
        object.__setattr__(self, "recipient_phone", normalized_recipient)

        if not isinstance(self.text_body, str) or not self.text_body.strip():
            raise MessagingValidationError("text_body must be a non-empty string.")
        cleaned_body = self.text_body.strip()
        if len(cleaned_body) > MAX_WHATSAPP_TEXT_LENGTH:
            raise MessagingValidationError(
                f"text_body must not exceed {MAX_WHATSAPP_TEXT_LENGTH} characters."
            )
        object.__setattr__(self, "text_body", cleaned_body)

        if not isinstance(self.preview_url, bool):
            raise MessagingValidationError("preview_url must be a boolean.")

        if self.reply_to_message_id is not None:
            if not isinstance(self.reply_to_message_id, str) or not self.reply_to_message_id.strip():
                raise MessagingValidationError(
                    "reply_to_message_id must be a non-empty string when provided."
                )
            object.__setattr__(self, "reply_to_message_id", self.reply_to_message_id.strip())


@dataclass(frozen=True)
class WhatsAppCredentialValidationResult:
    """Verified non-secret account metadata returned by read-only credential validation."""

    provider: str
    phone_number_id: str
    display_phone_number: Optional[str] = None
    verified_name: Optional[str] = None


@dataclass(frozen=True)
class WhatsAppSendResult:
    """Typed response returned after an outbound WhatsApp message is accepted."""

    provider: str
    message_id: str
    recipient_phone: str
    phone_number_id: str
    sent_at: datetime


class MessagingProvider(ABC):
    """Abstract base class for AgentDesk WhatsApp/messaging adapters."""

    provider_name: str

    async def validate_credentials(
        self,
        credentials: WhatsAppCredentials,
        *,
        expected_display_phone_number: Optional[str] = None,
    ) -> WhatsAppCredentialValidationResult:
        """Validate tenant-scoped WhatsApp credentials via read-only provider check."""
        if not isinstance(credentials, WhatsAppCredentials):
            raise MessagingValidationError(
                "credentials must be a WhatsAppCredentials instance.",
                provider_name=self.provider_name,
            )
        return WhatsAppCredentialValidationResult(
            provider=self.provider_name,
            phone_number_id=credentials.phone_number_id.strip(),
            display_phone_number=expected_display_phone_number,
        )

    @abstractmethod
    async def send_text(self, request: WhatsAppSendTextRequest) -> WhatsAppSendResult:
        """Send a normalized text message to a WhatsApp recipient."""
        raise NotImplementedError


WhatsAppProvider = MessagingProvider
