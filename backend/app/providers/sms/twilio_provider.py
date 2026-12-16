"""Optional Twilio SMSProvider adapter using async HTTP without extra SDK coupling (Phase 17 Stage 2)."""

from typing import Optional
import httpx

from app.core.validators import normalize_pakistani_phone
from app.providers.sms.base import (
    SMSConfigurationError,
    SMSDeliveryError,
    SMSMessage,
    SMSProvider,
    SMSSendResult,
    SMSValidationError,
)


class TwilioSMSProvider(SMSProvider):
    """Twilio REST API SMS adapter for optional production SMS alerts."""

    provider_name = "twilio"

    def __init__(
        self,
        *,
        account_sid: Optional[str],
        auth_token: Optional[str],
        from_number: Optional[str],
        timeout_seconds: float = 10.0,
        base_url: str = "https://api.twilio.com",
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        clean_sid = account_sid.strip() if isinstance(account_sid, str) else ""
        clean_token = auth_token.strip() if isinstance(auth_token, str) else ""
        clean_from = from_number.strip() if isinstance(from_number, str) else ""
        if not clean_sid or not clean_token or not clean_from:
            raise SMSConfigurationError(
                "TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, and TWILIO_FROM_NUMBER are required when SMS_PROVIDER='twilio'.",
                provider_name=self.provider_name,
            )

        self.account_sid = clean_sid
        self.auth_token = clean_token
        self.from_number = clean_from
        self.timeout_seconds = float(timeout_seconds)
        self.base_url = base_url.rstrip("/")
        self.transport = transport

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

        url = f"{self.base_url}/2010-04-01/Accounts/{self.account_sid}/Messages.json"
        form_data = {
            "To": phone_check.normalized_phone,
            "From": (message.from_number or self.from_number).strip(),
            "Body": message.body.strip()[:320],
        }

        try:
            async with httpx.AsyncClient(
                timeout=self.timeout_seconds,
                transport=self.transport,
            ) as client:
                response = await client.post(
                    url,
                    data=form_data,
                    auth=(self.account_sid, self.auth_token),
                )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise SMSDeliveryError(
                f"Twilio SMS request failed due to {type(exc).__name__}.",
                provider_name=self.provider_name,
                status_code=503,
                is_retryable=True,
            ) from exc

        if 200 <= response.status_code < 300:
            try:
                payload = response.json()
            except ValueError:
                payload = {}
            sid = payload.get("sid") if isinstance(payload, dict) else None
            return SMSSendResult(
                success=True,
                provider=self.provider_name,
                message_id=str(sid) if sid else None,
                recipient=phone_check.normalized_phone,
            )

        is_retryable = response.status_code == 429 or response.status_code >= 500
        if response.status_code in (401, 403):
            raise SMSDeliveryError(
                "SMS provider authentication failed.",
                provider_name=self.provider_name,
                status_code=503,
                is_retryable=False,
            )
        if response.status_code == 400:
            raise SMSDeliveryError(
                "SMS provider rejected the message parameters.",
                provider_name=self.provider_name,
                status_code=400,
                is_retryable=False,
            )
        raise SMSDeliveryError(
            f"SMS provider returned HTTP {response.status_code}.",
            provider_name=self.provider_name,
            status_code=502 if is_retryable else 400,
            is_retryable=is_retryable,
        )
