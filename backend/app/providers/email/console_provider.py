"""ConsoleEmailProvider logging sanitized delivery metadata locally (Phase 8.4 Hardening)."""

from typing import Optional
import uuid

from app.core.config import get_settings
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
    - Emits signup verification OTPs strictly in `ENVIRONMENT=development` logs so
      local developers can retrieve 6-digit codes without plaintext DB storage or
      production log exposure.
    """

    provider_name = "console"

    def __init__(self, *, environment: Optional[str] = None) -> None:
        cleaned_env = (environment or "").strip().lower()
        self._environment: Optional[str] = cleaned_env or None

    def _resolve_environment(self) -> str:
        if self._environment is not None:
            return self._environment
        return str(getattr(get_settings(), "ENVIRONMENT", "") or "").strip().lower()

    async def send(self, message: EmailMessage) -> EmailSendResult:
        masked_recipient = _mask_email_for_logs(message.recipient)
        msg_id = f"console-{uuid.uuid4().hex[:12]}"
        lead_ref = None
        purpose_ref = None
        if isinstance(message.metadata, dict):
            if message.metadata.get("lead_id"):
                lead_ref = str(message.metadata["lead_id"])
            if message.metadata.get("purpose"):
                purpose_ref = str(message.metadata["purpose"])

        lead_part = f" lead_id={lead_ref}" if lead_ref else ""
        purpose_part = f" purpose={purpose_ref}" if purpose_ref else ""
        logger.info(
            f"[ConsoleEmailProvider] delivery_result=success id={msg_id} "
            f"provider={self.provider_name} to={masked_recipient}{lead_part}{purpose_part}"
        )

        if (
            self._resolve_environment() == "development"
            and purpose_ref == "signup_verification"
            and isinstance(message.metadata, dict)
        ):
            dev_code = message.metadata.get("dev_verification_code")
            if isinstance(dev_code, str) and dev_code.isdigit() and len(dev_code) == 6:
                logger.info(
                    f"[ConsoleEmailProvider][DEV_ONLY] signup_verification "
                    f"to={masked_recipient} otp={dev_code}"
                )

        return EmailSendResult(
            success=True,
            provider=self.provider_name,
            message_id=msg_id,
            recipient=message.recipient,
        )
