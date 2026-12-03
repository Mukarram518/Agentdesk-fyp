"""In-memory MockEmailProvider for development and automated testing (Phase 8.4)."""

from typing import List, Optional
import uuid

from app.providers.email.base import (
    EmailDeliveryError,
    EmailMessage,
    EmailProvider,
    EmailSendResult,
)


class MockEmailProvider(EmailProvider):
    """Test double capturing sent emails in memory with zero external network dependencies."""

    provider_name = "mock"

    def __init__(
        self,
        *,
        should_fail: bool = False,
        failure_message: str = "Simulated mock email delivery failure.",
    ) -> None:
        self.should_fail = should_fail
        self.failure_message = failure_message
        self.sent_messages: List[EmailMessage] = []

    async def send(self, message: EmailMessage) -> EmailSendResult:
        if self.should_fail:
            raise EmailDeliveryError(
                self.failure_message,
                provider_name=self.provider_name,
            )

        self.sent_messages.append(message)
        return EmailSendResult(
            success=True,
            provider=self.provider_name,
            message_id=f"mock-{uuid.uuid4().hex}",
            recipient=message.recipient,
        )

    def clear(self) -> None:
        self.sent_messages.clear()
