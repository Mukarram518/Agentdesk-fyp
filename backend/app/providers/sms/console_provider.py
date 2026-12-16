"""ConsoleSMSProvider emitting sanitized SMS delivery metadata locally (Phase 17 Stage 2)."""

import uuid

from app.core.logging import logger
from app.core.validators import normalize_pakistani_phone
from app.providers.sms.base import (
    SMSMessage,
    SMSProvider,
    SMSSendResult,
    SMSValidationError,
)


def _mask_phone_for_logs(phone: str) -> str:
    """Masks digits of an SMS recipient number for privacy-preserving operational logging."""
    cleaned = (phone or "").strip()
    if len(cleaned) <= 4:
        return "***"
    return f"{cleaned[:3]}***{cleaned[-4:]}"


class ConsoleSMSProvider(SMSProvider):
    """Development SMS adapter emitting privacy-safe delivery metadata to logs."""

    provider_name = "console"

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

        masked = _mask_phone_for_logs(phone_check.normalized_phone)
        msg_id = f"console-sms-{uuid.uuid4().hex[:12]}"
        event_ref = (
            str(message.metadata.get("event_type"))
            if isinstance(message.metadata, dict) and message.metadata.get("event_type")
            else "notification"
        )
        logger.info(
            "[ConsoleSMSProvider] delivery_result=success id=%s provider=%s to=%s event=%s",
            msg_id,
            self.provider_name,
            masked,
            event_ref,
        )
        return SMSSendResult(
            success=True,
            provider=self.provider_name,
            message_id=msg_id,
            recipient=phone_check.normalized_phone,
        )
