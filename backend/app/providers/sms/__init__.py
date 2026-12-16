"""SMS provider abstraction, adapters, and factory (Phase 17 Stage 2)."""

from app.providers.sms.base import (
    SMSConfigurationError,
    SMSDeliveryError,
    SMSMessage,
    SMSProvider,
    SMSProviderError,
    SMSSendResult,
    SMSValidationError,
    sanitize_sms_error_message,
)
from app.providers.sms.console_provider import ConsoleSMSProvider
from app.providers.sms.factory import (
    PRODUCTION_ALLOWED_SMS_PROVIDERS,
    SUPPORTED_SMS_PROVIDERS,
    clear_sms_provider_cache,
    get_sms_provider,
)
from app.providers.sms.mock_provider import MockSMSProvider
from app.providers.sms.twilio_provider import TwilioSMSProvider

__all__ = [
    "ConsoleSMSProvider",
    "MockSMSProvider",
    "PRODUCTION_ALLOWED_SMS_PROVIDERS",
    "SMSConfigurationError",
    "SMSDeliveryError",
    "SMSMessage",
    "SMSProvider",
    "SMSProviderError",
    "SMSSendResult",
    "SMSValidationError",
    "SUPPORTED_SMS_PROVIDERS",
    "TwilioSMSProvider",
    "clear_sms_provider_cache",
    "get_sms_provider",
    "sanitize_sms_error_message",
]
