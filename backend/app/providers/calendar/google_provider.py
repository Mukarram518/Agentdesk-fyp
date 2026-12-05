"""Google Calendar API v3 provider adapter using httpx (Phase 10 Step 3)."""

from contextlib import asynccontextmanager
from datetime import datetime
import logging
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple, Union
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from app.core.encryption import (
    EncryptionConfigurationError,
    EncryptionOperationError,
    decrypt_secret,
)
from app.providers.calendar.base import (
    GOOGLE_CALENDAR_API_SCOPES,
    GOOGLE_CALENDAR_OAUTH_SCOPES,
    CalendarAuthenticationError,
    CalendarAvailabilityRequest,
    CalendarAvailabilityResult,
    CalendarBusyInterval,
    CalendarConfigurationError,
    CalendarConflictError,
    CalendarCredentials,
    CalendarEventCancelRequest,
    CalendarEventCreateRequest,
    CalendarEventResult,
    CalendarEventUpdateRequest,
    CalendarInfo,
    CalendarPermissionError,
    CalendarProvider,
    CalendarRateLimitError,
    CalendarResponseError,
    CalendarTimeoutError,
    CalendarUnavailableError,
    parse_rfc3339_datetime,
    validate_tenant_match,
)

logger = logging.getLogger(__name__)

GOOGLE_OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_CALENDAR_API_BASE_URL = "https://www.googleapis.com/calendar/v3"

_RATE_LIMIT_REASONS = frozenset(
    {
        "rateLimitExceeded",
        "userRateLimitExceeded",
        "quotaExceeded",
        "dailyLimitExceeded",
    }
)


def _format_google_event_time(dt: datetime, tz_name: Optional[str]) -> Dict[str, str]:
    payload: Dict[str, str] = {"dateTime": dt.isoformat()}
    if tz_name:
        payload["timeZone"] = tz_name
    return payload


def _parse_event_boundary(boundary: Any, *, field_name: str) -> Optional[datetime]:
    if boundary is None:
        return None
    if not isinstance(boundary, dict):
        raise CalendarResponseError(f"Google Calendar returned invalid {field_name} object.")
    raw_dt = boundary.get("dateTime")
    if raw_dt is None:
        return None
    return parse_rfc3339_datetime(raw_dt, field_name=field_name)


def _parse_retry_after(headers: httpx.Headers) -> Optional[float]:
    raw = headers.get("Retry-After")
    if not raw:
        return None
    try:
        parsed = float(raw.strip())
        return parsed if parsed >= 0 else None
    except ValueError:
        return None


def _extract_google_error_info(response: httpx.Response) -> Tuple[Optional[str], Optional[str]]:
    """Extract only safe structured Google error code/reason without tokens or bodies."""
    try:
        payload = response.json()
    except Exception:
        return None, None
    if not isinstance(payload, dict):
        return None, None

    # OAuth token endpoint errors: {"error": "invalid_grant", ...}
    if isinstance(payload.get("error"), str):
        return payload.get("error"), None

    err_obj = payload.get("error")
    if isinstance(err_obj, dict):
        errors = err_obj.get("errors")
        if isinstance(errors, list) and errors and isinstance(errors[0], dict):
            reason = errors[0].get("reason")
            return None, str(reason) if reason else None
    return None, None


class GoogleCalendarProvider(CalendarProvider):
    """CalendarProvider implementation backed by Google Calendar API v3."""

    provider_name = "google"
    REQUIRED_SCOPES = GOOGLE_CALENDAR_API_SCOPES
    OAUTH_SCOPES = GOOGLE_CALENDAR_OAUTH_SCOPES

    def __init__(
        self,
        *,
        client_id: Optional[str],
        client_secret: Optional[Union[str, SecretStr]],
        timeout_seconds: float = 8.0,
        encryption_key: Optional[Union[str, SecretStr, bytes]] = None,
        token_url: str = GOOGLE_OAUTH_TOKEN_URL,
        api_base_url: str = GOOGLE_CALENDAR_API_BASE_URL,
        http_client: Optional[httpx.AsyncClient] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        clean_client_id = client_id.strip() if isinstance(client_id, str) else ""
        if isinstance(client_secret, SecretStr):
            clean_client_secret = client_secret.get_secret_value().strip()
        elif isinstance(client_secret, str):
            clean_client_secret = client_secret.strip()
        else:
            clean_client_secret = ""

        if not clean_client_id or not clean_client_secret:
            raise CalendarConfigurationError(
                "Google Calendar provider requires GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET.",
                provider_name=self.provider_name,
            )

        if not isinstance(timeout_seconds, (int, float)) or isinstance(timeout_seconds, bool) or timeout_seconds <= 0:
            raise CalendarConfigurationError(
                "GOOGLE_CALENDAR_TIMEOUT_SECONDS must be a positive number.",
                provider_name=self.provider_name,
            )

        self._client_id = clean_client_id
        self._client_secret = clean_client_secret
        self._timeout_seconds = float(timeout_seconds)
        self._encryption_key = encryption_key
        self._token_url = token_url.rstrip("/")
        self._api_base_url = api_base_url.rstrip("/")
        self._external_http_client = http_client
        self._transport = transport

    @asynccontextmanager
    async def _client_session(self) -> AsyncIterator[httpx.AsyncClient]:
        if self._external_http_client is not None:
            yield self._external_http_client
            return

        client_kwargs: Dict[str, Any] = {"timeout": self._timeout_seconds}
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        async with httpx.AsyncClient(**client_kwargs) as client:
            yield client

    def _decrypt_refresh_token(self, credentials: CalendarCredentials) -> str:
        try:
            return decrypt_secret(
                credentials.encrypted_refresh_token,
                business_id=credentials.business_id,
                encryption_key=self._encryption_key,
            )
        except EncryptionConfigurationError as exc:
            logger.error("Google Calendar encryption configuration error for business=%s", credentials.business_id)
            raise CalendarConfigurationError(
                "Server encryption key is not configured for Google Calendar credentials.",
                provider_name=self.provider_name,
            ) from exc
        except EncryptionOperationError as exc:
            logger.warning("Rejected invalid or cross-tenant Google Calendar credentials for business=%s", credentials.business_id)
            raise CalendarAuthenticationError(
                "Stored Google Calendar credentials could not be authenticated.",
                provider_name=self.provider_name,
            ) from exc

    def _map_http_error(
        self,
        response: httpx.Response,
        *,
        is_token_endpoint: bool = False,
    ) -> Exception:
        status_code = response.status_code
        oauth_error, api_reason = _extract_google_error_info(response)

        if status_code == 401:
            return CalendarAuthenticationError(
                "Google Calendar authentication failed or access was revoked.",
                provider_name=self.provider_name,
            )

        if is_token_endpoint and status_code == 400:
            if oauth_error in {"invalid_grant", "unauthorized_client", "invalid_client", "access_denied"}:
                return CalendarAuthenticationError(
                    "Google Calendar authorization was revoked or expired. Please reconnect.",
                    provider_name=self.provider_name,
                )
            return CalendarResponseError(
                "Google OAuth token endpoint rejected the token refresh request.",
                provider_name=self.provider_name,
            )

        if status_code == 403:
            if api_reason in _RATE_LIMIT_REASONS:
                return CalendarRateLimitError(
                    "Google Calendar API rate limit exceeded.",
                    provider_name=self.provider_name,
                    retry_after=_parse_retry_after(response.headers),
                )
            return CalendarPermissionError(
                "Connected Google account lacks permission for the selected calendar.",
                provider_name=self.provider_name,
            )

        if status_code in (409, 412):
            return CalendarConflictError(
                "Google Calendar reported an event or scheduling conflict.",
                provider_name=self.provider_name,
            )

        if status_code == 429:
            return CalendarRateLimitError(
                "Google Calendar API rate limit exceeded.",
                provider_name=self.provider_name,
                retry_after=_parse_retry_after(response.headers),
            )

        if 500 <= status_code < 600:
            return CalendarUnavailableError(
                f"Google Calendar API temporarily unavailable (HTTP {status_code}).",
                provider_name=self.provider_name,
            )

        return CalendarResponseError(
            f"Unexpected Google Calendar API response (HTTP {status_code}).",
            provider_name=self.provider_name,
        )

    async def _refresh_access_token(
        self,
        client: httpx.AsyncClient,
        refresh_token: str,
    ) -> str:
        try:
            response = await client.post(
                self._token_url,
                data={
                    "client_id": self._client_id,
                    "client_secret": self._client_secret,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                },
                timeout=self._timeout_seconds,
            )
        except httpx.TimeoutException as exc:
            logger.warning("Google OAuth token refresh timed out after %.1fs", self._timeout_seconds)
            raise CalendarTimeoutError(
                "Google OAuth token refresh timed out.",
                provider_name=self.provider_name,
                timeout_seconds=self._timeout_seconds,
            ) from exc
        except httpx.RequestError as exc:
            logger.warning("Google OAuth token refresh network error")
            raise CalendarUnavailableError(
                "Unable to reach Google OAuth service.",
                provider_name=self.provider_name,
            ) from exc

        if response.status_code != 200:
            raise self._map_http_error(response, is_token_endpoint=True)

        try:
            payload = response.json()
        except ValueError as exc:
            raise CalendarResponseError(
                "Google OAuth token response was not valid JSON.",
                provider_name=self.provider_name,
            ) from exc

        if not isinstance(payload, dict):
            raise CalendarResponseError(
                "Google OAuth token response had an unexpected format.",
                provider_name=self.provider_name,
            )

        access_token = payload.get("access_token")
        if not isinstance(access_token, str) or not access_token.strip():
            raise CalendarResponseError(
                "Google OAuth token response omitted access_token.",
                provider_name=self.provider_name,
            )
        return access_token

    async def _api_request_json(
        self,
        *,
        credentials: CalendarCredentials,
        method: str,
        path: str,
        json_body: Optional[Dict[str, Any]] = None,
        allow_empty_204: bool = False,
        allow_410_gone: bool = False,
    ) -> Optional[Dict[str, Any]]:
        refresh_token = self._decrypt_refresh_token(credentials)

        async with self._client_session() as client:
            access_token = await self._refresh_access_token(client, refresh_token)
            url = f"{self._api_base_url}/{path.lstrip('/')}"
            headers = {"Authorization": f"Bearer {access_token}"}

            try:
                response = await client.request(
                    method=method,
                    url=url,
                    headers=headers,
                    json=json_body,
                    timeout=self._timeout_seconds,
                )
            except httpx.TimeoutException as exc:
                logger.warning("Google Calendar API request timed out (%s %s)", method, path)
                raise CalendarTimeoutError(
                    "Google Calendar API request timed out.",
                    provider_name=self.provider_name,
                    timeout_seconds=self._timeout_seconds,
                ) from exc
            except httpx.RequestError as exc:
                logger.warning("Google Calendar API network failure (%s %s)", method, path)
                raise CalendarUnavailableError(
                    "Unable to reach Google Calendar API.",
                    provider_name=self.provider_name,
                ) from exc

        if allow_410_gone and response.status_code == 410:
            return None

        if allow_empty_204 and response.status_code in (200, 204):
            if response.status_code == 204 or not response.content:
                return None

        if response.status_code < 200 or response.status_code >= 300:
            raise self._map_http_error(response, is_token_endpoint=False)

        try:
            payload = response.json()
        except ValueError as exc:
            raise CalendarResponseError(
                "Google Calendar API returned invalid JSON.",
                provider_name=self.provider_name,
            ) from exc

        if not isinstance(payload, dict):
            raise CalendarResponseError(
                "Google Calendar API returned an unexpected payload type.",
                provider_name=self.provider_name,
            )
        return payload

    async def list_calendars(
        self,
        credentials: CalendarCredentials,
    ) -> List[CalendarInfo]:
        payload = await self._api_request_json(
            credentials=credentials,
            method="GET",
            path="users/me/calendarList",
        )
        items = payload.get("items") if payload is not None else None
        if not isinstance(items, list):
            raise CalendarResponseError(
                "Google Calendar list response omitted 'items' list.",
                provider_name=self.provider_name,
            )

        calendars: List[CalendarInfo] = []
        for entry in items:
            if not isinstance(entry, dict):
                raise CalendarResponseError(
                    "Google Calendar list entry had an invalid structure.",
                    provider_name=self.provider_name,
                )
            cal_id = entry.get("id")
            if not isinstance(cal_id, str) or not cal_id.strip():
                raise CalendarResponseError(
                    "Google Calendar list entry omitted calendar id.",
                    provider_name=self.provider_name,
                )
            summary = entry.get("summary")
            calendars.append(
                CalendarInfo(
                    id=cal_id,
                    summary=summary if isinstance(summary, str) and summary else cal_id,
                    primary=bool(entry.get("primary", False)),
                    time_zone=entry.get("timeZone") if isinstance(entry.get("timeZone"), str) else None,
                    access_role=entry.get("accessRole") if isinstance(entry.get("accessRole"), str) else None,
                )
            )
        return calendars

    async def get_availability(
        self,
        credentials: CalendarCredentials,
        request: CalendarAvailabilityRequest,
    ) -> CalendarAvailabilityResult:
        validate_tenant_match(credentials, request.business_id)
        target_calendar_id = request.calendar_id

        payload = await self._api_request_json(
            credentials=credentials,
            method="POST",
            path="freeBusy",
            json_body={
                "timeMin": request.start_at.isoformat(),
                "timeMax": request.end_at.isoformat(),
                "timeZone": request.timezone,
                "items": [{"id": target_calendar_id}],
            },
        )
        calendars_map = payload.get("calendars") if payload is not None else None
        if not isinstance(calendars_map, dict) or target_calendar_id not in calendars_map:
            raise CalendarResponseError(
                "Google Calendar freeBusy response omitted requested calendar entry.",
                provider_name=self.provider_name,
            )

        calendar_entry = calendars_map[target_calendar_id]
        if not isinstance(calendar_entry, dict):
            raise CalendarResponseError(
                "Google Calendar freeBusy calendar entry had an invalid format.",
                provider_name=self.provider_name,
            )

        entry_errors = calendar_entry.get("errors")
        if isinstance(entry_errors, list) and entry_errors:
            reasons = {
                err.get("reason")
                for err in entry_errors
                if isinstance(err, dict) and err.get("reason")
            }
            if "notFound" in reasons:
                raise CalendarPermissionError(
                    "Selected Google calendar could not be accessed or found.",
                    provider_name=self.provider_name,
                )
            raise CalendarUnavailableError(
                "Google Calendar freeBusy lookup returned a calendar-level error.",
                provider_name=self.provider_name,
            )

        raw_busy = calendar_entry.get("busy")
        if not isinstance(raw_busy, list):
            raise CalendarResponseError(
                "Google Calendar freeBusy response omitted 'busy' intervals list.",
                provider_name=self.provider_name,
            )

        busy_intervals: List[CalendarBusyInterval] = []
        for slot in raw_busy:
            if not isinstance(slot, dict):
                raise CalendarResponseError(
                    "Google Calendar freeBusy interval had an invalid structure.",
                    provider_name=self.provider_name,
                )
            start_dt = parse_rfc3339_datetime(slot.get("start"), field_name="busy.start")
            end_dt = parse_rfc3339_datetime(slot.get("end"), field_name="busy.end")
            if end_dt <= start_dt:
                raise CalendarResponseError(
                    "Google Calendar freeBusy returned invalid interval bounds.",
                    provider_name=self.provider_name,
                )
            busy_intervals.append(CalendarBusyInterval(start_at=start_dt, end_at=end_dt))

        return CalendarAvailabilityResult(
            calendar_id=target_calendar_id,
            busy_intervals=busy_intervals,
            provider=self.provider_name,
        )

    async def create_event(
        self,
        credentials: CalendarCredentials,
        request: CalendarEventCreateRequest,
    ) -> CalendarEventResult:
        validate_tenant_match(credentials, request.business_id)
        encoded_cal_id = quote(request.calendar_id, safe="")

        event_body: Dict[str, Any] = {
            "summary": request.summary,
            "start": _format_google_event_time(request.start_at, request.timezone),
            "end": _format_google_event_time(request.end_at, request.timezone),
        }
        if request.description is not None:
            event_body["description"] = request.description
        if request.attendees:
            event_body["attendees"] = [{"email": email} for email in request.attendees]

        payload = await self._api_request_json(
            credentials=credentials,
            method="POST",
            path=f"calendars/{encoded_cal_id}/events",
            json_body=event_body,
        )
        return self._parse_event_result(payload, calendar_id=request.calendar_id)

    async def update_event(
        self,
        credentials: CalendarCredentials,
        request: CalendarEventUpdateRequest,
    ) -> CalendarEventResult:
        validate_tenant_match(credentials, request.business_id)
        encoded_cal_id = quote(request.calendar_id, safe="")
        encoded_event_id = quote(request.event_id, safe="")

        patch_body: Dict[str, Any] = {}
        if request.summary is not None:
            patch_body["summary"] = request.summary
        if request.description is not None:
            patch_body["description"] = request.description
        if request.start_at is not None and request.end_at is not None:
            patch_body["start"] = _format_google_event_time(request.start_at, request.timezone)
            patch_body["end"] = _format_google_event_time(request.end_at, request.timezone)

        payload = await self._api_request_json(
            credentials=credentials,
            method="PATCH",
            path=f"calendars/{encoded_cal_id}/events/{encoded_event_id}",
            json_body=patch_body,
        )
        return self._parse_event_result(payload, calendar_id=request.calendar_id)

    async def cancel_event(
        self,
        credentials: CalendarCredentials,
        request: CalendarEventCancelRequest,
    ) -> CalendarEventResult:
        validate_tenant_match(credentials, request.business_id)
        encoded_cal_id = quote(request.calendar_id, safe="")
        encoded_event_id = quote(request.event_id, safe="")

        await self._api_request_json(
            credentials=credentials,
            method="DELETE",
            path=f"calendars/{encoded_cal_id}/events/{encoded_event_id}",
            allow_empty_204=True,
            allow_410_gone=True,
        )
        return CalendarEventResult(
            event_id=request.event_id,
            calendar_id=request.calendar_id,
            provider=self.provider_name,
            status="cancelled",
        )

    def _parse_event_result(
        self,
        payload: Optional[Dict[str, Any]],
        *,
        calendar_id: str,
    ) -> CalendarEventResult:
        if payload is None:
            raise CalendarResponseError(
                "Google Calendar API returned empty event response.",
                provider_name=self.provider_name,
            )
        event_id = payload.get("id")
        if not isinstance(event_id, str) or not event_id.strip():
            raise CalendarResponseError(
                "Google Calendar event response omitted event id.",
                provider_name=self.provider_name,
            )

        status = payload.get("status")
        summary = payload.get("summary")
        html_link = payload.get("htmlLink")
        return CalendarEventResult(
            event_id=event_id,
            calendar_id=calendar_id,
            provider=self.provider_name,
            status=status if isinstance(status, str) and status else "confirmed",
            summary=summary if isinstance(summary, str) else None,
            start_at=_parse_event_boundary(payload.get("start"), field_name="event.start"),
            end_at=_parse_event_boundary(payload.get("end"), field_name="event.end"),
            html_link=html_link if isinstance(html_link, str) else None,
        )
