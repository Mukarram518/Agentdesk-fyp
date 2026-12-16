"""Email provider abstraction, adapters, templates, and factory (Phase 8.4)."""

from app.providers.email.base import (
    EmailConfigurationError,
    EmailDeliveryError,
    EmailMessage,
    EmailProvider,
    EmailProviderError,
    EmailSendResult,
    EmailValidationError,
)
from app.providers.email.console_provider import ConsoleEmailProvider
from app.providers.email.factory import (
    PRODUCTION_ALLOWED_EMAIL_PROVIDERS,
    SUPPORTED_EMAIL_PROVIDERS,
    clear_email_provider_cache,
    get_email_provider,
)
from app.providers.email.mock_provider import MockEmailProvider
from app.providers.email.smtp_provider import SMTPEmailProvider
from app.providers.email.templates import (
    render_event_notification_email,
    render_new_lead_notification_email,
    render_notification_email_verification_email,
    render_password_reset_email,
    render_signup_verification_email,
)

__all__ = [
    "ConsoleEmailProvider",
    "EmailConfigurationError",
    "EmailDeliveryError",
    "EmailMessage",
    "EmailProvider",
    "EmailProviderError",
    "EmailSendResult",
    "EmailValidationError",
    "MockEmailProvider",
    "PRODUCTION_ALLOWED_EMAIL_PROVIDERS",
    "SMTPEmailProvider",
    "SUPPORTED_EMAIL_PROVIDERS",
    "clear_email_provider_cache",
    "get_email_provider",
    "render_event_notification_email",
    "render_new_lead_notification_email",
    "render_notification_email_verification_email",
    "render_password_reset_email",
    "render_signup_verification_email",
]
