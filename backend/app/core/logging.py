"""AgentDesk Structured Logging Configuration with Centralized Redaction."""

import logging
import re
import sys

# Order matters: more specific structured patterns run before generic key-value redaction.
_DB_URL_CREDS_RE = re.compile(
    r"(?P<scheme>(?:postgres(?:ql)?(?:\+\w+)?|redis(?:s)?|amqps?)://[^:/@\s]+:)([^@\s]+)(?=@)",
    re.IGNORECASE,
)
_AUTH_SCHEME_RE = re.compile(
    r"(?i)\b(Bearer|Token)\s+([A-Za-z0-9._~+/=-]{8,})"
)
_HEADER_OR_KV_SECRET_RE = re.compile(
    r"""(?ix)
    (
      ["']?
      (?:authorization|x-widget-token|x-agentdesk-internal-signature|x-hub-signature-256|
         xi-api-key|api[_-]?key|client[_-]?secret|app[_-]?secret|verify[_-]?token|
         access[_-]?token|refresh[_-]?token|id[_-]?token|encryption[_-]?key|
         widget[_-]?token|ws[_-]?token|agentdesk_session|oauth_state|
         password|passwd|pwd|set-cookie|cookie)
      ["']?
      \s*(?::|=)\s*
      ["']?
    )
    (?!\[REDACTED\])
    ([^\s"',;}\]]{3,})
    """
)
_QUERY_TOKEN_RE = re.compile(
    r"(?i)([?&](?:token|access_token|refresh_token|id_token|client_secret|code|sig|signature)=)(?!\[REDACTED\])([^&#\s]+)"
)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
_PROVIDER_TOKEN_RE = re.compile(r"\b(?:gsk|sk|dg)_[A-Za-z0-9_-]{8,}\b|\bEAA[A-Za-z0-9_-]{16,}\b")
_ENVELOPE_RE = re.compile(r"\bv1:[A-Za-z0-9_-]{16,}\b")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_INTL_PHONE_RE = re.compile(r"(?<!\w)\+[1-9]\d{7,14}(?!\w)")
_PK_LOCAL_PHONE_RE = re.compile(r"(?<!\d)03\d{9}(?!\d)")


def redact_sensitive_text(text: str) -> str:
    """Redacts credentials, tokens, authorization headers, DB passwords, and customer PII from log text."""
    if not text:
        return ""
    masked = str(text)
    masked = _DB_URL_CREDS_RE.sub(r"\g<scheme>[REDACTED]", masked)
    masked = _AUTH_SCHEME_RE.sub(r"\1 [REDACTED]", masked)
    masked = _QUERY_TOKEN_RE.sub(r"\1[REDACTED]", masked)
    masked = _HEADER_OR_KV_SECRET_RE.sub(r"\1[REDACTED]", masked)
    masked = _JWT_RE.sub("[REDACTED_JWT]", masked)
    masked = _PROVIDER_TOKEN_RE.sub("[REDACTED_TOKEN]", masked)
    masked = _ENVELOPE_RE.sub("[REDACTED_CIPHERTEXT]", masked)
    masked = _EMAIL_RE.sub("[REDACTED_EMAIL]", masked)
    masked = _INTL_PHONE_RE.sub("[REDACTED_PHONE]", masked)
    masked = _PK_LOCAL_PHONE_RE.sub("[REDACTED_PHONE]", masked)
    return masked


class SensitiveDataRedactionFilter(logging.Filter):
    """Logging filter sanitizing credentials, headers, and PII on every LogRecord."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except Exception:
            rendered = str(record.msg)
        record.msg = redact_sensitive_text(rendered)
        record.args = ()

        if record.exc_text:
            record.exc_text = redact_sensitive_text(record.exc_text)

        # Prevent raw tracebacks/values leaking via sys.exc_info if an exception string carried secrets
        if record.exc_info and record.exc_info[1] is not None:
            exc_type, exc_val, exc_tb = record.exc_info
            sanitized_msg = redact_sensitive_text(str(exc_val))
            if sanitized_msg != str(exc_val):
                try:
                    record.exc_info = (exc_type, exc_type(sanitized_msg), exc_tb)
                except Exception:
                    record.exc_info = None

        return True


def _attach_filter_once(target: object, log_filter: logging.Filter) -> None:
    existing = getattr(target, "filters", [])
    if not any(isinstance(f, SensitiveDataRedactionFilter) for f in existing):
        target.addFilter(log_filter)  # type: ignore[attr-defined]


def install_redaction_filter() -> SensitiveDataRedactionFilter:
    """Installs the centralized redaction filter on root and application loggers."""
    redaction_filter = SensitiveDataRedactionFilter()

    root_logger = logging.getLogger()
    _attach_filter_once(root_logger, redaction_filter)
    for handler in root_logger.handlers:
        _attach_filter_once(handler, redaction_filter)

    app_logger = logging.getLogger("agentdesk")
    _attach_filter_once(app_logger, redaction_filter)
    for handler in app_logger.handlers:
        _attach_filter_once(handler, redaction_filter)

    return redaction_filter


def setup_logging(log_level: str = "INFO") -> logging.Logger:
    """Configures application logging with centralized secret and PII redaction."""
    app_logger = logging.getLogger("agentdesk")
    numeric_level = getattr(logging, log_level.upper(), logging.INFO)
    app_logger.setLevel(numeric_level)

    if not app_logger.handlers:
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setLevel(numeric_level)
        formatter = logging.Formatter(
            fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        console_handler.setFormatter(formatter)
        app_logger.addHandler(console_handler)

    install_redaction_filter()
    return app_logger


logger = setup_logging()
