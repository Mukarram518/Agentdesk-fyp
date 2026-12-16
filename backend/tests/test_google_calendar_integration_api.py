"""Integration and security tests for Phase 10 Step 4 Google Calendar OAuth & Integration APIs."""

import base64
from datetime import datetime, timedelta, timezone
import logging
import os
from typing import List, Tuple
from urllib.parse import parse_qs, urlparse
import uuid

import httpx
from httpx import AsyncClient
from pydantic import SecretStr
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import select, text

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.core.encryption import CURRENT_KEY_VERSION
from app.core.redis import get_redis_client
from app.models import Appointment, AppointmentStatus, Business, BusinessMember, User
from app.models.business import WEEKDAY_KEYS, default_operating_hours
from app.models.business_member import MemberRole
from app.providers.calendar import (
    GOOGLE_CALENDAR_OAUTH_SCOPES,
    CalendarInfo,
    MockCalendarProvider,
)
from app.repositories import business_repository
from app.services.google_calendar_service import (
    GOOGLE_CALENDAR_STATE_PREFIX,
    GOOGLE_OAUTH_AUTHORIZE_URL,
    _state_redis_key,
    google_calendar_service,
)
from tests.conftest import verify_test_user_email

settings = get_settings()


def _new_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")


async def _register_and_login(async_client: AsyncClient, *, name: str = "Calendar Owner") -> Tuple[dict, str]:
    email = f"gcal_api_{uuid.uuid4().hex[:10]}@example.com"
    password = "StrongPassword123!"

    reg_res = await async_client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "full_name": name},
    )
    assert reg_res.status_code == 201, reg_res.text
    user_data = reg_res.json()["user"]
    await verify_test_user_email(email)

    login_res = await async_client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login_res.status_code == 200, login_res.text
    token = login_res.cookies[settings.SESSION_COOKIE_NAME]
    async_client.cookies.clear()
    return user_data, token


async def _create_owner_business(
    async_client: AsyncClient,
    *,
    name: str = "GCal Biz",
) -> Tuple[dict, str, dict]:
    user, token = await _register_and_login(async_client)
    biz_res = await async_client.post(
        "/api/v1/businesses",
        json={"name": f"{name} {uuid.uuid4().hex[:6]}"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert biz_res.status_code == 201, biz_res.text
    return user, token, biz_res.json()


async def _attach_member(business_id: uuid.UUID, user_id: uuid.UUID, role: str) -> None:
    async with async_session_factory() as db:
        db.add(BusinessMember(business_id=business_id, user_id=user_id, role=role))
        await db.commit()


async def _cleanup(*, business_ids: List[uuid.UUID], user_ids: List[uuid.UUID]) -> None:
    async with async_session_factory() as db:
        for bid in business_ids:
            biz = await db.get(Business, bid)
            if biz is not None:
                await db.delete(biz)
        for uid in user_ids:
            usr = await db.get(User, uid)
            if usr is not None:
                await db.delete(usr)
        await db.commit()

    try:
        redis_client = get_redis_client()
        keys = await redis_client.keys(f"{GOOGLE_CALENDAR_STATE_PREFIX}:*")
        if keys:
            await redis_client.delete(*keys)
    except Exception:
        pass


def _configure_google_oauth_settings(monkeypatch) -> Tuple[str, str]:
    enc_key = _new_key()
    client_secret = "google-oauth-client-secret-topsecret"
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", SecretStr(enc_key))
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "gcal-client-id.apps.googleusercontent.com")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", client_secret)
    monkeypatch.setattr(
        settings,
        "GOOGLE_CALENDAR_REDIRECT_URI",
        "http://localhost:8000/api/v1/integrations/google-calendar/callback",
    )
    monkeypatch.setattr(
        settings,
        "GOOGLE_REDIRECT_URI",
        "http://localhost:8000/api/v1/auth/google/callback",
    )
    return enc_key, client_secret


@pytest.mark.asyncio
async def test_authorization_enforced_for_unauthenticated_and_non_owners(
    async_client: AsyncClient,
    monkeypatch,
):
    _configure_google_oauth_settings(monkeypatch)
    owner, owner_token, biz = await _create_owner_business(async_client)
    member, member_token = await _register_and_login(async_client, name="Staff Member")
    admin, admin_token = await _register_and_login(async_client, name="Admin Member")

    biz_id = uuid.UUID(biz["id"])
    owner_id = uuid.UUID(owner["id"])
    member_id = uuid.UUID(member["id"])
    admin_id = uuid.UUID(admin["id"])
    await _attach_member(biz_id, member_id, MemberRole.MEMBER.value)
    await _attach_member(biz_id, admin_id, MemberRole.ADMIN.value)

    try:
        protected_calls = [
            ("GET", "/api/v1/integrations/google-calendar/connect"),
            ("GET", "/api/v1/integrations/google-calendar/status"),
            ("GET", "/api/v1/integrations/google-calendar/calendars"),
            ("POST", "/api/v1/integrations/google-calendar/select", {"calendar_id": "primary"}),
            ("POST", "/api/v1/integrations/google-calendar/disconnect"),
        ]

        # Unauthenticated -> 401
        for method, path, *rest in protected_calls:
            kwargs = {"json": rest[0]} if rest else {}
            res = await async_client.request(method, path, **kwargs)
            assert res.status_code == 401, f"{method} {path} returned {res.status_code}"

        # Non-owner member and admin -> 403
        for tok in (member_token, admin_token):
            headers = {"Authorization": f"Bearer {tok}"}
            for method, path, *rest in protected_calls:
                kwargs = {"headers": headers, **({"json": rest[0]} if rest else {})}
                res = await async_client.request(method, path, **kwargs)
                assert res.status_code == 403, f"{method} {path} returned {res.status_code}"

        # Missing encryption key -> fail closed on /connect with 503
        monkeypatch.setattr(settings, "ENCRYPTION_KEY", None)
        res_no_key = await async_client.get(
            "/api/v1/integrations/google-calendar/connect",
            headers={"Authorization": f"Bearer {owner_token}"},
        )
        assert res_no_key.status_code == 503
    finally:
        await _cleanup(business_ids=[biz_id], user_ids=[owner_id, member_id, admin_id])


@pytest.mark.asyncio
async def test_oauth_connect_callback_selection_status_disconnect_and_redaction(
    async_client: AsyncClient,
    monkeypatch,
    caplog,
):
    _, client_secret = _configure_google_oauth_settings(monkeypatch)
    owner, owner_token, biz = await _create_owner_business(async_client, name="Smile Dental")
    biz_id = uuid.UUID(biz["id"])
    owner_id = uuid.UUID(owner["id"])
    owner_headers = {"Authorization": f"Bearer {owner_token}"}

    # Enable booking hours to verify Phase 9 compatibility after disconnect
    hours = default_operating_hours()
    for day in WEEKDAY_KEYS:
        hours[day] = {"is_open": True, "intervals": [{"open": "09:00", "close": "17:00"}]}

    raw_code = "4/0AAuthCodeDoNotLogSecret"
    raw_refresh = "1//0gGoogleCalendarRefreshSecretXYZ"
    raw_access = "ya29.CalendarOAuthAccessSecretABC"
    calendar_account_email = "Clinics.Calendar.Account@Gmail.COM"

    def oauth_handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://oauth2.googleapis.com/token":
            form = parse_qs(request.content.decode("utf-8"))
            assert form["code"] == [raw_code]
            assert form["redirect_uri"] == ["http://localhost:8000/api/v1/integrations/google-calendar/callback"]
            assert form["grant_type"] == ["authorization_code"]
            return httpx.Response(
                200,
                json={
                    "access_token": raw_access,
                    "refresh_token": raw_refresh,
                    "expires_in": 3600,
                    "token_type": "Bearer",
                },
            )
        if str(request.url) == "https://www.googleapis.com/oauth2/v3/userinfo":
            assert request.headers.get("authorization") == f"Bearer {raw_access}"
            return httpx.Response(
                200,
                json={
                    "sub": "google-cal-sub-999",
                    "email": calendar_account_email,
                    "email_verified": True,
                },
            )
        return httpx.Response(404)

    mock_provider = MockCalendarProvider(
        calendars=[
            CalendarInfo(
                id="primary",
                summary="Primary Calendar",
                primary=True,
                time_zone="Asia/Karachi",
                access_role="owner",
            ),
            CalendarInfo(
                id="dental-room@group.calendar.google.com",
                summary="Dental Room Bookings",
                primary=False,
                time_zone="Asia/Karachi",
                access_role="writer",
            ),
            CalendarInfo(
                id="holidays@group.v.calendar.google.com",
                summary="Holidays (Read-Only)",
                primary=False,
                time_zone="Asia/Karachi",
                access_role="reader",
            ),
        ]
    )

    monkeypatch.setattr(google_calendar_service, "_oauth_transport", httpx.MockTransport(oauth_handler))
    monkeypatch.setattr(google_calendar_service, "_calendar_provider_override", mock_provider)

    try:
        # 0. Disconnected initial status
        initial_status = await async_client.get(
            "/api/v1/integrations/google-calendar/status",
            headers=owner_headers,
        )
        assert initial_status.status_code == 200
        assert initial_status.json()["connected"] is False
        assert initial_status.json()["selected_calendar_id"] is None

        # 1. Google Sign-In redirect_uri remains completely unchanged
        signin_res = await async_client.get("/api/v1/auth/google?redirect=false")
        assert signin_res.status_code == 200
        signin_params = parse_qs(urlparse(signin_res.json()["authorization_url"]).query)
        assert signin_params["redirect_uri"] == ["http://localhost:8000/api/v1/auth/google/callback"]

        with caplog.at_level(logging.DEBUG, logger="agentdesk"):
            # 2. Connect -> single-use Redis state bound to owner + business
            connect_res = await async_client.get(
                "/api/v1/integrations/google-calendar/connect",
                headers=owner_headers,
            )
            assert connect_res.status_code == 200
            connect_body = connect_res.json()
            assert connect_body["expires_in_seconds"] == 600
            auth_url = connect_body["authorization_url"]
            assert auth_url.startswith(GOOGLE_OAUTH_AUTHORIZE_URL)

            parsed = urlparse(auth_url)
            query = parse_qs(parsed.query)
            assert query["access_type"] == ["offline"]
            assert "consent" in query["prompt"][0]
            assert "select_account" in query["prompt"][0]
            assert query["redirect_uri"] == ["http://localhost:8000/api/v1/integrations/google-calendar/callback"]
            assert set(query["scope"][0].split()) == set(GOOGLE_CALENDAR_OAUTH_SCOPES)
            state = query["state"][0]
            assert len(state) >= 32

            # Verify Redis TTL & bound payload
            redis_client = get_redis_client()
            state_key = _state_redis_key(state)
            ttl = await redis_client.ttl(state_key)
            assert 1 <= ttl <= 600

            # 3. Complete OAuth callback -> encrypted refresh token & distinct calendar email stored
            cb_res = await async_client.get(
                f"/api/v1/integrations/google-calendar/callback?code={raw_code}&state={state}",
                headers=owner_headers,
            )
            assert cb_res.status_code == 200, cb_res.text
            cb_json = cb_res.json()
            assert cb_json["connected"] is True
            assert cb_json["account_email"] == "clinics.calendar.account@gmail.com"
            assert cb_json["requires_calendar_selection"] is True
            assert raw_refresh not in cb_res.text
            assert raw_access not in cb_res.text
            assert client_secret not in cb_res.text

            # Replay same state -> rejected with 400 (single-use)
            replay_res = await async_client.get(
                f"/api/v1/integrations/google-calendar/callback?code={raw_code}&state={state}",
                headers=owner_headers,
            )
            assert replay_res.status_code == 400

            # Verify ciphertext persisted in PostgreSQL, not plaintext
            async with async_session_factory() as db:
                raw_db_tok = (
                    await db.execute(
                        text("SELECT google_refresh_token FROM businesses WHERE id = :id"),
                        {"id": biz_id},
                    )
                ).scalar_one()
                assert raw_db_tok.startswith(f"{CURRENT_KEY_VERSION}:")
                assert raw_refresh not in raw_db_tok

                # Add a local appointment to prove disconnect preserves local appointments
                appt = Appointment(
                    business_id=biz_id,
                    customer_name="Zainab Noor",
                    customer_phone="+923001112233",
                    scheduled_at=datetime.now(timezone.utc) + timedelta(days=2),
                    duration_minutes=30,
                    status=AppointmentStatus.CONFIRMED.value,
                )
                db.add(appt)
                await db.commit()
                appt_id = appt.id

            # 4. List calendars
            cals_res = await async_client.get(
                "/api/v1/integrations/google-calendar/calendars",
                headers=owner_headers,
            )
            assert cals_res.status_code == 200
            cals_data = cals_res.json()
            assert [c["id"] for c in cals_data["calendars"]] == [
                "primary",
                "dental-room@group.calendar.google.com",
                "holidays@group.v.calendar.google.com",
            ]
            assert raw_refresh not in cals_res.text
            assert raw_db_tok not in cals_res.text

            # 5. Selection rejects unknown calendar, read-only calendar, and client-injected business_id
            bad_extra = await async_client.post(
                "/api/v1/integrations/google-calendar/select",
                headers=owner_headers,
                json={"calendar_id": "primary", "business_id": str(uuid.uuid4())},
            )
            assert bad_extra.status_code == 422

            unknown_cal = await async_client.post(
                "/api/v1/integrations/google-calendar/select",
                headers=owner_headers,
                json={"calendar_id": "nonexistent@calendar.google.com"},
            )
            assert unknown_cal.status_code == 400

            readonly_cal = await async_client.post(
                "/api/v1/integrations/google-calendar/select",
                headers=owner_headers,
                json={"calendar_id": "holidays@group.v.calendar.google.com"},
            )
            assert readonly_cal.status_code == 400

            # Valid writable calendar selection succeeds
            select_res = await async_client.post(
                "/api/v1/integrations/google-calendar/select",
                headers=owner_headers,
                json={"calendar_id": "dental-room@group.calendar.google.com"},
            )
            assert select_res.status_code == 200
            assert select_res.json()["selected_calendar_id"] == "dental-room@group.calendar.google.com"
            assert select_res.json()["selected_calendar_name"] == "Dental Room Bookings"

            # 6. Status returns safe metadata only
            status_res = await async_client.get(
                "/api/v1/integrations/google-calendar/status",
                headers=owner_headers,
            )
            assert status_res.status_code == 200
            status_json = status_res.json()
            assert status_json["connected"] is True
            assert status_json["account_email"] == "clinics.calendar.account@gmail.com"
            assert status_json["selected_calendar_id"] == "dental-room@group.calendar.google.com"
            assert status_json["requires_calendar_selection"] is False
            assert raw_refresh not in status_res.text
            assert raw_db_tok not in status_res.text

            # 7. Browser ?redirect=true and ?callback_mode=redirect modes
            connect_redir = await async_client.get(
                "/api/v1/integrations/google-calendar/connect?redirect=true",
                headers=owner_headers,
            )
            assert connect_redir.status_code == 302
            redir_state = parse_qs(urlparse(connect_redir.headers["location"]).query)["state"][0]
            cb_redir = await async_client.get(
                f"/api/v1/integrations/google-calendar/callback?code={raw_code}&state={redir_state}",
                headers=owner_headers,
            )
            assert cb_redir.status_code == 302
            assert cb_redir.headers["location"] == (
                f"{settings.FRONTEND_URL}/appointments/settings?google_calendar=connected"
            )

            connect_cb_redir = await async_client.get(
                "/api/v1/integrations/google-calendar/connect?callback_mode=redirect",
                headers=owner_headers,
            )
            assert connect_cb_redir.status_code == 200
            cb_redir_state = parse_qs(
                urlparse(connect_cb_redir.json()["authorization_url"]).query
            )["state"][0]
            denied_redir = await async_client.get(
                f"/api/v1/integrations/google-calendar/callback?error=access_denied&state={cb_redir_state}",
                headers=owner_headers,
            )
            assert denied_redir.status_code == 302
            assert denied_redir.headers["location"] == (
                f"{settings.FRONTEND_URL}/appointments/settings?google_calendar=error&reason=consent_denied"
            )

            # 8. Disconnect clears credentials while preserving appointments and Phase 9 booking
            disc_res = await async_client.post(
                "/api/v1/integrations/google-calendar/disconnect",
                headers=owner_headers,
            )
            assert disc_res.status_code == 200
            assert disc_res.json()["connected"] is False
            assert disc_res.json()["disconnected"] is True

            after_disc_status = await async_client.get(
                "/api/v1/integrations/google-calendar/status",
                headers=owner_headers,
            )
            assert after_disc_status.status_code == 200
            assert after_disc_status.json()["connected"] is False
            assert after_disc_status.json()["account_email"] is None
            assert after_disc_status.json()["selected_calendar_id"] is None

            async with async_session_factory() as db:
                preserved_appt = (
                    await db.execute(select(Appointment).where(Appointment.id == appt_id))
                ).scalar_one()
                assert preserved_appt.status == AppointmentStatus.CONFIRMED.value
                # Business owner's login email & account completely untouched
                owner_user = (
                    await db.execute(select(User).where(User.id == owner_id))
                ).scalar_one()
                assert owner_user.email == owner["email"]
                assert owner_user.email != "clinics.calendar.account@gmail.com"

            # Phase 9 local booking endpoints still work after disconnect
            patch_hours = await async_client.patch(
                "/api/v1/businesses/current/booking-settings",
                headers=owner_headers,
                json={"operating_hours": hours},
            )
            assert patch_hours.status_code == 200
            target_day = (datetime.now(timezone.utc) + timedelta(days=4)).date().isoformat()
            avail_res = await async_client.get(
                f"/api/v1/appointments/availability?date={target_day}",
                headers=owner_headers,
            )
            assert avail_res.status_code == 200
            assert len(avail_res.json()["slots"]) > 0

        # Ensure secrets/codes/tokens never appeared in application logs
        assert raw_code not in caplog.text
        assert raw_refresh not in caplog.text
        assert raw_access not in caplog.text
        assert client_secret not in caplog.text
    finally:
        await _cleanup(business_ids=[biz_id], user_ids=[owner_id])


@pytest.mark.asyncio
async def test_oauth_callback_rejects_mismatch_missing_refresh_denied_consent_and_demoted_owner(
    async_client: AsyncClient,
    monkeypatch,
):
    _configure_google_oauth_settings(monkeypatch)
    owner_a, token_a, biz_a = await _create_owner_business(async_client, name="Tenant A")
    owner_b, token_b, biz_b = await _create_owner_business(async_client, name="Tenant B")

    biz_a_id = uuid.UUID(biz_a["id"])
    biz_b_id = uuid.UUID(biz_b["id"])
    owner_a_id = uuid.UUID(owner_a["id"])
    owner_b_id = uuid.UUID(owner_b["id"])
    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}

    existing_refresh = "1//0gExistingRefreshMustSurviveFailures"
    async with async_session_factory() as db:
        await business_repository.save_google_calendar_integration(
            db,
            business_id=biz_a_id,
            google_calendar_id="primary",
            google_calendar_account_email="existing@gmail.com",
            refresh_token=existing_refresh,
        )
        await db.commit()

    def missing_refresh_handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://oauth2.googleapis.com/token":
            return httpx.Response(200, json={"access_token": "ya29.NoRefresh"})
        return httpx.Response(404)

    monkeypatch.setattr(
        google_calendar_service,
        "_oauth_transport",
        httpx.MockTransport(missing_refresh_handler),
    )

    try:
        # 1. Missing state or nonexistent state -> 400
        assert (await async_client.get("/api/v1/integrations/google-calendar/callback?code=abc")).status_code == 400
        assert (
            await async_client.get("/api/v1/integrations/google-calendar/callback?code=abc&state=nonexistent-state")
        ).status_code == 400

        # 2. User B submits User A's state -> 403 and consumes state so replay fails
        c1 = await async_client.get("/api/v1/integrations/google-calendar/connect", headers=headers_a)
        state1 = parse_qs(urlparse(c1.json()["authorization_url"]).query)["state"][0]
        mismatch_res = await async_client.get(
            f"/api/v1/integrations/google-calendar/callback?code=abc&state={state1}",
            headers=headers_b,
        )
        assert mismatch_res.status_code == 403
        # State was consumed on attempt
        assert (
            await async_client.get(
                f"/api/v1/integrations/google-calendar/callback?code=abc&state={state1}",
                headers=headers_a,
            )
        ).status_code == 400

        # 3. Denied consent -> 400, existing credentials preserved
        c2 = await async_client.get("/api/v1/integrations/google-calendar/connect", headers=headers_a)
        state2 = parse_qs(urlparse(c2.json()["authorization_url"]).query)["state"][0]
        denied_res = await async_client.get(
            f"/api/v1/integrations/google-calendar/callback?error=access_denied&state={state2}",
            headers=headers_a,
        )
        assert denied_res.status_code == 400

        # 4. Missing refresh_token from Google -> 400, existing credentials preserved
        c3 = await async_client.get("/api/v1/integrations/google-calendar/connect", headers=headers_a)
        state3 = parse_qs(urlparse(c3.json()["authorization_url"]).query)["state"][0]
        no_refresh_res = await async_client.get(
            f"/api/v1/integrations/google-calendar/callback?code=authcode&state={state3}",
            headers=headers_a,
        )
        assert no_refresh_res.status_code == 400

        # Verify Business A existing credentials remained untouched and Business B stayed disconnected
        async with async_session_factory() as db:
            integ_a = await business_repository.get_google_calendar_integration(db, business_id=biz_a_id)
            assert integ_a is not None
            assert integ_a.google_refresh_token == existing_refresh
            assert integ_a.google_calendar_id == "primary"

            integ_b = await business_repository.get_google_calendar_integration(db, business_id=biz_b_id)
            assert integ_b is not None
            assert integ_b.has_refresh_token is False

        # 5. Owner demoted between /connect and /callback -> 403
        c4 = await async_client.get("/api/v1/integrations/google-calendar/connect", headers=headers_a)
        state4 = parse_qs(urlparse(c4.json()["authorization_url"]).query)["state"][0]
        async with async_session_factory() as db:
            await db.execute(
                text("UPDATE business_members SET role = 'member' WHERE business_id = :bid AND user_id = :uid"),
                {"bid": biz_a_id, "uid": owner_a_id},
            )
            await db.commit()

        # Demoted member calling callback with their active session must be rejected by DB owner check
        demoted_res = await async_client.get(
            f"/api/v1/integrations/google-calendar/callback?code=authcode&state={state4}",
            headers=headers_a,
        )
        assert demoted_res.status_code == 403

        # 6. Tenant isolation: Business B cannot see Business A's calendar integration
        b_status = await async_client.get("/api/v1/integrations/google-calendar/status", headers=headers_b)
        assert b_status.status_code == 200
        assert b_status.json()["connected"] is False
        b_cals = await async_client.get("/api/v1/integrations/google-calendar/calendars", headers=headers_b)
        assert b_cals.status_code == 400
    finally:
        await _cleanup(business_ids=[biz_a_id, biz_b_id], user_ids=[owner_a_id, owner_b_id])


@pytest.mark.asyncio
async def test_redis_and_provider_failures_return_safe_errors(
    async_client: AsyncClient,
    monkeypatch,
):
    _configure_google_oauth_settings(monkeypatch)
    owner, owner_token, biz = await _create_owner_business(async_client, name="Resilience Biz")
    biz_id = uuid.UUID(biz["id"])
    owner_id = uuid.UUID(owner["id"])
    headers = {"Authorization": f"Bearer {token}" if (token := owner_token) else ""}

    try:
        # 1. Provider auth/timeout failure mapping on /calendars
        async with async_session_factory() as db:
            await business_repository.save_google_calendar_integration(
                db,
                business_id=biz_id,
                google_calendar_id="primary",
                google_calendar_account_email="resilience@gmail.com",
                refresh_token="1//0gTokenSecret",
            )
            await db.commit()

        monkeypatch.setattr(
            google_calendar_service,
            "_calendar_provider_override",
            MockCalendarProvider(failure_mode="auth"),
        )
        auth_fail = await async_client.get(
            "/api/v1/integrations/google-calendar/calendars",
            headers=headers,
        )
        assert auth_fail.status_code == 401
        assert "1//0gTokenSecret" not in auth_fail.text

        monkeypatch.setattr(
            google_calendar_service,
            "_calendar_provider_override",
            MockCalendarProvider(failure_mode="timeout"),
        )
        timeout_fail = await async_client.get(
            "/api/v1/integrations/google-calendar/calendars",
            headers=headers,
        )
        assert timeout_fail.status_code == 504

        # 2. Redis outage fails closed with 503 on /connect and /callback
        class BrokenRedis:
            async def set(self, *args, **kwargs):
                raise RedisConnectionError("redis down")

            async def eval(self, *args, **kwargs):
                raise RedisConnectionError("redis down")

        monkeypatch.setattr("app.services.google_calendar_service.get_redis_client", lambda: BrokenRedis())
        conn_outage = await async_client.get(
            "/api/v1/integrations/google-calendar/connect",
            headers=headers,
        )
        assert conn_outage.status_code == 503

        cb_outage = await async_client.get(
            "/api/v1/integrations/google-calendar/callback?code=abc&state=somestate",
            headers=headers,
        )
        assert cb_outage.status_code == 503
    finally:
        await _cleanup(business_ids=[biz_id], user_ids=[owner_id])


@pytest.mark.asyncio
async def test_token_exchange_rejection_logs_sanitized_status_and_error_without_secrets(
    async_client: AsyncClient,
    monkeypatch,
    caplog,
):
    _, client_secret = _configure_google_oauth_settings(monkeypatch)
    owner, owner_token, biz = await _create_owner_business(async_client, name="Diag Biz")
    biz_id = uuid.UUID(biz["id"])
    owner_id = uuid.UUID(owner["id"])
    headers = {"Authorization": f"Bearer {owner_token}"}

    cases = [
        (
            "redirect",
            401,
            {
                "error": "invalid_client",
                "error_description": "Unauthorized raw-body-sentinel-secret-info",
            },
            "status=401 error=invalid_client",
        ),
        (
            "json",
            400,
            {
                "error": "invalid_grant",
                "error_description": "Bad code raw-grant-description-sentinel",
            },
            "status=400 error=invalid_grant",
        ),
        (
            "redirect",
            502,
            "<html>upstream raw-html-body-sentinel</html>",
            "status=502 error=unknown",
        ),
    ]

    try:
        for idx, (mode, status_code, body, expected_log) in enumerate(cases):
            raw_code = f"4/0A-sensitive-auth-code-{idx}"

            async def _rejecting_handler(
                request: httpx.Request,
                _sc: int = status_code,
                _body=body,
            ) -> httpx.Response:
                assert str(request.url) == "https://oauth2.googleapis.com/token"
                if isinstance(_body, dict):
                    return httpx.Response(_sc, json=_body)
                return httpx.Response(_sc, text=_body, headers={"content-type": "text/html"})

            monkeypatch.setattr(
                google_calendar_service,
                "_oauth_transport",
                httpx.MockTransport(_rejecting_handler),
            )

            connect_res = await async_client.get(
                f"/api/v1/integrations/google-calendar/connect?callback_mode={mode}",
                headers=headers,
            )
            assert connect_res.status_code == 200, connect_res.text
            state = parse_qs(urlparse(connect_res.json()["authorization_url"]).query)["state"][0]

            caplog.clear()
            with caplog.at_level(logging.WARNING, logger="agentdesk"):
                cb_res = await async_client.get(
                    f"/api/v1/integrations/google-calendar/callback?code={raw_code}&state={state}",
                    headers=headers,
                )

            if mode == "redirect":
                assert cb_res.status_code == 302
                assert cb_res.headers["location"] == (
                    f"{settings.FRONTEND_URL}/appointments/settings?google_calendar=error&reason=token_exchange_failed"
                )
            else:
                assert cb_res.status_code == 400
                assert cb_res.json()["detail"] == "Failed to exchange Google Calendar authorization code."

            assert expected_log in caplog.text
            for sensitive in (
                client_secret,
                raw_code,
                state,
                "raw-body-sentinel-secret-info",
                "raw-grant-description-sentinel",
                "raw-html-body-sentinel",
            ):
                assert sensitive not in caplog.text
                assert sensitive not in cb_res.text
    finally:
        await _cleanup(business_ids=[biz_id], user_ids=[owner_id])
