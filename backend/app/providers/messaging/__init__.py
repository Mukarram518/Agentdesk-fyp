"""Messaging / WhatsApp provider abstraction package (Phase 11 Stage 2)."""

from app.providers.messaging.base import (
    MAX_WHATSAPP_TEXT_LENGTH,
    MessagingAuthenticationError,
    MessagingConfigurationError,
    MessagingPermissionError,
    MessagingProvider,
    MessagingProviderError,
    MessagingRateLimitError,
    MessagingResponseError,
    MessagingTimeoutError,
    MessagingUnavailableError,
    MessagingValidationError,
    WhatsAppCredentials,
    WhatsAppProvider,
    WhatsAppSendResult,
    WhatsAppSendTextRequest,
    normalize_whatsapp_recipient,
    sanitize_messaging_error_message,
)
from app.providers.messaging.factory import (
    SUPPORTED_WHATSAPP_PROVIDERS,
    clear_messaging_provider_cache,
    clear_whatsapp_provider_cache,
    get_messaging_provider,
    get_whatsapp_provider,
)
from app.providers.messaging.mock_provider import (
    MockSentWhatsAppMessage,
    MockWhatsAppProvider,
)
from app.providers.messaging.whatsapp_provider import (
    META_GRAPH_API_BASE_URL,
    MetaWhatsAppProvider,
)

__all__ = [
    "MAX_WHATSAPP_TEXT_LENGTH",
    "META_GRAPH_API_BASE_URL",
    "MetaWhatsAppProvider",
    "MockSentWhatsAppMessage",
    "MockWhatsAppProvider",
    "MessagingAuthenticationError",
    "MessagingConfigurationError",
    "MessagingPermissionError",
    "MessagingProvider",
    "MessagingProviderError",
    "MessagingRateLimitError",
    "MessagingResponseError",
    "MessagingTimeoutError",
    "MessagingUnavailableError",
    "MessagingValidationError",
    "SUPPORTED_WHATSAPP_PROVIDERS",
    "WhatsAppCredentials",
    "WhatsAppProvider",
    "WhatsAppSendResult",
    "WhatsAppSendTextRequest",
    "clear_messaging_provider_cache",
    "clear_whatsapp_provider_cache",
    "get_messaging_provider",
    "get_whatsapp_provider",
    "normalize_whatsapp_recipient",
    "sanitize_messaging_error_message",
]
