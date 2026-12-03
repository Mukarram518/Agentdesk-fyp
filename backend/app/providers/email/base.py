"""Abstract EmailProvider interface, schemas, and domain exceptions (Phase 8.4)."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from app.core.exceptions import AgentDeskException, ConfigurationError


class EmailProviderError(AgentDeskException):
    """Base exception for email provider failures."""

    def __init__(
        self,
        message: str,
        *,
        provider_name: Optional[str] = None,
        status_code: int = 400,
    ) -> None:
        super().__init__(message, status_code=status_code)
        self.message = message
        self.provider_name = provider_name


class EmailConfigurationError(ConfigurationError, EmailProviderError, ValueError):
    """Raised when email provider selection or credentials/settings are invalid."""

    def __init__(self, message: str, *, provider_name: Optional[str] = None) -> None:
        super().__init__(message)
        self.message = message
        self.provider_name = provider_name


class EmailDeliveryError(EmailProviderError):
    """Raised when an email provider fails during message transmission."""


class EmailValidationError(EmailProviderError, ValueError):
    """Raised when an email message payload or recipient fails validation."""


@dataclass(frozen=True)
class EmailMessage:
    """Provider-independent structured email message."""

    recipient: str
    subject: str
    html_body: str
    text_body: str
    from_email: Optional[str] = None
    reply_to: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class EmailSendResult:
    """Standardized response returned by EmailProvider implementations."""

    success: bool
    provider: str
    message_id: Optional[str] = None
    recipient: Optional[str] = None
    error: Optional[str] = None


class EmailProvider(ABC):
    """Abstract base class for AgentDesk email provider adapters."""

    provider_name: str

    @abstractmethod
    async def send(self, message: EmailMessage) -> EmailSendResult:
        """Delivers a structured email message asynchronously."""
        raise NotImplementedError
