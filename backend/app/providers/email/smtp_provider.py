"""Production SMTP EmailProvider adapter executed cleanly in worker threads (Phase 8.4)."""

import asyncio
from email.message import EmailMessage as StdEmailMessage
from email.utils import make_msgid
import smtplib
import ssl
from typing import Optional

from app.core.validators import validate_and_normalize_email
from app.providers.email.base import (
    EmailConfigurationError,
    EmailDeliveryError,
    EmailMessage,
    EmailProvider,
    EmailProviderError,
    EmailSendResult,
)


class SMTPEmailProvider(EmailProvider):
    """SMTP email provider supporting STARTTLS and implicit TLS without blocking asyncio."""

    provider_name = "smtp"

    def __init__(
        self,
        *,
        host: Optional[str],
        port: int = 587,
        from_email: Optional[str],
        username: Optional[str] = None,
        password: Optional[str] = None,
        use_tls: bool = True,
        use_ssl: bool = False,
        timeout_seconds: float = 15.0,
    ) -> None:
        clean_host = host.strip() if isinstance(host, str) else ""
        from_check = validate_and_normalize_email(from_email, field_name="EMAIL_FROM")
        if not clean_host:
            raise EmailConfigurationError(
                "SMTP host (EMAIL_SMTP_HOST) is required when EMAIL_PROVIDER='smtp'.",
                provider_name=self.provider_name,
            )
        if not from_check.is_valid or not from_check.normalized_email:
            raise EmailConfigurationError(
                "A valid sender address (EMAIL_FROM) is required when EMAIL_PROVIDER='smtp'.",
                provider_name=self.provider_name,
            )
        clean_from = from_check.normalized_email
        if use_tls and use_ssl:
            raise EmailConfigurationError(
                "EMAIL_SMTP_USE_TLS and EMAIL_SMTP_USE_SSL cannot both be True.",
                provider_name=self.provider_name,
            )
        if not isinstance(port, int) or port <= 0 or port > 65535:
            raise EmailConfigurationError(
                f"Invalid SMTP port '{port}'.",
                provider_name=self.provider_name,
            )

        self.host = clean_host
        self.port = port
        self.from_email = clean_from
        self.username = username.strip() if isinstance(username, str) and username.strip() else None
        self.password = password if isinstance(password, str) and password else None
        self.use_tls = use_tls
        self.use_ssl = use_ssl
        self.timeout_seconds = timeout_seconds

    def _build_mime_message(self, message: EmailMessage) -> tuple[StdEmailMessage, str]:
        sender = (message.from_email or self.from_email).strip()
        msg_id = make_msgid(domain=sender.split("@", 1)[-1])

        mime_msg = StdEmailMessage()
        mime_msg["Message-ID"] = msg_id
        mime_msg["Subject"] = message.subject.replace("\r", " ").replace("\n", " ").strip()
        mime_msg["From"] = sender
        mime_msg["To"] = message.recipient.replace("\r", "").replace("\n", "").strip()
        if message.reply_to:
            mime_msg["Reply-To"] = message.reply_to.replace("\r", "").replace("\n", "").strip()

        mime_msg.set_content(message.text_body, subtype="plain", charset="utf-8")
        mime_msg.add_alternative(message.html_body, subtype="html", charset="utf-8")
        return mime_msg, msg_id

    def _send_sync(self, mime_msg: StdEmailMessage) -> None:
        tls_context = ssl.create_default_context()
        if self.use_ssl:
            with smtplib.SMTP_SSL(
                self.host,
                self.port,
                timeout=self.timeout_seconds,
                context=tls_context,
            ) as server:
                if self.username and self.password:
                    server.login(self.username, self.password)
                server.send_message(mime_msg)
            return

        with smtplib.SMTP(
            self.host,
            self.port,
            timeout=self.timeout_seconds,
        ) as server:
            server.ehlo()
            if self.use_tls:
                server.starttls(context=tls_context)
                server.ehlo()
            if self.username and self.password:
                server.login(self.username, self.password)
            server.send_message(mime_msg)

    async def send(self, message: EmailMessage) -> EmailSendResult:
        recipient_check = validate_and_normalize_email(message.recipient, field_name="Recipient email")
        if not recipient_check.is_valid or not recipient_check.normalized_email:
            raise EmailDeliveryError(
                "Invalid email recipient address.",
                provider_name=self.provider_name,
            )
        normalized_reply_to: Optional[str] = None
        if message.reply_to is not None and str(message.reply_to).strip():
            reply_check = validate_and_normalize_email(message.reply_to, field_name="Reply-To email")
            if not reply_check.is_valid or not reply_check.normalized_email:
                raise EmailDeliveryError(
                    "Invalid Reply-To email address.",
                    provider_name=self.provider_name,
                )
            normalized_reply_to = reply_check.normalized_email

        normalized_msg = EmailMessage(
            recipient=recipient_check.normalized_email,
            subject=message.subject,
            html_body=message.html_body,
            text_body=message.text_body,
            from_email=message.from_email,
            reply_to=normalized_reply_to,
            metadata=message.metadata,
        )
        mime_msg, msg_id = self._build_mime_message(normalized_msg)
        try:
            await asyncio.to_thread(self._send_sync, mime_msg)
        except EmailProviderError:
            raise
        except (smtplib.SMTPException, OSError, TimeoutError) as exc:
            raise EmailDeliveryError(
                f"SMTP email delivery failed: {type(exc).__name__}",
                provider_name=self.provider_name,
            ) from exc

        return EmailSendResult(
            success=True,
            provider=self.provider_name,
            message_id=msg_id,
            recipient=message.recipient,
        )
