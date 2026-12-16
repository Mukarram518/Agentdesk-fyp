"""In-memory MockSMSProvider for development and automated testing (Phase 17 Stage 2)."""

from typing import List
import uuid

from app.core.validators import normalize_pakistani_phone
from app.providers.sms.base import (
    SMSDeliveryError,
    SMSMessage,
    SMSProvider,
    SMSSendResult,
    SMSValidationError,
)


class MockSMSProvider(SMSProvider):
    """Test double capturing sent SMS messages in memory with zero network calls."""

    provider_name = "mock"

    def __init__(
        self,
        *,
        should_fail: bool = False,
        is_retryable_failure: bool = True,
        failure_message: str = "Simulated mock SMS delivery failure.",
    ) -> None:
        self.should_fail = should_fail
        self.is_retryable_failure = is_retryable_failure
        self.failure_message = failure_message
        self.sent_messages: List[SMSMessage] = []

    async def send(self, message: SMSMessage) -> SMSSendResult:
        phone_check = normalize_pakistani_phone(message.recipient, field_name="SMS recipient")
        if not phone_check.is_valid or not phone_check.normalized_phone:
            raise SMSValidationError(
                phone_check.reason or "Invalid SMS recipient phone number.",
                provider_name=self.provider_name,
            )
        if not isinstance(message.body, str) or not message.body.strip():
            raise SMSValidationError(
                "SMS body cannot be empty.",
                provider_name=self.provider_name,
            )
        if self.should_fail:
            raise SMSDeliveryError(
                self.failure_message,
                provider_name=self.provider_name,
                is_retryable=self.is_retryable_failure,
            )

        clean_msg = SMSMessage(
            recipient=phone_check.normalized_phone,
            body=message.body.strip()[:320],
            from_number=message.from_number,
            metadata=dict(message.metadata),
        )
        self.sent_messages.append(clean_msg)
        return SMSSendResult(
            success=True,
            provider=self.provider_name,
            message_id=f"mock-sms-{uuid.uuid4().hex}",
            recipient=phone_check.normalized_phone,
        )

    def clear(self) -> None:
        self.sent_messages.clear()
