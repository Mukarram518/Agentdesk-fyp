"""FastAPI perimeter ASGI middlewares: security headers, body size bounds, and CSRF defense."""

from __future__ import annotations

from http.cookies import CookieError, SimpleCookie
from typing import Iterable, Optional, Set
from urllib.parse import urlsplit

from fastapi import HTTPException
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import Settings, get_settings
from app.core.widget_auth import normalize_origin

_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_ALLOWED_FETCH_SITES = frozenset({"same-origin", "same-site", "none"})
_DOCS_PATHS = frozenset({"/docs", "/docs/", "/redoc", "/redoc/"})


class _RequestBodyTooLargeError(HTTPException):
    """HTTPException(413) raised when streamed request body exceeds allowed bytes."""

    def __init__(self) -> None:
        super().__init__(status_code=413, detail="Request payload is too large.")


def _normalize_path(path: str) -> str:
    cleaned = (path or "/").rstrip("/")
    return cleaned if cleaned else "/"


def _has_non_empty_cookie(headers: Headers, cookie_name: str) -> bool:
    """Safely detects whether `cookie_name` is present and non-empty in Cookie headers."""
    if not cookie_name:
        return False
    raw_cookies = headers.getlist("cookie")
    for raw_header in raw_cookies:
        if not raw_header:
            continue
        parsed_found = False
        try:
            jar: SimpleCookie = SimpleCookie()
            jar.load(raw_header)
            if cookie_name in jar:
                parsed_found = True
                if (jar[cookie_name].value or "").strip():
                    return True
        except CookieError:
            parsed_found = False

        # Fallback scan if an unrelated malformed cookie fragment caused SimpleCookie to bail
        if not parsed_found:
            for part in raw_header.split(";"):
                if "=" not in part:
                    continue
                k, v = part.split("=", 1)
                if k.strip() == cookie_name and v.strip():
                    return True
    return False


def _allowed_csrf_origins(
    *,
    raw_cors_origins: Iterable[str],
    frontend_url: str,
    scheme: str,
    host_header: Optional[str],
) -> Set[str]:
    allowed: Set[str] = set()
    for entry in raw_cors_origins or ():
        if not isinstance(entry, str) or entry.strip() == "*":
            continue
        norm = normalize_origin(entry)
        if norm:
            allowed.add(norm)

    if frontend_url:
        norm_fe = normalize_origin(frontend_url)
        if norm_fe:
            allowed.add(norm_fe)

    if host_header:
        clean_scheme = (scheme or "http").strip().lower()
        clean_host = host_header.strip()
        if clean_scheme in ("http", "https") and clean_host:
            norm_self = normalize_origin(f"{clean_scheme}://{clean_host}")
            if norm_self:
                allowed.add(norm_self)

    return allowed


def apply_security_headers(
    headers: MutableHeaders,
    *,
    path: str,
    current_settings: Settings,
) -> None:
    """Applies baseline HTTP security headers to a response MutableHeaders mapping."""
    is_docs = bool(current_settings.DEBUG) and path in _DOCS_PATHS
    api_prefix = (current_settings.API_V1_PREFIX or "/api/v1").rstrip("/")
    is_api_route = path == api_prefix or path.startswith(f"{api_prefix}/")
    is_production = (current_settings.ENVIRONMENT or "").strip().lower() == "production"

    if "x-content-type-options" not in headers:
        headers["X-Content-Type-Options"] = "nosniff"
    if "referrer-policy" not in headers:
        headers["Referrer-Policy"] = "no-referrer"
    if "permissions-policy" not in headers:
        headers["Permissions-Policy"] = (
            "camera=(), geolocation=(), microphone=(), payment=(), usb=()"
        )
    if "x-frame-options" not in headers:
        headers["X-Frame-Options"] = "DENY"
    if not is_docs and "content-security-policy" not in headers:
        headers["Content-Security-Policy"] = (
            "default-src 'none'; frame-ancestors 'none'"
        )
    if is_production and "strict-transport-security" not in headers:
        headers["Strict-Transport-Security"] = (
            "max-age=31536000; includeSubDomains"
        )
    if is_api_route and "cache-control" not in headers:
        headers["Cache-Control"] = "no-store"


class SecurityHeadersMiddleware:
    """Injects baseline HTTP security headers onto all HTTP responses."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        current_settings = get_settings()
        raw_path = scope.get("path", "") or "/"

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                message.setdefault("headers", [])
                apply_security_headers(
                    MutableHeaders(scope=message),
                    path=raw_path,
                    current_settings=current_settings,
                )

            await send(message)

        await self.app(scope, receive, send_with_headers)


class RequestBodyLimitMiddleware:
    """Enforces bounded global request payload limits while preserving route-specific upload/webhook rules."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = (scope.get("method") or "").upper()
        if method not in _MUTATING_METHODS:
            await self.app(scope, receive, send)
            return

        current_settings = get_settings()
        prefix = _normalize_path(current_settings.API_V1_PREFIX or "/api/v1")
        norm_path = _normalize_path(scope.get("path", "/"))

        # Preserve route-specific 256 KB streaming validation on WhatsApp webhooks
        if norm_path == f"{prefix}/webhooks/whatsapp":
            await self.app(scope, receive, send)
            return

        if norm_path == f"{prefix}/knowledge/files":
            limit_bytes = current_settings.MAX_UPLOAD_MULTIPART_BODY_BYTES
        elif norm_path in (
            f"{prefix}/chat/messages",
            f"{prefix}/chat/widget/session",
        ):
            limit_bytes = current_settings.MAX_CHAT_REQUEST_BODY_BYTES
        else:
            limit_bytes = current_settings.MAX_JSON_REQUEST_BODY_BYTES

        headers = Headers(scope=scope)
        raw_content_length = headers.get("content-length")
        if raw_content_length is not None:
            try:
                content_length = int(raw_content_length.strip())
                if content_length < 0:
                    raise ValueError("negative")
            except ValueError:
                response = JSONResponse(
                    status_code=400,
                    content={"detail": "Invalid Content-Length header."},
                )
                await response(scope, receive, send)
                return

            if content_length > limit_bytes:
                response = JSONResponse(
                    status_code=413,
                    content={"detail": "Request payload is too large."},
                )
                await response(scope, receive, send)
                return

        received_bytes = 0
        response_started = False

        async def tracking_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        async def bounded_receive() -> Message:
            nonlocal received_bytes
            message = await receive()
            if message.get("type") == "http.request":
                chunk = message.get("body", b"")
                if chunk:
                    received_bytes += len(chunk)
                    if received_bytes > limit_bytes:
                        raise _RequestBodyTooLargeError()
            return message

        try:
            await self.app(scope, bounded_receive, tracking_send)
        except _RequestBodyTooLargeError:
            if not response_started:
                response = JSONResponse(
                    status_code=413,
                    content={"detail": "Request payload is too large."},
                )
                await response(scope, receive, send)


class CSRFProtectionMiddleware:
    """Enforces Origin/Sec-Fetch-Site and custom-header CSRF validation for cookie-authenticated mutations."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = (scope.get("method") or "").upper()
        if method not in _MUTATING_METHODS:
            await self.app(scope, receive, send)
            return

        current_settings = get_settings()
        prefix = _normalize_path(current_settings.API_V1_PREFIX or "/api/v1")
        norm_path = _normalize_path(scope.get("path", "/"))

        # Exempt non-cookie, login/register entry, public widget, webhook, and internal HMAC routes
        if (
            norm_path in (
                f"{prefix}/auth/login",
                f"{prefix}/auth/register",
                f"{prefix}/chat/widget/session",
                f"{prefix}/chat/messages",
            )
            or norm_path == f"{prefix}/webhooks"
            or norm_path.startswith(f"{prefix}/webhooks/")
            or norm_path == f"{prefix}/internal"
            or norm_path.startswith(f"{prefix}/internal/")
        ):
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        if not _has_non_empty_cookie(headers, current_settings.SESSION_COOKIE_NAME):
            await self.app(scope, receive, send)
            return

        # Cookie-authenticated state change: validate Fetch Metadata, Origin/Referer, and custom header
        fetch_site = (headers.get("sec-fetch-site") or "").strip().lower()
        if fetch_site and fetch_site not in _ALLOWED_FETCH_SITES:
            response = JSONResponse(
                status_code=403,
                content={"detail": "CSRF validation failed."},
            )
            await response(scope, receive, send)
            return

        allowed_origins = _allowed_csrf_origins(
            raw_cors_origins=current_settings.CORS_ORIGINS,
            frontend_url=current_settings.FRONTEND_URL,
            scheme=str(scope.get("scheme") or "http"),
            host_header=headers.get("host"),
        )

        raw_origin = headers.get("origin")
        raw_referer = headers.get("referer")
        x_requested_with = (headers.get("x-requested-with") or "").strip()

        if raw_origin is not None:
            norm_origin = normalize_origin(raw_origin)
            if not norm_origin or norm_origin not in allowed_origins:
                response = JSONResponse(
                    status_code=403,
                    content={"detail": "CSRF validation failed."},
                )
                await response(scope, receive, send)
                return
        elif raw_referer is not None:
            parsed_ref = urlsplit(raw_referer.strip())
            ref_origin = (
                normalize_origin(f"{parsed_ref.scheme}://{parsed_ref.netloc}")
                if parsed_ref.scheme and parsed_ref.netloc
                else None
            )
            if not ref_origin or ref_origin not in allowed_origins:
                response = JSONResponse(
                    status_code=403,
                    content={"detail": "CSRF validation failed."},
                )
                await response(scope, receive, send)
                return
        elif not x_requested_with:
            response = JSONResponse(
                status_code=403,
                content={"detail": "CSRF validation failed."},
            )
            await response(scope, receive, send)
            return

        # Blocks HTML <form> / multipart POSTs from browsers or same-site sibling subdomains
        if not x_requested_with:
            response = JSONResponse(
                status_code=403,
                content={"detail": "CSRF validation failed."},
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)
