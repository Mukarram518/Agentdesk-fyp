"""Unit and integration tests for Phase 10 Step 3 Calendar provider abstraction."""

import base64
from datetime import datetime, timedelta, timezone
import logging
import os
from urllib.parse import parse_qs
import uuid
from zoneinfo import ZoneInfo

import httpx
from pydantic import SecretStr
import pytest

from app.core.config import Settings
from app.core.encryption import encrypt_secret
from app.providers.calendar import (
    GOOGLE_CALENDAR_API_SCOPES,
    GOOGLE_CALENDAR_OAUTH_SCOPES,
    CalendarAuthenticationError,
    CalendarAvailabilityRequest,
    CalendarBusyInterval,
    CalendarConfigurationError,
    CalendarConflictError,
    CalendarCredentials,
    CalendarEventCancelRequest,
    CalendarEventCreateRequest,
    CalendarEventUpdateRequest,
    CalendarPermissionError,
    CalendarRateLimitError,
    CalendarResponseError,
    CalendarTimeoutError,
    CalendarUnavailableError,
    CalendarValidationError,
    GoogleCalendarProvider,
    MockCalendarProvider,
    clear_calendar_provider_cache,
    get_calendar_provider,
    sanitize_calendar_error_message,
)


def _gen_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")


def _make_credentials(
    *,
    business_id: uuid.UUID,
    encryption_key: str,
    refresh_token: str = "1//0gGoogleRefreshTokenSecret",
    calendar_id: str = "primary",
) -> CalendarCredentials:
    encrypted = encrypt_secret(
        refresh_token,
        business_id=business_id,
        encryption_key=encryption_key,
    )
    return CalendarCredentials(
        business_id=business_id,
        encrypted_refresh_token=encrypted,
        calendar_id=calendar_id,
        account_email="owner@example.com",
    )


class TestCalendarProviderFactoryAndScopes:
    def test_factory_selects_mock_by_default_and_caches(self):
        clear_calendar_provider_cache()
        try:
            p1 = get_calendar_provider()
            p2 = get_calendar_provider()
            p3 = get_calendar_provider(force_reload=True)

            assert isinstance(p1, MockCalendarProvider)
            assert p1 is p2
            assert p3 is not p1
        finally:
            clear_calendar_provider_cache()

    def test_factory_selects_google_with_explicit_settings_and_validates_config(self):
        google_settings = Settings(
            _env_file=None,
            CALENDAR_PROVIDER="google",
            GOOGLE_CLIENT_ID="client-123.apps.googleusercontent.com",
            GOOGLE_CLIENT_SECRET="secret-xyz",
            GOOGLE_CALENDAR_TIMEOUT_SECONDS=10.0,
        )
        provider = get_calendar_provider(settings=google_settings)
        assert isinstance(provider, GoogleCalendarProvider)

        missing_creds_settings = Settings(
            _env_file=None,
            CALENDAR_PROVIDER="google",
            GOOGLE_CLIENT_ID=None,
            GOOGLE_CLIENT_SECRET=None,
        )
        with pytest.raises(CalendarConfigurationError):
            get_calendar_provider(settings=missing_creds_settings)

        with pytest.raises(CalendarConfigurationError):
            get_calendar_provider("unsupported-provider")

        with pytest.raises(CalendarConfigurationError):
            get_calendar_provider("")

    def test_google_scopes_follow_least_privilege(self):
        assert "https://www.googleapis.com/auth/calendar" not in GOOGLE_CALENDAR_API_SCOPES
        assert "https://www.googleapis.com/auth/calendar.events" in GOOGLE_CALENDAR_API_SCOPES
        assert "https://www.googleapis.com/auth/calendar.calendarlist.readonly" in GOOGLE_CALENDAR_API_SCOPES
        assert "https://www.googleapis.com/auth/calendar.events.freebusy" in GOOGLE_CALENDAR_API_SCOPES
        assert set(GOOGLE_CALENDAR_API_SCOPES).issubset(set(GOOGLE_CALENDAR_OAUTH_SCOPES))
        assert "email" in GOOGLE_CALENDAR_OAUTH_SCOPES


class TestCalendarModelsAndValidation:
    @pytest.mark.asyncio
    async def test_rejects_naive_datetimes_invalid_ranges_and_tenant_mismatch(self):
        biz_a = uuid.uuid4()
        biz_b = uuid.uuid4()
        now_utc = datetime.now(timezone.utc)
        naive = datetime(2026, 12, 10, 10, 0)

        with pytest.raises(CalendarValidationError):
            CalendarBusyInterval(start_at=naive, end_at=now_utc)

        with pytest.raises(CalendarValidationError):
            CalendarBusyInterval(start_at=now_utc, end_at=now_utc)

        with pytest.raises(CalendarValidationError):
            CalendarAvailabilityRequest(
                business_id=biz_a,
                calendar_id="primary",
                start_at=naive,
                end_at=now_utc + timedelta(hours=1),
            )

        with pytest.raises(CalendarValidationError):
            CalendarEventCreateRequest(
                business_id=biz_a,
                calendar_id="primary",
                summary="Consultation",
                start_at=now_utc + timedelta(hours=2),
                end_at=now_utc + timedelta(hours=1),
            )

        with pytest.raises(CalendarValidationError):
            CalendarEventUpdateRequest(
                business_id=biz_a,
                calendar_id="primary",
                event_id="evt-1",
                start_at=now_utc + timedelta(hours=1),
            )

        with pytest.raises(CalendarValidationError):
            CalendarEventUpdateRequest(
                business_id=biz_a,
                calendar_id="primary",
                event_id="evt-1",
            )

        with pytest.raises(CalendarValidationError):
            CalendarCredentials(
                business_id=biz_a,
                encrypted_refresh_token="   ",
            )

        creds_a = CalendarCredentials(
            business_id=biz_a,
            encrypted_refresh_token="v1:encrypted-secret-blob",
            calendar_id="primary",
        )
        assert "encrypted-secret-blob" not in repr(creds_a)

        req_b = CalendarAvailabilityRequest(
            business_id=biz_b,
            calendar_id="primary",
            start_at=now_utc,
            end_at=now_utc + timedelta(hours=1),
        )
        mock_provider = MockCalendarProvider()
        with pytest.raises(CalendarValidationError):
            # Tenant mismatch blocked before executing provider logic
            await mock_provider.get_availability(creds_a, req_b)


class TestMockCalendarProvider:
    @pytest.mark.asyncio
    async def test_mock_crud_availability_and_conflict_detection(self):
        biz_id = uuid.uuid4()
        key = _gen_key()
        creds = _make_credentials(business_id=biz_id, encryption_key=key)
        tz = ZoneInfo("Asia/Karachi")
        day_start = datetime(2026, 12, 15, 9, 0, tzinfo=tz)
        slot_start = datetime(2026, 12, 15, 10, 0, tzinfo=tz)
        slot_end = datetime(2026, 12, 15, 10, 30, tzinfo=tz)
        moved_start = datetime(2026, 12, 15, 11, 0, tzinfo=tz)
        moved_end = datetime(2026, 12, 15, 11, 30, tzinfo=tz)

        static_busy = CalendarBusyInterval(
            start_at=datetime(2026, 12, 15, 14, 0, tzinfo=tz),
            end_at=datetime(2026, 12, 15, 15, 0, tzinfo=tz),
        )
        provider = MockCalendarProvider(busy_intervals=[static_busy])

        calendars = await provider.list_calendars(creds)
        assert len(calendars) == 2
        assert calendars[0].id == "primary"
        assert calendars[0].primary is True

        created = await provider.create_event(
            creds,
            CalendarEventCreateRequest(
                business_id=biz_id,
                calendar_id="primary",
                summary="Dental Checkup - Sara",
                start_at=slot_start,
                end_at=slot_end,
                timezone="Asia/Karachi",
            ),
        )
        assert created.event_id.startswith("mock-evt-")
        assert created.status == "confirmed"

        # Overlapping booking conflicts with existing event
        with pytest.raises(CalendarConflictError):
            await provider.create_event(
                creds,
                CalendarEventCreateRequest(
                    business_id=biz_id,
                    calendar_id="primary",
                    summary="Overlapping Booking",
                    start_at=slot_start + timedelta(minutes=15),
                    end_at=slot_end + timedelta(minutes=15),
                ),
            )

        # Overlapping booking conflicts with static busy slot
        with pytest.raises(CalendarConflictError):
            await provider.create_event(
                creds,
                CalendarEventCreateRequest(
                    business_id=biz_id,
                    calendar_id="primary",
                    summary="Busy Slot Overlap",
                    start_at=datetime(2026, 12, 15, 14, 15, tzinfo=tz),
                    end_at=datetime(2026, 12, 15, 14, 45, tzinfo=tz),
                ),
            )

        avail = await provider.get_availability(
            creds,
            CalendarAvailabilityRequest(
                business_id=biz_id,
                calendar_id="primary",
                start_at=day_start,
                end_at=day_start + timedelta(hours=9),
                timezone="Asia/Karachi",
            ),
        )
        assert len(avail.busy_intervals) == 2

        updated = await provider.update_event(
            creds,
            CalendarEventUpdateRequest(
                business_id=biz_id,
                calendar_id="primary",
                event_id=created.event_id,
                start_at=moved_start,
                end_at=moved_end,
            ),
        )
        assert updated.start_at == moved_start

        cancelled = await provider.cancel_event(
            creds,
            CalendarEventCancelRequest(
                business_id=biz_id,
                calendar_id="primary",
                event_id=created.event_id,
            ),
        )
        assert cancelled.status == "cancelled"

        avail_after = await provider.get_availability(
            creds,
            CalendarAvailabilityRequest(
                business_id=biz_id,
                calendar_id="primary",
                start_at=day_start,
                end_at=day_start + timedelta(hours=9),
            ),
        )
        assert len(avail_after.busy_intervals) == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "mode,expected_exc",
        [
            ("auth", CalendarAuthenticationError),
            ("permission", CalendarPermissionError),
            ("conflict", CalendarConflictError),
            ("rate_limit", CalendarRateLimitError),
            ("timeout", CalendarTimeoutError),
            ("unavailable", CalendarUnavailableError),
            ("invalid_response", CalendarResponseError),
        ],
    )
    async def test_mock_failure_modes(self, mode, expected_exc):
        biz_id = uuid.uuid4()
        key = _gen_key()
        creds = _make_credentials(business_id=biz_id, encryption_key=key)
        provider = MockCalendarProvider(failure_mode=mode)

        with pytest.raises(expected_exc):
            await provider.list_calendars(creds)


class TestGoogleCalendarProvider:
    @pytest.mark.asyncio
    async def test_google_full_lifecycle_token_refresh_and_selected_calendar(self):
        key = _gen_key()
        biz_id = uuid.uuid4()
        raw_refresh = "1//0gPrivateRefreshTokenABC123"
        access_token = "ya29.a0ShortLivedAccessTokenXYZ"
        selected_cal_id = "clinic-team@group.calendar.google.com"
        creds = _make_credentials(
            business_id=biz_id,
            encryption_key=key,
            refresh_token=raw_refresh,
            calendar_id=selected_cal_id,
        )

        recorded_requests = []

        def handler(request: httpx.Request) -> httpx.Response:
            recorded_requests.append((request.method, str(request.url), dict(request.headers), request.content.decode("utf-8")))

            if str(request.url) == "https://oauth2.googleapis.com/token":
                form = parse_qs(request.content.decode("utf-8"))
                assert form["refresh_token"] == [raw_refresh]
                assert form["client_id"] == ["cid"]
                assert form["client_secret"] == ["csecret"]
                assert form["grant_type"] == ["refresh_token"]
                return httpx.Response(200, json={"access_token": access_token, "expires_in": 3600})

            assert request.headers.get("authorization") == f"Bearer {access_token}"

            if request.url.path == "/calendar/v3/users/me/calendarList":
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {
                                "id": "owner@example.com",
                                "summary": "owner@example.com",
                                "primary": True,
                                "timeZone": "Asia/Karachi",
                                "accessRole": "owner",
                            },
                            {
                                "id": selected_cal_id,
                                "summary": "Clinic Bookings",
                                "primary": False,
                                "timeZone": "Asia/Karachi",
                                "accessRole": "writer",
                            },
                        ]
                    },
                )

            if request.url.path == "/calendar/v3/freeBusy":
                return httpx.Response(
                    200,
                    json={
                        "calendars": {
                            selected_cal_id: {
                                "busy": [
                                    {
                                        "start": "2026-12-16T05:00:00Z",
                                        "end": "2026-12-16T05:30:00Z",
                                    }
                                ]
                            }
                        }
                    },
                )

            raw_path = request.url.raw_path.decode("ascii")
            expected_events_prefix = "/calendar/v3/calendars/clinic-team%40group.calendar.google.com/events"
            if request.method == "POST" and raw_path == expected_events_prefix:
                return httpx.Response(
                    200,
                    json={
                        "id": "gcal-evt-001",
                        "status": "confirmed",
                        "summary": "Appointment with Ahmed",
                        "start": {"dateTime": "2026-12-16T10:00:00+05:00"},
                        "end": {"dateTime": "2026-12-16T10:30:00+05:00"},
                        "htmlLink": "https://calendar.google.com/event?eid=gcal-evt-001",
                    },
                )

            if request.method == "PATCH" and raw_path == f"{expected_events_prefix}/gcal-evt-001":
                return httpx.Response(
                    200,
                    json={
                        "id": "gcal-evt-001",
                        "status": "confirmed",
                        "summary": "Appointment with Ahmed (Rescheduled)",
                        "start": {"dateTime": "2026-12-16T11:00:00+05:00"},
                        "end": {"dateTime": "2026-12-16T11:30:00+05:00"},
                    },
                )

            if request.method == "DELETE" and raw_path == f"{expected_events_prefix}/gcal-evt-001":
                return httpx.Response(204)

            return httpx.Response(404, json={"error": {"message": "unexpected path"}})

        provider = GoogleCalendarProvider(
            client_id="cid",
            client_secret=SecretStr("csecret"),
            timeout_seconds=8.0,
            encryption_key=key,
            transport=httpx.MockTransport(handler),
        )

        calendars = await provider.list_calendars(creds)
        assert len(calendars) == 2
        assert calendars[1].id == selected_cal_id

        tz = ZoneInfo("Asia/Karachi")
        avail = await provider.get_availability(
            creds,
            CalendarAvailabilityRequest(
                business_id=biz_id,
                calendar_id=selected_cal_id,
                start_at=datetime(2026, 12, 16, 9, 0, tzinfo=tz),
                end_at=datetime(2026, 12, 16, 17, 0, tzinfo=tz),
                timezone="Asia/Karachi",
            ),
        )
        assert len(avail.busy_intervals) == 1
        assert avail.busy_intervals[0].start_at == datetime(2026, 12, 16, 5, 0, tzinfo=timezone.utc)

        created = await provider.create_event(
            creds,
            CalendarEventCreateRequest(
                business_id=biz_id,
                calendar_id=selected_cal_id,
                summary="Appointment with Ahmed",
                start_at=datetime(2026, 12, 16, 10, 0, tzinfo=tz),
                end_at=datetime(2026, 12, 16, 10, 30, tzinfo=tz),
                timezone="Asia/Karachi",
            ),
        )
        assert created.event_id == "gcal-evt-001"
        assert created.calendar_id == selected_cal_id

        updated = await provider.update_event(
            creds,
            CalendarEventUpdateRequest(
                business_id=biz_id,
                calendar_id=selected_cal_id,
                event_id="gcal-evt-001",
                summary="Appointment with Ahmed (Rescheduled)",
                start_at=datetime(2026, 12, 16, 11, 0, tzinfo=tz),
                end_at=datetime(2026, 12, 16, 11, 30, tzinfo=tz),
                timezone="Asia/Karachi",
            ),
        )
        assert updated.summary == "Appointment with Ahmed (Rescheduled)"

        cancelled = await provider.cancel_event(
            creds,
            CalendarEventCancelRequest(
                business_id=biz_id,
                calendar_id=selected_cal_id,
                event_id="gcal-evt-001",
            ),
        )
        assert cancelled.status == "cancelled"
        assert len(recorded_requests) == 10

    @pytest.mark.asyncio
    async def test_google_rejects_cross_tenant_encrypted_token_and_redacts_logs(self, caplog):
        key = _gen_key()
        biz_a = uuid.uuid4()
        biz_b = uuid.uuid4()
        raw_refresh = "1//0gTenantARefreshTokenDoNotLeak"
        creds_for_a = _make_credentials(
            business_id=biz_a,
            encryption_key=key,
            refresh_token=raw_refresh,
        )
        # Re-wrap same ciphertext claiming business_b
        spoofed_creds = CalendarCredentials(
            business_id=biz_b,
            encrypted_refresh_token=creds_for_a.encrypted_refresh_token,
            calendar_id="primary",
        )

        called_http = False

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal called_http
            called_http = True
            return httpx.Response(200, json={})

        provider = GoogleCalendarProvider(
            client_id="cid",
            client_secret="csecret-super-secret",
            encryption_key=key,
            transport=httpx.MockTransport(handler),
        )

        with caplog.at_level(logging.DEBUG):
            with pytest.raises(CalendarAuthenticationError) as exc_info:
                await provider.list_calendars(spoofed_creds)

        assert called_http is False
        assert raw_refresh not in str(exc_info.value)
        assert creds_for_a.encrypted_refresh_token not in str(exc_info.value)
        assert raw_refresh not in caplog.text
        assert creds_for_a.encrypted_refresh_token not in caplog.text

    @pytest.mark.asyncio
    async def test_google_error_mapping_timeouts_revoked_tokens_rate_limits_and_malformed_json(self, caplog):
        key = _gen_key()
        biz_id = uuid.uuid4()
        raw_refresh = "1//0gRevokedOrSensitiveRefreshToken"
        access_token = "ya29.SensitiveAccessTokenLeakCheck"
        creds = _make_credentials(business_id=biz_id, encryption_key=key, refresh_token=raw_refresh)

        scenario = {"mode": "revoked"}

        def handler(request: httpx.Request) -> httpx.Response:
            mode = scenario["mode"]
            if str(request.url) == "https://oauth2.googleapis.com/token":
                if mode == "revoked":
                    return httpx.Response(
                        400,
                        json={"error": "invalid_grant", "error_description": f"Token {raw_refresh} expired"},
                    )
                if mode == "token_timeout":
                    raise httpx.ReadTimeout("timed out", request=request)
                if mode == "token_network":
                    raise httpx.ConnectError("dns fail", request=request)
                if mode == "token_bad_json":
                    return httpx.Response(200, text="<html>not json</html>")
                if mode == "token_missing_access":
                    return httpx.Response(200, json={"expires_in": 3600})
                return httpx.Response(200, json={"access_token": access_token})

            if mode == "api_401":
                return httpx.Response(401, json={"error": {"message": f"Invalid Bearer {access_token}"}})
            if mode == "api_403_perm":
                return httpx.Response(403, json={"error": {"errors": [{"reason": "forbidden"}]}})
            if mode == "api_403_ratelimit":
                return httpx.Response(
                    403,
                    headers={"Retry-After": "15"},
                    json={"error": {"errors": [{"reason": "userRateLimitExceeded"}]}},
                )
            if mode == "api_409":
                return httpx.Response(409, json={"error": {"message": "duplicate"}})
            if mode == "api_429":
                return httpx.Response(429, headers={"Retry-After": "42"}, json={"error": {"message": "too many"}})
            if mode == "api_503":
                return httpx.Response(503, json={"error": {"message": "backend down"}})
            if mode == "api_timeout":
                raise httpx.ReadTimeout("api timed out", request=request)
            if mode == "api_bad_json":
                return httpx.Response(200, text="{invalid json")
            if mode == "api_missing_items":
                return httpx.Response(200, json={"kind": "calendar#calendarList"})
            if mode == "api_naive_freebusy":
                return httpx.Response(
                    200,
                    json={
                        "calendars": {
                            "primary": {
                                "busy": [{"start": "2026-12-16T10:00:00", "end": "2026-12-16T10:30:00Z"}]
                            }
                        }
                    },
                )
            if mode == "api_freebusy_not_found":
                return httpx.Response(
                    200,
                    json={
                        "calendars": {
                            "primary": {"errors": [{"domain": "global", "reason": "notFound"}]}
                        }
                    },
                )
            if mode == "api_410":
                return httpx.Response(410, json={"error": {"message": "deleted"}})
            return httpx.Response(500)

        provider = GoogleCalendarProvider(
            client_id="cid",
            client_secret="csecret-do-not-log",
            timeout_seconds=2.5,
            encryption_key=key,
            transport=httpx.MockTransport(handler),
        )

        with caplog.at_level(logging.DEBUG):
            cases = [
                ("revoked", CalendarAuthenticationError),
                ("token_timeout", CalendarTimeoutError),
                ("token_network", CalendarUnavailableError),
                ("token_bad_json", CalendarResponseError),
                ("token_missing_access", CalendarResponseError),
                ("api_401", CalendarAuthenticationError),
                ("api_403_perm", CalendarPermissionError),
                ("api_403_ratelimit", CalendarRateLimitError),
                ("api_409", CalendarConflictError),
                ("api_429", CalendarRateLimitError),
                ("api_503", CalendarUnavailableError),
                ("api_timeout", CalendarTimeoutError),
                ("api_bad_json", CalendarResponseError),
                ("api_missing_items", CalendarResponseError),
            ]
            for mode, exc_cls in cases:
                scenario["mode"] = mode
                with pytest.raises(exc_cls) as exc:
                    await provider.list_calendars(creds)
                assert raw_refresh not in str(exc.value)
                assert access_token not in str(exc.value)
                assert "csecret-do-not-log" not in str(exc.value)
                if mode == "api_429":
                    assert exc.value.retry_after == 42.0
                if mode in ("token_timeout", "api_timeout"):
                    assert isinstance(exc.value, CalendarUnavailableError)
                    assert exc.value.timeout_seconds == 2.5

            # freeBusy edge cases
            tz = ZoneInfo("UTC")
            avail_req = CalendarAvailabilityRequest(
                business_id=biz_id,
                calendar_id="primary",
                start_at=datetime(2026, 12, 16, 8, 0, tzinfo=tz),
                end_at=datetime(2026, 12, 16, 12, 0, tzinfo=tz),
            )
            scenario["mode"] = "api_naive_freebusy"
            with pytest.raises(CalendarResponseError):
                await provider.get_availability(creds, avail_req)

            scenario["mode"] = "api_freebusy_not_found"
            with pytest.raises(CalendarPermissionError):
                await provider.get_availability(creds, avail_req)

            # cancel_event treats HTTP 410 Gone as already cancelled (idempotent)
            scenario["mode"] = "api_410"
            res_410 = await provider.cancel_event(
                creds,
                CalendarEventCancelRequest(
                    business_id=biz_id,
                    calendar_id="primary",
                    event_id="evt-gone",
                ),
            )
            assert res_410.status == "cancelled"

            # update_event does NOT treat 410 as success
            with pytest.raises(CalendarResponseError):
                await provider.update_event(
                    creds,
                    CalendarEventUpdateRequest(
                        business_id=biz_id,
                        calendar_id="primary",
                        event_id="evt-gone",
                        summary="New Summary",
                    ),
                )

        assert raw_refresh not in caplog.text
        assert access_token not in caplog.text
        assert "csecret-do-not-log" not in caplog.text

    def test_error_message_sanitizer_redacts_secrets(self):
        raw = (
            "Failed with Bearer ya29.abc_1234567890 refresh_token=1//0gsecret_token_val "
            "client_secret: supersecret123 v1:ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
        )
        cleaned = sanitize_calendar_error_message(raw)
        assert "ya29.abc_1234567890" not in cleaned
        assert "1//0gsecret_token_val" not in cleaned
        assert "supersecret123" not in cleaned
        assert "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789" not in cleaned
