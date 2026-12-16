"""Google Calendar OAuth 2.0 and per-business integration service (Phase 10 Step 4)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode
import uuid

import httpx
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings, unwrap_secret
from app.core.encryption import (
    EncryptionConfigurationError,
    SecretEncryptionError,
    decrypt_secret,
    resolve_encryption_key,
)
from app.core.exceptions import AgentDeskException
from app.core.logging import logger
from app.core.redis import get_redis_client
from app.models.business_member import MemberRole
from app.models.notification import NotificationEventType
from app.providers.calendar import (
    GOOGLE_CALENDAR_OAUTH_SCOPES,
    CalendarAuthenticationError,
    CalendarConfigurationError,
    CalendarCredentials,
    CalendarInfo,
    CalendarPermissionError,
    CalendarProvider,
    CalendarProviderError,
    CalendarRateLimitError,
    CalendarTimeoutError,
    CalendarUnavailableError,
    get_calendar_provider,
)
from app.repositories.business_member_repository import business_member_repository
from app.repositories.business_repository import business_repository
from app.services.notification_service import notification_service
from app.repositories.user_repository import user_repository
from app.schemas.google_calendar import (
    GoogleCalendarCallbackResponse,
    GoogleCalendarConnectResponse,
    GoogleCalendarDisconnectResponse,
    GoogleCalendarItem,
    GoogleCalendarListResponse,
    GoogleCalendarSelectResponse,
    GoogleCalendarStatusResponse,
)

GOOGLE_OAUTH_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_OAUTH_USERINFO_URL = "https://www.googleapis.com/oauth2/v3/userinfo"
GOOGLE_OAUTH_REVOKE_URL = "https://oauth2.googleapis.com/revoke"
GOOGLE_CALENDAR_STATE_PREFIX = "gcal_oauth_state"
GOOGLE_CALENDAR_STATE_TTL_SECONDS = 600  # 10 minutes
_READ_ONLY_CALENDAR_ROLES = frozenset({"reader", "freeBusyReader"})

# Atomic single-use Redis state consumption (GET + DEL in one round-trip)
_CONSUME_STATE_LUA = """
local val = redis.call("GET", KEYS[1])
if val then
    redis.call("DEL", KEYS[1])
    return val
end
return nil
"""


class GoogleCalendarIntegrationError(AgentDeskException):
    """Safe HTTP-mappable error raised by GoogleCalendarService."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 400,
        error_code: str = "google_calendar_error",
        response_mode: str = "json",
    ) -> None:
        super().__init__(message=message, status_code=status_code)
        self.error_code = error_code
        self.response_mode = response_mode


def _extract_sanitized_oauth_error(response: httpx.Response) -> str:
    """Safely extract only a sanitized OAuth error code string without response bodies or secrets."""
    try:
        payload = response.json()
    except Exception:
        return "unknown"
    if not isinstance(payload, dict):
        return "unknown"
    raw_error = payload.get("error")
    if not isinstance(raw_error, str):
        return "unknown"
    sanitized = re.sub(r"[^a-zA-Z0-9_.-]", "", raw_error.strip())[:64]
    return sanitized or "unknown"


def _state_redis_key(raw_state: str) -> str:
    digest = hashlib.sha256(raw_state.encode("utf-8")).hexdigest()
    return f"{GOOGLE_CALENDAR_STATE_PREFIX}:{digest}"


def _generate_pkce_pair() -> Tuple[str, str]:
    """Generates RFC 7636 PKCE verifier and S256 challenge."""
    code_verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    code_challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return code_verifier, code_challenge


class GoogleCalendarService:
    """Service coordinating Google Calendar OAuth and per-business integration state."""

    def __init__(
        self,
        *,
        oauth_transport: Optional[httpx.AsyncBaseTransport] = None,
        calendar_provider_override: Optional[CalendarProvider] = None,
    ) -> None:
        self._oauth_transport = oauth_transport
        self._calendar_provider_override = calendar_provider_override

    def _validate_oauth_and_encryption_config(self, app_settings: Settings) -> str:
        """Verify encryption key, Google OAuth credentials, and Calendar redirect URI are valid."""
        try:
            resolve_encryption_key(getattr(app_settings, "ENCRYPTION_KEY", None))
        except EncryptionConfigurationError as exc:
            raise GoogleCalendarIntegrationError(
                "Server encryption is not configured for Google Calendar integration.",
                status_code=503,
                error_code="encryption_not_configured",
            ) from exc

        client_id = (getattr(app_settings, "GOOGLE_CLIENT_ID", None) or "").strip()
        client_secret = unwrap_secret(getattr(app_settings, "GOOGLE_CLIENT_SECRET", None))
        if not client_id or not client_secret:
            raise GoogleCalendarIntegrationError(
                "Google Calendar OAuth client credentials are not configured on this server.",
                status_code=503,
                error_code="oauth_not_configured",
            )

        redirect_uri = (getattr(app_settings, "GOOGLE_CALENDAR_REDIRECT_URI", None) or "").strip()
        if not redirect_uri or not (
            redirect_uri.startswith("http://") or redirect_uri.startswith("https://")
        ):
            raise GoogleCalendarIntegrationError(
                "GOOGLE_CALENDAR_REDIRECT_URI is not configured with a valid HTTP/HTTPS URL.",
                status_code=503,
                error_code="invalid_redirect_uri",
            )

        return redirect_uri

    async def create_connect_url(
        self,
        *,
        user_id: uuid.UUID,
        business_id: uuid.UUID,
        response_mode: str = "json",
        app_settings: Optional[Settings] = None,
    ) -> GoogleCalendarConnectResponse:
        """Generate a single-use Redis-bound OAuth URL for Google Calendar consent."""
        cfg = app_settings or get_settings()
        redirect_uri = self._validate_oauth_and_encryption_config(cfg)

        state = secrets.token_urlsafe(32)
        code_verifier, code_challenge = _generate_pkce_pair()
        state_key = _state_redis_key(state)
        state_payload = json.dumps(
            {
                "user_id": str(user_id),
                "business_id": str(business_id),
                "redirect_uri": redirect_uri,
                "response_mode": response_mode,
                "code_verifier": code_verifier,
            },
            separators=(",", ":"),
        )

        try:
            redis_client = get_redis_client()
            await redis_client.set(
                state_key,
                state_payload,
                ex=GOOGLE_CALENDAR_STATE_TTL_SECONDS,
            )
        except RedisError as exc:
            logger.error("Failed storing Google Calendar OAuth state in Redis for business_id=%s", business_id)
            raise GoogleCalendarIntegrationError(
                "Calendar authorization service is temporarily unavailable.",
                status_code=503,
                error_code="state_store_unavailable",
            ) from exc

        params = {
            "client_id": cfg.GOOGLE_CLIENT_ID.strip(),
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(GOOGLE_CALENDAR_OAUTH_SCOPES),
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "access_type": "offline",
            "prompt": "select_account consent",
        }
        return GoogleCalendarConnectResponse(
            authorization_url=f"{GOOGLE_OAUTH_AUTHORIZE_URL}?{urlencode(params)}",
            expires_in_seconds=GOOGLE_CALENDAR_STATE_TTL_SECONDS,
        )

    async def _consume_oauth_state(self, state: Optional[str]) -> Dict[str, Any]:
        if not isinstance(state, str) or not state.strip():
            raise GoogleCalendarIntegrationError(
                "Missing OAuth state parameter.",
                status_code=400,
                error_code="missing_state",
            )

        state_key = _state_redis_key(state.strip())
        try:
            redis_client = get_redis_client()
            raw_payload = await redis_client.eval(_CONSUME_STATE_LUA, 1, state_key)
        except RedisError as exc:
            logger.error("Redis unavailable while verifying Google Calendar OAuth state")
            raise GoogleCalendarIntegrationError(
                "Calendar authorization state service is temporarily unavailable.",
                status_code=503,
                error_code="state_store_unavailable",
            ) from exc

        if not raw_payload or not isinstance(raw_payload, str):
            raise GoogleCalendarIntegrationError(
                "Invalid, expired, or already used OAuth state.",
                status_code=400,
                error_code="invalid_state",
            )

        try:
            parsed = json.loads(raw_payload)
        except ValueError as exc:
            raise GoogleCalendarIntegrationError(
                "Invalid OAuth state payload.",
                status_code=400,
                error_code="invalid_state",
            ) from exc

        if (
            not isinstance(parsed, dict)
            or not isinstance(parsed.get("user_id"), str)
            or not isinstance(parsed.get("business_id"), str)
            or not isinstance(parsed.get("redirect_uri"), str)
        ):
            raise GoogleCalendarIntegrationError(
                "Malformed OAuth state payload.",
                status_code=400,
                error_code="invalid_state",
            )
        return parsed

    async def _exchange_code_and_fetch_email(
        self,
        *,
        code: str,
        redirect_uri: str,
        app_settings: Settings,
        code_verifier: Optional[str] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> Tuple[str, str]:
        """Exchange OAuth authorization code for refresh_token and verified Google account email."""
        timeout_seconds = float(getattr(app_settings, "GOOGLE_CALENDAR_TIMEOUT_SECONDS", 8.0))
        client_kwargs: Dict[str, Any] = {"timeout": timeout_seconds}
        effective_transport = transport or self._oauth_transport
        if effective_transport is not None:
            client_kwargs["transport"] = effective_transport

        token_payload: Dict[str, str] = {
            "client_id": app_settings.GOOGLE_CLIENT_ID.strip(),
            "client_secret": unwrap_secret(app_settings.GOOGLE_CLIENT_SECRET),
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
        }
        if code_verifier:
            token_payload["code_verifier"] = code_verifier

        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                token_res = await client.post(
                    GOOGLE_OAUTH_TOKEN_URL,
                    data=token_payload,
                )
        except httpx.TimeoutException as exc:
            logger.warning("Timed out exchanging Google Calendar OAuth code")
            raise GoogleCalendarIntegrationError(
                "Timed out communicating with Google OAuth.",
                status_code=504,
                error_code="oauth_timeout",
            ) from exc
        except httpx.RequestError as exc:
            logger.warning("Network failure exchanging Google Calendar OAuth code")
            raise GoogleCalendarIntegrationError(
                "Unable to reach Google OAuth service.",
                status_code=503,
                error_code="oauth_unavailable",
            ) from exc

        if token_res.status_code != 200:
            oauth_error = _extract_sanitized_oauth_error(token_res)
            logger.warning(
                "Google Calendar OAuth token exchange rejected status=%s error=%s",
                token_res.status_code,
                oauth_error,
            )
            raise GoogleCalendarIntegrationError(
                "Failed to exchange Google Calendar authorization code.",
                status_code=400,
                error_code="token_exchange_failed",
            )

        try:
            token_data = token_res.json()
        except ValueError as exc:
            raise GoogleCalendarIntegrationError(
                "Google OAuth returned an invalid token response.",
                status_code=502,
                error_code="invalid_token_response",
            ) from exc

        if not isinstance(token_data, dict):
            raise GoogleCalendarIntegrationError(
                "Google OAuth returned an unexpected token response format.",
                status_code=502,
                error_code="invalid_token_response",
            )

        access_token = token_data.get("access_token")
        refresh_token = token_data.get("refresh_token")

        if not isinstance(access_token, str) or not access_token.strip():
            raise GoogleCalendarIntegrationError(
                "Google OAuth response did not include an access token.",
                status_code=502,
                error_code="missing_access_token",
            )

        if not isinstance(refresh_token, str) or not refresh_token.strip():
            raise GoogleCalendarIntegrationError(
                "Google did not grant offline access (missing refresh token). Please retry and allow offline calendar access.",
                status_code=400,
                error_code="missing_refresh_token",
            )

        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                userinfo_res = await client.get(
                    GOOGLE_OAUTH_USERINFO_URL,
                    headers={"Authorization": f"Bearer {access_token}"},
                )
        except httpx.TimeoutException as exc:
            logger.warning("Timed out retrieving Google userinfo for Calendar connection")
            raise GoogleCalendarIntegrationError(
                "Timed out retrieving Google account email.",
                status_code=504,
                error_code="userinfo_timeout",
            ) from exc
        except httpx.RequestError as exc:
            logger.warning("Network error retrieving Google userinfo for Calendar connection")
            raise GoogleCalendarIntegrationError(
                "Unable to reach Google account info service.",
                status_code=503,
                error_code="userinfo_unavailable",
            ) from exc

        if userinfo_res.status_code != 200:
            raise GoogleCalendarIntegrationError(
                "Unable to retrieve connected Google account email.",
                status_code=502,
                error_code="userinfo_failed",
            )

        try:
            userinfo = userinfo_res.json()
        except ValueError as exc:
            raise GoogleCalendarIntegrationError(
                "Google userinfo endpoint returned invalid JSON.",
                status_code=502,
                error_code="invalid_userinfo_response",
            ) from exc

        if not isinstance(userinfo, dict):
            raise GoogleCalendarIntegrationError(
                "Google userinfo endpoint returned an unexpected response.",
                status_code=502,
                error_code="invalid_userinfo_response",
            )

        email = userinfo.get("email")
        if userinfo.get("email_verified") is not True:
            raise GoogleCalendarIntegrationError(
                "Connected Google account email is not verified.",
                status_code=400,
                error_code="unverified_email",
            )
        if not isinstance(email, str) or not email.strip():
            raise GoogleCalendarIntegrationError(
                "Google account info did not include an email address.",
                status_code=502,
                error_code="missing_account_email",
            )

        return refresh_token.strip(), email.strip().lower()

    async def handle_oauth_callback(
        self,
        db: AsyncSession,
        *,
        code: Optional[str],
        state: Optional[str],
        oauth_error: Optional[str] = None,
        authenticated_user_id: Optional[uuid.UUID] = None,
        app_settings: Optional[Settings] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> Tuple[GoogleCalendarCallbackResponse, str]:
        """Validate/consume OAuth state, verify owner access, exchange code, and persist encrypted refresh token."""
        cfg = app_settings or get_settings()
        state_data = await self._consume_oauth_state(state)
        response_mode = str(state_data.get("response_mode") or "json")

        try:
            stored_user_id = uuid.UUID(state_data["user_id"])
            stored_business_id = uuid.UUID(state_data["business_id"])
        except ValueError as exc:
            raise GoogleCalendarIntegrationError(
                "Invalid OAuth state binding.",
                status_code=400,
                error_code="invalid_state",
                response_mode=response_mode,
            ) from exc

        stored_redirect_uri = state_data["redirect_uri"]
        configured_redirect_uri = (getattr(cfg, "GOOGLE_CALENDAR_REDIRECT_URI", None) or "").strip()
        if not configured_redirect_uri or not hmac.compare_digest(
            stored_redirect_uri, configured_redirect_uri
        ):
            raise GoogleCalendarIntegrationError(
                "OAuth callback redirect URI mismatch.",
                status_code=400,
                error_code="redirect_uri_mismatch",
                response_mode=response_mode,
            )

        if authenticated_user_id is None:
            raise GoogleCalendarIntegrationError(
                "An authenticated business owner session is required to complete Google Calendar connection.",
                status_code=401,
                error_code="authentication_required",
                response_mode=response_mode,
            )

        if not hmac.compare_digest(str(authenticated_user_id), str(stored_user_id)):
            raise GoogleCalendarIntegrationError(
                "OAuth state does not belong to the active user session.",
                status_code=403,
                error_code="state_user_mismatch",
                response_mode=response_mode,
            )

        raw_verifier = state_data.get("code_verifier")
        if not isinstance(raw_verifier, str) or not raw_verifier.strip():
            raise GoogleCalendarIntegrationError(
                "Malformed OAuth PKCE state payload.",
                status_code=400,
                error_code="invalid_state",
                response_mode=response_mode,
            )

        if oauth_error:
            raise GoogleCalendarIntegrationError(
                "Google Calendar authorization was cancelled or denied.",
                status_code=400,
                error_code="consent_denied",
                response_mode=response_mode,
            )

        if not isinstance(code, str) or not code.strip():
            raise GoogleCalendarIntegrationError(
                "Missing OAuth authorization code.",
                status_code=400,
                error_code="missing_code",
                response_mode=response_mode,
            )

        # Revalidate active user + active owner membership for stored business
        user = await user_repository.get_by_id(db, stored_user_id)
        if user is None or not user.is_active:
            raise GoogleCalendarIntegrationError(
                "Owner account is no longer active.",
                status_code=403,
                error_code="owner_unauthorized",
                response_mode=response_mode,
            )

        membership = await business_member_repository.get_membership_with_business(
            db,
            business_id=stored_business_id,
            user_id=stored_user_id,
        )
        if (
            membership is None
            or membership.role != MemberRole.OWNER.value
            or membership.business is None
            or not membership.business.is_active
        ):
            raise GoogleCalendarIntegrationError(
                "Owner authorization could not be verified for this business.",
                status_code=403,
                error_code="owner_unauthorized",
                response_mode=response_mode,
            )

        try:
            redirect_uri = self._validate_oauth_and_encryption_config(cfg)
            refresh_token, account_email = await self._exchange_code_and_fetch_email(
                code=code.strip(),
                redirect_uri=redirect_uri,
                app_settings=cfg,
                code_verifier=raw_verifier.strip(),
                transport=transport,
            )
        except GoogleCalendarIntegrationError as exc:
            exc.response_mode = response_mode
            raise

        # Preserve calendar selection only when reconnecting the exact same Google account
        existing_email = (membership.business.google_calendar_account_email or "").strip().lower()
        next_calendar_id = (
            membership.business.google_calendar_id
            if existing_email == account_email and membership.business.google_calendar_id
            else None
        )

        await business_repository.save_google_calendar_integration(
            db,
            business_id=stored_business_id,
            google_calendar_id=next_calendar_id,
            google_calendar_account_email=account_email,
            refresh_token=refresh_token,
            encryption_key=getattr(cfg, "ENCRYPTION_KEY", None),
        )
        await db.commit()

        logger.info("Connected Google Calendar for business_id=%s", stored_business_id)
        return (
            GoogleCalendarCallbackResponse(
                connected=True,
                account_email=account_email,
                selected_calendar_id=next_calendar_id,
                requires_calendar_selection=next_calendar_id is None,
                message=(
                    "Google Calendar connected. Please select a calendar to finish setup."
                    if next_calendar_id is None
                    else "Google Calendar reconnected successfully."
                ),
            ),
            response_mode,
        )

    async def get_status(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        app_settings: Optional[Settings] = None,
    ) -> GoogleCalendarStatusResponse:
        """Return safe non-secret Google Calendar connection status metadata."""
        cfg = app_settings or get_settings()
        integration = await business_repository.get_google_calendar_integration(
            db,
            business_id=business_id,
            only_active=True,
            include_refresh_token=False,
        )
        if integration is None:
            raise GoogleCalendarIntegrationError(
                "Business not found.",
                status_code=404,
                error_code="business_not_found",
            )

        connected = bool(integration.has_refresh_token)
        selected_id = integration.google_calendar_id if connected else None
        selected_name = "Primary Calendar" if selected_id == "primary" else selected_id
        requires_selection = connected and selected_id is None

        if not connected:
            status_message = "Not connected. Appointments operate in local-only mode."
        elif requires_selection:
            status_message = "Connected to Google account. Select a target calendar."
        else:
            status_message = "Connected and calendar selected."

        return GoogleCalendarStatusResponse(
            connected=connected,
            account_email=integration.google_calendar_account_email if connected else None,
            selected_calendar_id=selected_id,
            selected_calendar_name=selected_name,
            calendar_provider=str(getattr(cfg, "CALENDAR_PROVIDER", "mock")),
            requires_calendar_selection=requires_selection,
            status_message=status_message,
        )

    def _resolve_provider(
        self,
        *,
        provider_override: Optional[CalendarProvider] = None,
        app_settings: Optional[Settings] = None,
    ) -> CalendarProvider:
        if provider_override is not None:
            return provider_override
        if self._calendar_provider_override is not None:
            return self._calendar_provider_override
        try:
            return get_calendar_provider(settings=app_settings)
        except CalendarConfigurationError as exc:
            raise GoogleCalendarIntegrationError(
                "Calendar provider is not properly configured.",
                status_code=503,
                error_code="provider_not_configured",
            ) from exc

    async def _require_connected_credentials(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
    ) -> CalendarCredentials:
        business = await business_repository.get_by_id(db, business_id=business_id, only_active=True)
        if business is None:
            raise GoogleCalendarIntegrationError(
                "Business not found.",
                status_code=404,
                error_code="business_not_found",
            )
        if not business.google_refresh_token:
            raise GoogleCalendarIntegrationError(
                "Google Calendar is not connected for this business.",
                status_code=400,
                error_code="calendar_not_connected",
            )
        return CalendarCredentials(
            business_id=business.id,
            encrypted_refresh_token=business.google_refresh_token,
            calendar_id=business.google_calendar_id or "primary",
            account_email=business.google_calendar_account_email,
        )

    def _map_provider_error(self, exc: CalendarProviderError) -> GoogleCalendarIntegrationError:
        if isinstance(exc, CalendarAuthenticationError):
            return GoogleCalendarIntegrationError(
                "Google Calendar authorization is invalid or revoked. Please reconnect.",
                status_code=401,
                error_code="calendar_auth_failed",
            )
        if isinstance(exc, CalendarPermissionError):
            return GoogleCalendarIntegrationError(
                "Connected Google account lacks permission to access calendars.",
                status_code=403,
                error_code="calendar_permission_denied",
            )
        if isinstance(exc, CalendarRateLimitError):
            return GoogleCalendarIntegrationError(
                "Google Calendar API rate limit exceeded. Please try again shortly.",
                status_code=429,
                error_code="calendar_rate_limited",
            )
        if isinstance(exc, CalendarTimeoutError):
            return GoogleCalendarIntegrationError(
                "Google Calendar request timed out.",
                status_code=504,
                error_code="calendar_timeout",
            )
        if isinstance(exc, (CalendarUnavailableError, CalendarConfigurationError)):
            return GoogleCalendarIntegrationError(
                "Google Calendar service is temporarily unavailable.",
                status_code=503,
                error_code="calendar_unavailable",
            )
        return GoogleCalendarIntegrationError(
            "Unable to retrieve calendars from Google Calendar.",
            status_code=502,
            error_code="calendar_provider_error",
        )

    async def list_calendars(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        provider_override: Optional[CalendarProvider] = None,
        app_settings: Optional[Settings] = None,
    ) -> GoogleCalendarListResponse:
        """List accessible calendars for the business's connected Google account."""
        credentials = await self._require_connected_credentials(db, business_id=business_id)
        provider = self._resolve_provider(
            provider_override=provider_override,
            app_settings=app_settings,
        )

        try:
            raw_calendars: List[CalendarInfo] = await provider.list_calendars(credentials)
        except CalendarProviderError as exc:
            raise self._map_provider_error(exc) from exc

        business = await business_repository.get_by_id(db, business_id=business_id, only_active=True)
        items = [
            GoogleCalendarItem(
                id=cal.id,
                summary=cal.summary,
                primary=cal.primary,
                time_zone=cal.time_zone,
                access_role=cal.access_role,
            )
            for cal in raw_calendars
        ]
        return GoogleCalendarListResponse(
            calendars=items,
            selected_calendar_id=business.google_calendar_id if business else None,
        )

    async def select_calendar(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        calendar_id: str,
        provider_override: Optional[CalendarProvider] = None,
        app_settings: Optional[Settings] = None,
    ) -> GoogleCalendarSelectResponse:
        """Validate requested calendar belongs to the connected account and persist selection."""
        credentials = await self._require_connected_credentials(db, business_id=business_id)
        provider = self._resolve_provider(
            provider_override=provider_override,
            app_settings=app_settings,
        )

        try:
            raw_calendars: List[CalendarInfo] = await provider.list_calendars(credentials)
        except CalendarProviderError as exc:
            raise self._map_provider_error(exc) from exc

        matched = next((cal for cal in raw_calendars if cal.id == calendar_id), None)
        if matched is None:
            raise GoogleCalendarIntegrationError(
                "Selected calendar was not found on the connected Google account.",
                status_code=400,
                error_code="calendar_not_found",
            )

        if matched.access_role in _READ_ONLY_CALENDAR_ROLES:
            raise GoogleCalendarIntegrationError(
                "Selected calendar is read-only. Choose a calendar with write access.",
                status_code=400,
                error_code="calendar_read_only",
            )

        updated_business = await business_repository.update_google_calendar_integration(
            db,
            business_id=business_id,
            google_calendar_id=matched.id,
        )
        await db.commit()

        logger.info("Updated selected Google Calendar for business_id=%s", business_id)
        return GoogleCalendarSelectResponse(
            connected=True,
            account_email=updated_business.google_calendar_account_email if updated_business else credentials.account_email,
            selected_calendar_id=matched.id,
            selected_calendar_name=matched.summary,
        )

    async def _revoke_refresh_token_upstream(
        self,
        *,
        refresh_token: str,
        app_settings: Settings,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> bool:
        """Best-effort upstream OAuth revocation without logging tokens or response bodies."""
        timeout_seconds = float(getattr(app_settings, "GOOGLE_CALENDAR_TIMEOUT_SECONDS", 8.0))
        client_kwargs: Dict[str, Any] = {"timeout": timeout_seconds}
        effective_transport = transport or self._oauth_transport
        if effective_transport is not None:
            client_kwargs["transport"] = effective_transport

        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                revoke_res = await client.post(
                    GOOGLE_OAUTH_REVOKE_URL,
                    data={"token": refresh_token},
                )
        except httpx.TimeoutException:
            logger.warning("Timed out revoking Google Calendar OAuth token upstream.")
            return False
        except httpx.RequestError:
            logger.warning("Network error revoking Google Calendar OAuth token upstream.")
            return False
        except Exception as exc:
            logger.warning(
                "Unexpected error revoking Google Calendar OAuth token upstream error_type=%s",
                type(exc).__name__,
            )
            return False

        if revoke_res.status_code != 200:
            oauth_error = _extract_sanitized_oauth_error(revoke_res)
            logger.warning(
                "Google Calendar upstream OAuth revocation returned status=%s error=%s",
                revoke_res.status_code,
                oauth_error,
            )
            return False
        return True

    async def disconnect(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        app_settings: Optional[Settings] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        arq_pool: Optional[Any] = None,
    ) -> GoogleCalendarDisconnectResponse:
        """Best-effort revoke Google token upstream and clear credentials while preserving local appointments."""
        cfg = app_settings or get_settings()
        existing = await business_repository.get_by_id(
            db,
            business_id=business_id,
            only_active=True,
        )
        if existing is None:
            raise GoogleCalendarIntegrationError(
                "Business not found.",
                status_code=404,
                error_code="business_not_found",
            )

        decrypted_token: Optional[str] = None
        if existing.google_refresh_token:
            try:
                decrypted_token = decrypt_secret(
                    existing.google_refresh_token,
                    business_id=business_id,
                    encryption_key=getattr(cfg, "ENCRYPTION_KEY", None),
                )
            except SecretEncryptionError as exc:
                logger.warning(
                    "Unable to decrypt stored Google Calendar token during disconnect business_id=%s error_type=%s",
                    business_id,
                    type(exc).__name__,
                )

        had_connection = bool(
            existing.google_refresh_token
            or existing.google_calendar_id
            or existing.google_calendar_account_email
        )
        cleared = await business_repository.clear_google_calendar_integration(
            db,
            business_id=business_id,
            only_active=True,
        )
        if cleared is None:
            raise GoogleCalendarIntegrationError(
                "Business not found.",
                status_code=404,
                error_code="business_not_found",
            )
        notif_outbox_ids: List[uuid.UUID] = []
        if had_connection and isinstance(db, AsyncSession) and not hasattr(db, "_mock_name"):
            notif_outbox_ids = await notification_service.record_event_in_tx(
                db,
                business_id=business_id,
                event_type=NotificationEventType.INTEGRATION_DISCONNECTED.value,
                severity="warning",
                title="Google Calendar Disconnected",
                message="Your Google Calendar integration was disconnected. Local appointments remain preserved.",
                idempotency_key=f"integration_disconnected:google_calendar:{uuid.uuid4()}",
                link_url="/appointments/settings",
                resource_type="integration",
                resource_id="google_calendar",
            )
        await db.commit()
        if notif_outbox_ids:
            await notification_service.enqueue_delivery_jobs(
                notif_outbox_ids,
                arq_pool=arq_pool,
            )

        should_revoke_upstream = bool(
            decrypted_token
            and (
                transport is not None
                or self._oauth_transport is not None
                or (getattr(cfg, "CALENDAR_PROVIDER", "mock") or "").strip().lower() == "google"
            )
        )
        if should_revoke_upstream and decrypted_token is not None:
            await self._revoke_refresh_token_upstream(
                refresh_token=decrypted_token,
                app_settings=cfg,
                transport=transport,
            )

        logger.info("Disconnected Google Calendar for business_id=%s", business_id)
        return GoogleCalendarDisconnectResponse(
            connected=False,
            disconnected=True,
            message="Google Calendar disconnected. Existing local appointments are preserved.",
        )


google_calendar_service = GoogleCalendarService()
