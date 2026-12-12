"""Deterministic mock WhatsApp provider for local development and tests (Phase 11 Stage 2)."""

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import List, Optional
import uuid

from app.providers.messaging.base import (
    MessagingAuthenticationError,
    MessagingPermissionError,
    MessagingProvider,
    MessagingRateLimitError,
    MessagingResponseError,
    MessagingTimeoutError,
    MessagingUnavailableError,
    MessagingValidationError,
    WhatsAppCredentialValidationResult,
    WhatsAppCredentials,
    WhatsAppSendResult,
    WhatsAppSendTextRequest,
)


@dataclass(frozen=True)
class MockSentWhatsAppMessage:
    """Sanitized record of an outbound mock WhatsApp message (never stores tokens)."""

    business_id: uuid.UUID
    phone_number_id: str
    recipient_phone: str
    text_body: str
    message_id: str
    reply_to_message_id: Optional[str]
    sent_at: datetime


class MockWhatsAppProvider(MessagingProvider):
    """In-memory deterministic WhatsApp provider matching the Meta Cloud API contract."""

    provider_name = "mock"

    def __init__(
        self,
        *,
        failure_mode: Optional[str] = None,
        failure_message: Optional[str] = None,
        retry_after: Optional[float] = None,
    ) -> None:
        self.failure_mode = failure_mode
        self.failure_message = failure_message
        self.retry_after = retry_after
        self.sent_messages: List[MockSentWhatsAppMessage] = []

    def reset(self) -> None:
        """Clear recorded mock deliveries and failure settings."""
        self.sent_messages.clear()
        self.failure_mode = None
        self.failure_message = None
        self.retry_after = None

    def _maybe_raise_failure(self) -> None:
        if not self.failure_mode:
            return
        mode = self.failure_mode.strip().lower()
        msg = self.failure_message
        if mode == "auth":
            raise MessagingAuthenticationError(
                msg or "Mock WhatsApp authentication error.",
                provider_name=self.provider_name,
            )
        if mode == "permission":
            raise MessagingPermissionError(
                msg or "Mock WhatsApp permission error.",
                provider_name=self.provider_name,
            )
        if mode == "rate_limit":
            raise MessagingRateLimitError(
                msg or "Mock WhatsApp rate limit exceeded.",
                provider_name=self.provider_name,
                retry_after=self.retry_after,
            )
        if mode == "timeout":
            raise MessagingTimeoutError(
                msg or "Mock WhatsApp request timed out.",
                provider_name=self.provider_name,
                timeout_seconds=10.0,
                is_retryable=False,
                is_ambiguous=True,
            )
        if mode == "connect_timeout":
            raise MessagingTimeoutError(
                msg or "Mock WhatsApp pre-submission connect timed out.",
                provider_name=self.provider_name,
                timeout_seconds=10.0,
                error_code="connecttimeout",
                is_retryable=True,
                is_ambiguous=False,
            )
        if mode == "connect_error":
            raise MessagingUnavailableError(
                msg or "Mock WhatsApp pre-submission connection failed.",
                provider_name=self.provider_name,
                error_code="connect_error",
                is_retryable=True,
                is_ambiguous=False,
            )
        if mode == "unavailable":
            raise MessagingUnavailableError(
                msg or "Mock WhatsApp service unavailable.",
                provider_name=self.provider_name,
                is_retryable=False,
                is_ambiguous=True,
            )
        if mode == "validation":
            raise MessagingValidationError(
                msg or "Mock WhatsApp validation error.",
                provider_name=self.provider_name,
            )
        raise MessagingResponseError(
            msg or "Mock WhatsApp invalid response error.",
            provider_name=self.provider_name,
        )

    async def validate_credentials(
        self,
        credentials: WhatsAppCredentials,
        *,
        expected_display_phone_number: Optional[str] = None,
    ) -> WhatsAppCredentialValidationResult:
        if not isinstance(credentials, WhatsAppCredentials):
            raise MessagingValidationError(
                "credentials must be a WhatsAppCredentials instance.",
                provider_name=self.provider_name,
            )
        self._maybe_raise_failure()
        return WhatsAppCredentialValidationResult(
            provider=self.provider_name,
            phone_number_id=credentials.phone_number_id.strip(),
            display_phone_number=expected_display_phone_number,
            verified_name="Mock Business",
        )

    async def send_text(self, request: WhatsAppSendTextRequest) -> WhatsAppSendResult:
        if not isinstance(request, WhatsAppSendTextRequest):
            raise MessagingValidationError(
                "request must be a WhatsAppSendTextRequest instance.",
                provider_name=self.provider_name,
            )

        self._maybe_raise_failure()

        now = datetime.now(timezone.utc)
        message_id = f"wamid.mock.{uuid.uuid4().hex}"
        self.sent_messages.append(
            MockSentWhatsAppMessage(
                business_id=request.credentials.business_id,
                phone_number_id=request.credentials.phone_number_id.strip(),
                recipient_phone=request.recipient_phone,
                text_body=request.text_body,
                message_id=message_id,
                reply_to_message_id=request.reply_to_message_id,
                sent_at=now,
            )
        )
        return WhatsAppSendResult(
            provider=self.provider_name,
            message_id=message_id,
            recipient_phone=request.recipient_phone,
            phone_number_id=request.credentials.phone_number_id.strip(),
            sent_at=now,
        )
