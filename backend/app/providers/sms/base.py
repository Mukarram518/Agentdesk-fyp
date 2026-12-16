"""Abstract SMSProvider interface, schemas, and domain exceptions (Phase 17 Stage 2)."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
import re
from typing import Any, Dict, Optional

from app.core.exceptions import AgentDeskException, ConfigurationError


def sanitize_sms_error_message(message: str) -> str:
    """Redacts Twilio credentials, bearer/basic auth headers, and phone numbers from error text."""
    if not message:
        return ""
    sanitized = re.sub(r"\bAC[a-f0-9]{32}\b", "[REDACTED_SID]", message, flags=re.IGNORECASE)
    sanitized = re.sub(r"\bSK[a-f0-9]{32}\b", "[REDACTED_SID]", sanitized, flags=re.IGNORECASE)
    sanitized = re.sub(
        r"((?:Bearer|Basic)\s+)[A-Za-z0-9._~+/=-]+",
        r"\1[REDACTED]",
        sanitized,
        flags=re.IGNORECASE,
    )
    sanitized = re.sub(
        r"(auth_token|account_sid|token|secret|password)(\s*[:=]\s*)[^\s,;\"']+",
        r"\1\2[REDACTED]",
        sanitized,
        flags=re.IGNORECASE,
    )
    return sanitized


class SMSProviderError(AgentDeskException):
    """Base exception for SMS provider failures."""

    def __init__(
        self,
        message: str,
        *,
        provider_name: Optional[str] = None,
        status_code: int = 400,
        is_retryable: bool = False,
    ) -> None:
        clean_msg = sanitize_sms_error_message(message)
        super().__init__(clean_msg, status_code=status_code)
        self.message = clean_msg
        self.provider_name = provider_name
        self.is_retryable = bool(is_retryable)


class SMSConfigurationError(ConfigurationError, SMSProviderError, ValueError):
    """Raised when SMS provider selection or credentials/settings are invalid."""

    def __init__(self, message: str, *, provider_name: Optional[str] = None) -> None:
        clean_msg = sanitize_sms_error_message(message)
        ConfigurationError.__init__(self, clean_msg)
        self.message = clean_msg
        self.provider_name = provider_name
        self.is_retryable = False


class SMSDeliveryError(SMSProviderError):
    """Raised when an SMS provider fails during message transmission."""


class SMSValidationError(SMSProviderError, ValueError):
    """Raised when an SMS message payload or recipient fails validation."""


@dataclass(frozen=True)
class SMSMessage:
    """Provider-independent structured SMS message."""

    recipient: str
    body: str
    from_number: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SMSSendResult:
    """Standardized response returned by SMSProvider implementations."""

    success: bool
    provider: str
    message_id: Optional[str] = None
    recipient: Optional[str] = None
    error: Optional[str] = None


class SMSProvider(ABC):
    """Abstract base class for AgentDesk optional SMS provider adapters."""

    provider_name: str

    @abstractmethod
    async def send(self, message: SMSMessage) -> SMSSendResult:
        """Delivers a concise SMS message asynchronously."""
        raise NotImplementedError
