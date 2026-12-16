"""Route-scoped ASGI CORS middleware separating dashboard and public widget policies.

Security design:
1. Dashboard and management routes (/api/v1/auth/*, /api/v1/businesses/*,
   /api/v1/knowledge/*, /api/v1/agents/*, /api/v1/chat/preview-token, etc.):
   - Allow ONLY explicitly configured settings.CORS_ORIGINS.
   - Preserve Access-Control-Allow-Credentials: true for approved dashboard origins.
   - Reject all unconfigured or third-party customer origins (never emit ACAO or ACAC).
2. Public widget transport routes ONLY (/api/v1/chat/widget/session and
   /api/v1/chat/messages):
   - Configured settings.CORS_ORIGINS retain credentialed access so authenticated
     dashboard chat preview (credentials: "include") continues working seamlessly.
   - Valid normalized customer origins (HTTPS in production; HTTPS or localhost HTTP
     in non-production) receive Access-Control-Allow-Origin reflecting the specific
     normalized origin + Vary: Origin, with NO Access-Control-Allow-Credentials header.
   - Restrict methods to POST, OPTIONS and headers to Content-Type, X-Widget-Token,
     Authorization.
   - Never treat CORS preflight allowance as business authorization; POST handlers
     still enforce allowed_origins, signed JWT origin, widget_token_version, active
     business, chat_enabled, and rate limits.
"""

from __future__ import annotations

import functools
from typing import FrozenSet, Iterable, List, Optional, Tuple

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import PlainTextResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import get_settings
from app.core.widget_auth import normalize_origin, validate_public_origin_policy

DASHBOARD_ALLOW_METHODS: Tuple[str, ...] = (
    "DELETE",
    "GET",
    "HEAD",
    "OPTIONS",
    "PATCH",
    "POST",
    "PUT",
)

PUBLIC_WIDGET_ALLOW_METHODS: Tuple[str, ...] = ("POST", "OPTIONS")
PUBLIC_WIDGET_ALLOW_HEADERS: Tuple[str, ...] = (
    "Authorization",
    "Content-Type",
    "X-Widget-Token",
)
PUBLIC_WIDGET_ALLOWED_HEADERS_LOWER: FrozenSet[str] = frozenset(
    h.lower() for h in PUBLIC_WIDGET_ALLOW_HEADERS
)
DASHBOARD_WIDGET_ALLOW_HEADERS: Tuple[str, ...] = (
    "Authorization",
    "Content-Type",
    "X-Requested-With",
    "X-Widget-Token",
)
DASHBOARD_WIDGET_ALLOWED_HEADERS_LOWER: FrozenSet[str] = frozenset(
    h.lower() for h in DASHBOARD_WIDGET_ALLOW_HEADERS
)
DASHBOARD_SAFELISTED_HEADERS: FrozenSet[str] = frozenset(
    {"accept", "accept-language", "content-language", "content-type"}
)


def _merge_vary_header(headers: MutableHeaders, required_tokens: Iterable[str]) -> None:
    """Appends missing Vary tokens without duplicating existing values."""
    existing_raw = headers.getlist("Vary")
    tokens: List[str] = []
    seen_lower = set()
    for raw_val in existing_raw:
        for part in raw_val.split(","):
            cleaned = part.strip()
            if cleaned and cleaned.lower() not in seen_lower:
                seen_lower.add(cleaned.lower())
                tokens.append(cleaned)
    for token in required_tokens:
        if token.lower() not in seen_lower:
            seen_lower.add(token.lower())
            tokens.append(token)
    if tokens:
        headers["Vary"] = ", ".join(tokens)


def _get_public_widget_paths(api_v1_prefix: str) -> FrozenSet[str]:
    """Builds exact public widget route paths from the configured API prefix."""
    prefix = (api_v1_prefix or "/api/v1").rstrip("/")
    return frozenset(
        {
            f"{prefix}/chat/widget/session",
            f"{prefix}/chat/messages",
        }
    )


def _get_normalized_dashboard_origins(raw_origins: Iterable[str]) -> List[str]:
    """Returns deduplicated normalized origins from settings.CORS_ORIGINS."""
    normalized: List[str] = []
    for entry in raw_origins or ():
        if not isinstance(entry, str) or entry.strip() == "*":
            continue
        norm = normalize_origin(entry)
        if norm and norm not in normalized:
            normalized.append(norm)
    return normalized


class RouteScopedCORSMiddleware:
    """Single ASGI CORS middleware enforcing separate dashboard and public widget policies."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        current_settings = get_settings()
        path = scope.get("path", "")
        method = scope.get("method", "")
        headers = Headers(scope=scope)
        raw_origin = headers.get("origin")

        is_public_widget_route = path in _get_public_widget_paths(
            current_settings.API_V1_PREFIX
        )

        # Preflight requests require both Origin and Access-Control-Request-Method headers.
        if (
            raw_origin is not None
            and method == "OPTIONS"
            and "access-control-request-method" in headers
        ):
            response = self._handle_preflight(
                request_headers=headers,
                raw_origin=raw_origin,
                is_public_widget_route=is_public_widget_route,
                max_age=current_settings.WIDGET_CORS_MAX_AGE_SECONDS,
                environment=current_settings.ENVIRONMENT,
                raw_dashboard_origins=current_settings.CORS_ORIGINS,
            )
            await response(scope, receive, send)
            return

        send_wrapper = functools.partial(
            self._send_with_cors,
            send=send,
            raw_origin=raw_origin,
            is_public_widget_route=is_public_widget_route,
            environment=current_settings.ENVIRONMENT,
            raw_dashboard_origins=current_settings.CORS_ORIGINS,
        )
        await self.app(scope, receive, send_wrapper)

    def _resolve_origin_policy(
        self,
        raw_origin: Optional[str],
        is_public_widget_route: bool,
        environment: str,
        raw_dashboard_origins: Iterable[str],
    ) -> Tuple[Optional[str], bool]:
        """Determines (allowed_origin_to_reflect, allow_credentials) for this request.

        Returns:
            (None, False) when the origin is missing or disallowed for the target route.
            (origin, True) when the origin matches configured dashboard CORS_ORIGINS.
            (origin, False) when on a public widget route with a valid public origin.
        """
        if raw_origin is None:
            return None, False

        normalized_origin = normalize_origin(raw_origin)
        if not normalized_origin:
            return None, False

        dashboard_origins = _get_normalized_dashboard_origins(raw_dashboard_origins)
        if normalized_origin in dashboard_origins:
            return normalized_origin, True

        if is_public_widget_route:
            public_origin = validate_public_origin_policy(
                raw_origin, environment=environment
            )
            if public_origin:
                return public_origin, False

        return None, False

    def _handle_preflight(
        self,
        request_headers: Headers,
        raw_origin: str,
        is_public_widget_route: bool,
        max_age: int,
        environment: str,
        raw_dashboard_origins: Iterable[str],
    ) -> Response:
        """Builds an explicit CORS preflight response scoped by route policy."""
        requested_method = request_headers.get("access-control-request-method", "").strip()
        requested_headers_raw = request_headers.get("access-control-request-headers")

        allowed_origin, allow_credentials = self._resolve_origin_policy(
            raw_origin=raw_origin,
            is_public_widget_route=is_public_widget_route,
            environment=environment,
            raw_dashboard_origins=raw_dashboard_origins,
        )

        failures: List[str] = []
        if allowed_origin is None:
            failures.append("origin")

        allowed_methods = (
            PUBLIC_WIDGET_ALLOW_METHODS
            if is_public_widget_route
            else DASHBOARD_ALLOW_METHODS
        )
        if requested_method not in allowed_methods:
            failures.append("method")

        if is_public_widget_route:
            allowed_widget_headers_lower = (
                DASHBOARD_WIDGET_ALLOWED_HEADERS_LOWER
                if allow_credentials
                else PUBLIC_WIDGET_ALLOWED_HEADERS_LOWER
            )
            if requested_headers_raw is not None and requested_headers_raw.strip():
                for part in requested_headers_raw.split(","):
                    hdr = part.strip().lower()
                    if not hdr or hdr not in allowed_widget_headers_lower:
                        failures.append("headers")
                        break
        else:
            # Preserve permissive header reflection strictly for authenticated dashboard routes.
            if requested_headers_raw is not None and requested_headers_raw.strip():
                for part in requested_headers_raw.split(","):
                    if not part.strip():
                        failures.append("headers")
                        break

        response_headers: dict[str, str] = {
            "Vary": "Origin, Access-Control-Request-Method, Access-Control-Request-Headers",
        }

        if failures:
            failure_text = "Disallowed CORS " + ", ".join(failures)
            return PlainTextResponse(
                failure_text,
                status_code=400,
                headers=response_headers,
            )

        assert allowed_origin is not None
        response_headers["Access-Control-Allow-Origin"] = allowed_origin
        response_headers["Access-Control-Allow-Methods"] = ", ".join(allowed_methods)
        response_headers["Access-Control-Max-Age"] = str(max_age)

        if is_public_widget_route:
            response_headers["Access-Control-Allow-Headers"] = ", ".join(
                DASHBOARD_WIDGET_ALLOW_HEADERS
                if allow_credentials
                else PUBLIC_WIDGET_ALLOW_HEADERS
            )
        elif requested_headers_raw and requested_headers_raw.strip():
            response_headers["Access-Control-Allow-Headers"] = requested_headers_raw.strip()
        else:
            response_headers["Access-Control-Allow-Headers"] = (
                "Accept, Accept-Language, Authorization, Content-Language, Content-Type, X-Requested-With"
            )

        if allow_credentials:
            response_headers["Access-Control-Allow-Credentials"] = "true"

        return PlainTextResponse("OK", status_code=200, headers=response_headers)

    async def _send_with_cors(
        self,
        message: Message,
        send: Send,
        raw_origin: Optional[str],
        is_public_widget_route: bool,
        environment: str,
        raw_dashboard_origins: Iterable[str],
    ) -> None:
        if message["type"] != "http.response.start":
            await send(message)
            return

        message.setdefault("headers", [])
        headers = MutableHeaders(scope=message)
        _merge_vary_header(headers, ("Origin",))

        allowed_origin, allow_credentials = self._resolve_origin_policy(
            raw_origin=raw_origin,
            is_public_widget_route=is_public_widget_route,
            environment=environment,
            raw_dashboard_origins=raw_dashboard_origins,
        )

        if allowed_origin is not None:
            headers["Access-Control-Allow-Origin"] = allowed_origin
            if allow_credentials:
                headers["Access-Control-Allow-Credentials"] = "true"

        await send(message)
