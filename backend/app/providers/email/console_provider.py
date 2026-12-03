"""ConsoleEmailProvider logging sanitized delivery metadata locally (Phase 8.4 Hardening)."""

import uuid

from app.core.logging import logger
from app.providers.email.base import EmailMessage, EmailProvider, EmailSendResult


def _mask_email_for_logs(email: str) -> str:
    """Masks the local-part of an email address for privacy-preserving operational logging."""
    cleaned = email.strip()
    if "@" not in cleaned:
        return "***"
    local, domain = cleaned.split("@", 1)
    prefix = local[0] if local else "*"
    return f"{prefix}***@{domain}"


class ConsoleEmailProvider(EmailProvider):
    """Development email adapter emitting only privacy-safe delivery metadata to logs.

    Privacy Guarantee:
    - Never logs customer names, emails, phone numbers, needs, full email bodies,
      or notification payloads.
    """

    provider_name = "console"

    def __init__(self) -> None:
        pass

    async def send(self, message: EmailMessage) -> EmailSendResult:
        masked_recipient = _mask_email_for_logs(message.recipient)
        msg_id = f"console-{uuid.uuid4().hex[:12]}"
        lead_ref = None
        if isinstance(message.metadata, dict) and message.metadata.get("lead_id"):
            lead_ref = str(message.metadata["lead_id"])

        lead_part = f" lead_id={lead_ref}" if lead_ref else ""
        logger.info(
            f"[ConsoleEmailProvider] delivery_result=success id={msg_id} "
            f"provider={self.provider_name} to={masked_recipient}{lead_part}"
        )
        return EmailSendResult(
            success=True,
            provider=self.provider_name,
            message_id=msg_id,
            recipient=message.recipient,
        )
