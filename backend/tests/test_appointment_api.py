"""Integration tests for Phase 9 — Owner Appointment & Booking Settings APIs."""

import asyncio
from datetime import date, datetime, timedelta, timezone
from typing import List, Tuple
import uuid
from zoneinfo import ZoneInfo

from httpx import AsyncClient
import pytest

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.models import Business, BusinessMember, User
from app.models.business import WEEKDAY_KEYS, default_operating_hours
from app.models.business_member import MemberRole
from tests.conftest import verify_test_user_email

settings = get_settings()


async def _register_and_login(
    async_client: AsyncClient,
    *,
    name: str = "Appt Owner",
) -> Tuple[dict, str]:
    email = f"appt_api_{uuid.uuid4().hex[:10]}@example.com"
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


async def _create_owner_and_business(
    async_client: AsyncClient,
    *,
    biz_name: str = "Appt Biz",
) -> Tuple[dict, str, dict]:
    user, token = await _register_and_login(async_client, name="Owner User")
    biz_res = await async_client.post(
        "/api/v1/businesses",
        json={"name": f"{biz_name} {uuid.uuid4().hex[:6]}"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert biz_res.status_code == 201, biz_res.text
    return user, token, biz_res.json()


async def _attach_member(
    business_id: uuid.UUID,
    user_id: uuid.UUID,
    role: str,
) -> None:
    async with async_session_factory() as db:
        db.add(
            BusinessMember(
                business_id=business_id,
                user_id=user_id,
                role=role,
            )
        )
        await db.commit()


async def _cleanup_entities(*, business_ids: List[uuid.UUID], user_ids: List[uuid.UUID]) -> None:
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


def _open_all_days(*, open_str: str = "09:00", close_str: str = "13:00") -> dict:
    hours = default_operating_hours()
    for day in WEEKDAY_KEYS:
        hours[day] = {"is_open": True, "intervals": [{"open": open_str, "close": close_str}]}
    return hours


def _future_local_date(days_ahead: int = 3, tz_name: str = "Asia/Karachi") -> date:
    return (datetime.now(ZoneInfo(tz_name)) + timedelta(days=days_ahead)).date()


def _local_iso(target_date: date, hour: int, minute: int = 0, tz_name: str = "Asia/Karachi") -> str:
    return datetime(
        target_date.year,
        target_date.month,
        target_date.day,
        hour,
        minute,
        tzinfo=ZoneInfo(tz_name),
    ).isoformat()


# ---------------------------------------------------------------------------
# 1. Authentication & Owner RBAC Guards
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_appointment_and_booking_settings_require_auth_and_owner_role(async_client: AsyncClient):
    owner_user, owner_token, biz = await _create_owner_and_business(async_client, biz_name="RBAC")
    biz_id = uuid.UUID(biz["id"])
    member_user, member_token = await _register_and_login(async_client, name="Member")
    admin_user, admin_token = await _register_and_login(async_client, name="Admin")
    lonely_user, lonely_token = await _register_and_login(async_client, name="Lonely")

    try:
        # Configure open hours so owner can seed one appointment
        target_date = _future_local_date(3)
        patch_cfg = await async_client.patch(
            "/api/v1/businesses/current/booking-settings",
            json={"operating_hours": _open_all_days()},
            headers={"Authorization": f"Bearer {owner_token}"},
        )
        assert patch_cfg.status_code == 200, patch_cfg.text

        create_res = await async_client.post(
            "/api/v1/appointments",
            json={
                "customer_name": "RBAC Customer",
                "customer_phone": "+923001234567",
                "scheduled_at": _local_iso(target_date, 10, 0),
            },
            headers={"Authorization": f"Bearer {owner_token}"},
        )
        assert create_res.status_code == 201, create_res.text
        appt_id = create_res.json()["id"]

        await _attach_member(biz_id, uuid.UUID(member_user["id"]), MemberRole.MEMBER.value)
        await _attach_member(biz_id, uuid.UUID(admin_user["id"]), MemberRole.ADMIN.value)

        date_str = target_date.isoformat()

        # Unauthenticated -> 401
        assert (await async_client.get("/api/v1/businesses/current/booking-settings")).status_code == 401
        assert (
            await async_client.patch("/api/v1/businesses/current/booking-settings", json={"timezone": "UTC"})
        ).status_code == 401
        assert (await async_client.get("/api/v1/appointments")).status_code == 401
        assert (await async_client.get(f"/api/v1/appointments/availability?date={date_str}")).status_code == 401
        assert (await async_client.get(f"/api/v1/appointments/{appt_id}")).status_code == 401
        assert (await async_client.post("/api/v1/appointments", json={})).status_code == 401
        assert (await async_client.patch(f"/api/v1/appointments/{appt_id}", json={})).status_code == 401
        assert (await async_client.post(f"/api/v1/appointments/{appt_id}/cancel")).status_code == 401

        # Authenticated user with no business -> 404
        lonely_hdr = {"Authorization": f"Bearer {lonely_token}"}
        assert (await async_client.get("/api/v1/businesses/current/booking-settings", headers=lonely_hdr)).status_code == 404
        assert (await async_client.get("/api/v1/appointments", headers=lonely_hdr)).status_code == 404
        assert (await async_client.get(f"/api/v1/appointments/availability?date={date_str}", headers=lonely_hdr)).status_code == 404

        # Member & Admin -> 403 across all 8 owner-only endpoints
        for non_owner_token in (member_token, admin_token):
            hdr = {"Authorization": f"Bearer {non_owner_token}"}
            assert (await async_client.get("/api/v1/businesses/current/booking-settings", headers=hdr)).status_code == 403
            assert (
                await async_client.patch(
                    "/api/v1/businesses/current/booking-settings",
                    json={"timezone": "UTC"},
                    headers=hdr,
                )
            ).status_code == 403
            assert (await async_client.get("/api/v1/appointments", headers=hdr)).status_code == 403
            assert (await async_client.get(f"/api/v1/appointments/availability?date={date_str}", headers=hdr)).status_code == 403
            assert (await async_client.get(f"/api/v1/appointments/{appt_id}", headers=hdr)).status_code == 403
            assert (
                await async_client.post(
                    "/api/v1/appointments",
                    json={
                        "customer_name": "Blocked",
                        "customer_phone": "+923001112233",
                        "scheduled_at": _local_iso(target_date, 11, 0),
                    },
                    headers=hdr,
                )
            ).status_code == 403
            assert (
                await async_client.patch(
                    f"/api/v1/appointments/{appt_id}",
                    json={"service": "Blocked"},
                    headers=hdr,
                )
            ).status_code == 403
            assert (await async_client.post(f"/api/v1/appointments/{appt_id}/cancel", headers=hdr)).status_code == 403
    finally:
        await _cleanup_entities(
            business_ids=[biz_id],
            user_ids=[
                uuid.UUID(owner_user["id"]),
                uuid.UUID(member_user["id"]),
                uuid.UUID(admin_user["id"]),
                uuid.UUID(lonely_user["id"]),
            ],
        )


# ---------------------------------------------------------------------------
# 2. Business Booking Settings API
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_booking_settings_get_patch_and_validation(async_client: AsyncClient):
    owner_user, owner_token, biz = await _create_owner_and_business(async_client, biz_name="Settings")
    biz_id = uuid.UUID(biz["id"])
    hdr = {"Authorization": f"Bearer {owner_token}"}

    try:
        # Initial defaults
        get_res = await async_client.get("/api/v1/businesses/current/booking-settings", headers=hdr)
        assert get_res.status_code == 200, get_res.text
        data = get_res.json()
        assert data["business_id"] == str(biz_id)
        assert data["timezone"] == "Asia/Karachi"
        assert data["default_appointment_duration_minutes"] == 30
        assert data["operating_hours"]["monday"] == {"is_open": False, "intervals": []}

        # Reject invalid timezone, invalid HH:MM, empty open intervals, extra fields, empty PATCH
        for bad_payload in (
            {"timezone": "Asia/FakeCity"},
            {"operating_hours": {**default_operating_hours(), "monday": {"is_open": True, "intervals": []}}},
            {"default_appointment_duration_minutes": 0},
            {"business_id": str(uuid.uuid4())},
            {},
        ):
            bad_res = await async_client.patch(
                "/api/v1/businesses/current/booking-settings",
                json=bad_payload,
                headers=hdr,
            )
            assert bad_res.status_code == 422

        # Valid update
        updated_hours = _open_all_days(open_str="09:00", close_str="17:00")
        patch_res = await async_client.patch(
            "/api/v1/businesses/current/booking-settings",
            json={
                "timezone": "Asia/Dubai",
                "operating_hours": updated_hours,
                "default_appointment_duration_minutes": 45,
            },
            headers=hdr,
        )
        assert patch_res.status_code == 200, patch_res.text
        updated = patch_res.json()
        assert updated["timezone"] == "Asia/Dubai"
        assert updated["default_appointment_duration_minutes"] == 45
        assert updated["operating_hours"]["friday"]["is_open"] is True
    finally:
        await _cleanup_entities(business_ids=[biz_id], user_ids=[uuid.UUID(owner_user["id"])])


# ---------------------------------------------------------------------------
# 3. End-to-End Owner Appointment Lifecycle, Availability & Tenant Isolation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_owner_appointment_lifecycle_availability_filters_and_isolation(async_client: AsyncClient):
    owner1, token1, biz1 = await _create_owner_and_business(async_client, biz_name="Clinic A")
    owner2, token2, biz2 = await _create_owner_and_business(async_client, biz_name="Clinic B")
    biz1_id = uuid.UUID(biz1["id"])
    biz2_id = uuid.UUID(biz2["id"])
    hdr1 = {"Authorization": f"Bearer {token1}"}
    hdr2 = {"Authorization": f"Bearer {token2}"}

    try:
        # Configure Clinic A: 09:00-11:00, 30m default, Asia/Karachi
        target_date = _future_local_date(4)
        hours = default_operating_hours()
        hours[WEEKDAY_KEYS[target_date.weekday()]] = {
            "is_open": True,
            "intervals": [{"open": "09:00", "close": "11:00"}],
        }
        assert (
            await async_client.patch(
                "/api/v1/businesses/current/booking-settings",
                json={"operating_hours": hours},
                headers=hdr1,
            )
        ).status_code == 200

        # Static /availability route works before /{appointment_id}
        avail1 = await async_client.get(
            f"/api/v1/appointments/availability?date={target_date.isoformat()}",
            headers=hdr1,
        )
        assert avail1.status_code == 200, avail1.text
        assert avail1.json()["is_open"] is True
        assert len(avail1.json()["slots"]) == 4

        # Create appointment at 09:30 with email only & default 30m duration
        create_res = await async_client.post(
            "/api/v1/appointments",
            json={
                "customer_name": "Zara Malik",
                "customer_email": "Zara@Example.com",
                "scheduled_at": _local_iso(target_date, 9, 30),
                "service": "Consultation",
            },
            headers=hdr1,
        )
        assert create_res.status_code == 201, create_res.text
        appt1 = create_res.json()
        appt1_id = appt1["id"]
        assert appt1["business_id"] == str(biz1_id)
        assert appt1["conversation_id"] is None
        assert appt1["duration_minutes"] == 30
        assert appt1["customer_email"] == "zara@example.com"
        assert appt1["status"] == "confirmed"
        assert appt1["google_event_id"] is None

        # Owner GET detail returns 200
        detail_res = await async_client.get(f"/api/v1/appointments/{appt1_id}", headers=hdr1)
        assert detail_res.status_code == 200
        assert detail_res.json()["id"] == appt1_id

        # Overlapping booking at 09:45 returns 409 Conflict
        conflict_res = await async_client.post(
            "/api/v1/appointments",
            json={
                "customer_name": "Conflict User",
                "customer_phone": "+923001112233",
                "scheduled_at": _local_iso(target_date, 9, 45),
            },
            headers=hdr1,
        )
        assert conflict_res.status_code == 409

        # Availability now omits 09:30
        avail2 = await async_client.get(
            f"/api/v1/appointments/availability?date={target_date.isoformat()}",
            headers=hdr1,
        )
        assert len(avail2.json()["slots"]) == 3

        # Create a second pending appointment at 10:00
        create2 = await async_client.post(
            "/api/v1/appointments",
            json={
                "customer_name": "Hamza Ali",
                "customer_phone": "+923009876543",
                "scheduled_at": _local_iso(target_date, 10, 0),
                "status": "pending",
            },
            headers=hdr1,
        )
        assert create2.status_code == 201
        appt2_id = create2.json()["id"]

        # List with status filter, sorting & pagination; client business_id query param is ignored cleanly
        tamper_list = await async_client.get(
            f"/api/v1/appointments?business_id={biz2_id}",
            headers=hdr1,
        )
        assert tamper_list.status_code == 200
        assert tamper_list.json()["total"] == 2
        assert all(item["business_id"] == str(biz1_id) for item in tamper_list.json()["items"])

        # POST body with client-supplied business_id is rejected via extra='forbid'
        assert (
            await async_client.post(
                "/api/v1/appointments",
                json={
                    "business_id": str(biz2_id),
                    "customer_name": "Injected Tenant",
                    "customer_phone": "+923001112233",
                    "scheduled_at": _local_iso(target_date, 10, 30),
                },
                headers=hdr1,
            )
        ).status_code == 422

        list_pending = await async_client.get(
            "/api/v1/appointments?status=pending&sort=scheduled_at&order=asc&limit=10&offset=0",
            headers=hdr1,
        )
        assert list_pending.status_code == 200
        assert list_pending.json()["total"] == 1
        assert list_pending.json()["items"][0]["id"] == appt2_id

        # Reschedule confirmed appt1 to 10:30 via PATCH -> status becomes rescheduled
        resched = await async_client.patch(
            f"/api/v1/appointments/{appt1_id}",
            json={"scheduled_at": _local_iso(target_date, 10, 30)},
            headers=hdr1,
        )
        assert resched.status_code == 200, resched.text
        assert resched.json()["status"] == "rescheduled"

        # Editing time on already-rescheduled appt1 or transitioning it to confirmed returns 422
        assert (
            await async_client.patch(
                f"/api/v1/appointments/{appt1_id}",
                json={"scheduled_at": _local_iso(target_date, 9, 0)},
                headers=hdr1,
            )
        ).status_code == 422
        assert (
            await async_client.patch(
                f"/api/v1/appointments/{appt1_id}",
                json={"status": "confirmed"},
                headers=hdr1,
            )
        ).status_code == 422

        # Editing time/duration on pending appt2 returns 422 (must not implicitly reschedule)
        assert (
            await async_client.patch(
                f"/api/v1/appointments/{appt2_id}",
                json={"scheduled_at": _local_iso(target_date, 9, 0)},
                headers=hdr1,
            )
        ).status_code == 422
        assert (
            await async_client.patch(
                f"/api/v1/appointments/{appt2_id}",
                json={"duration_minutes": 45},
                headers=hdr1,
            )
        ).status_code == 422

        # Confirm pending appt2, then trying to reschedule it onto occupied 10:30 returns 409
        confirm2 = await async_client.patch(
            f"/api/v1/appointments/{appt2_id}",
            json={"status": "confirmed"},
            headers=hdr1,
        )
        assert confirm2.status_code == 200
        assert confirm2.json()["status"] == "confirmed"

        resched_conflict = await async_client.patch(
            f"/api/v1/appointments/{appt2_id}",
            json={"scheduled_at": _local_iso(target_date, 10, 30)},
            headers=hdr1,
        )
        assert resched_conflict.status_code == 409

        # Cancel appt1 -> status cancelled & slot 10:30 freed
        cancel_res = await async_client.post(
            f"/api/v1/appointments/{appt1_id}/cancel",
            headers=hdr1,
        )
        assert cancel_res.status_code == 200, cancel_res.text
        assert cancel_res.json()["status"] == "cancelled"

        # Cancelling again, same-status PATCH, or same-timestamp reschedule on terminal cancelled returns 422
        assert (
            await async_client.post(f"/api/v1/appointments/{appt1_id}/cancel", headers=hdr1)
        ).status_code == 422
        assert (
            await async_client.patch(
                f"/api/v1/appointments/{appt1_id}",
                json={"status": "cancelled"},
                headers=hdr1,
            )
        ).status_code == 422
        assert (
            await async_client.patch(
                f"/api/v1/appointments/{appt1_id}",
                json={"scheduled_at": _local_iso(target_date, 10, 30)},
                headers=hdr1,
            )
        ).status_code == 422

        # Cross-tenant isolation: Owner 2 gets empty list and 404 on Owner 1's appointments
        list2 = await async_client.get("/api/v1/appointments", headers=hdr2)
        assert list2.status_code == 200
        assert list2.json()["total"] == 0
        assert (await async_client.get(f"/api/v1/appointments/{appt1_id}", headers=hdr2)).status_code == 404
        assert (
            await async_client.patch(
                f"/api/v1/appointments/{appt2_id}",
                json={"service": "Tamper"},
                headers=hdr2,
            )
        ).status_code == 404
        assert (await async_client.post(f"/api/v1/appointments/{appt2_id}/cancel", headers=hdr2)).status_code == 404
    finally:
        await _cleanup_entities(
            business_ids=[biz1_id, biz2_id],
            user_ids=[uuid.UUID(owner1["id"]), uuid.UUID(owner2["id"])],
        )


# ---------------------------------------------------------------------------
# 4. Concurrent HTTP Double-Booking Protection
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_concurrent_http_create_returns_single_201_and_409(async_client: AsyncClient):
    owner, token, biz = await _create_owner_and_business(async_client, biz_name="Concurrent HTTP")
    biz_id = uuid.UUID(biz["id"])
    hdr = {"Authorization": f"Bearer {token}"}

    try:
        target_date = _future_local_date(5)
        assert (
            await async_client.patch(
                "/api/v1/businesses/current/booking-settings",
                json={"operating_hours": _open_all_days()},
                headers=hdr,
            )
        ).status_code == 200

        slot_iso = _local_iso(target_date, 10, 0)
        res1, res2 = await asyncio.gather(
            async_client.post(
                "/api/v1/appointments",
                json={
                    "customer_name": "HTTP Racer 1",
                    "customer_phone": "+923001112201",
                    "scheduled_at": slot_iso,
                },
                headers=hdr,
            ),
            async_client.post(
                "/api/v1/appointments",
                json={
                    "customer_name": "HTTP Racer 2",
                    "customer_phone": "+923001112202",
                    "scheduled_at": slot_iso,
                },
                headers=hdr,
            ),
        )
        statuses = sorted([res1.status_code, res2.status_code])
        assert statuses == [201, 409]
    finally:
        await _cleanup_entities(business_ids=[biz_id], user_ids=[uuid.UUID(owner["id"])])


# ---------------------------------------------------------------------------
# 5. Completed Status Transitions & Terminal Immutability
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_owner_completed_transitions_and_terminal_immutability(async_client: AsyncClient):
    owner, token, biz = await _create_owner_and_business(async_client, biz_name="Completed API")
    biz_id = uuid.UUID(biz["id"])
    hdr = {"Authorization": f"Bearer {token}"}

    try:
        target_date = _future_local_date(6)
        assert (
            await async_client.patch(
                "/api/v1/businesses/current/booking-settings",
                json={"operating_hours": _open_all_days()},
                headers=hdr,
            )
        ).status_code == 200

        # 1. Create two confirmed appointments (09:00 and 10:00)
        create1 = await async_client.post(
            "/api/v1/appointments",
            json={
                "customer_name": "Completed Direct",
                "customer_phone": "+923001112201",
                "scheduled_at": _local_iso(target_date, 9, 0),
                "service": "Checkup",
            },
            headers=hdr,
        )
        assert create1.status_code == 201, create1.text
        appt1_id = create1.json()["id"]

        create2 = await async_client.post(
            "/api/v1/appointments",
            json={
                "customer_name": "Completed After Resched",
                "customer_email": "done.resched@example.com",
                "scheduled_at": _local_iso(target_date, 10, 0),
            },
            headers=hdr,
        )
        assert create2.status_code == 201, create2.text
        appt2_id = create2.json()["id"]

        # Confirmed -> Completed succeeds and frees 09:00 slot
        complete1 = await async_client.patch(
            f"/api/v1/appointments/{appt1_id}",
            json={"status": "completed"},
            headers=hdr,
        )
        assert complete1.status_code == 200, complete1.text
        assert complete1.json()["status"] == "completed"

        # Confirmed -> Rescheduled -> Completed succeeds and frees 10:30 slot
        resched2 = await async_client.patch(
            f"/api/v1/appointments/{appt2_id}",
            json={"scheduled_at": _local_iso(target_date, 10, 30)},
            headers=hdr,
        )
        assert resched2.status_code == 200, resched2.text
        assert resched2.json()["status"] == "rescheduled"

        complete2 = await async_client.patch(
            f"/api/v1/appointments/{appt2_id}",
            json={"status": "completed"},
            headers=hdr,
        )
        assert complete2.status_code == 200, complete2.text
        assert complete2.json()["status"] == "completed"

        # Verify both freed slots are available again
        avail = await async_client.get(
            f"/api/v1/appointments/availability?date={target_date.isoformat()}",
            headers=hdr,
        )
        assert avail.status_code == 200
        slot_starts = {datetime.fromisoformat(s["start_at"]).strftime("%H:%M") for s in avail.json()["slots"]}
        assert "09:00" in slot_starts
        assert "10:30" in slot_starts

        # Terminal completed appointment rejects all status changes, reschedules (including same timestamp), and cancel
        for bad_patch in (
            {"status": "completed"},
            {"status": "confirmed"},
            {"status": "cancelled"},
            {"status": "rescheduled"},
            {"scheduled_at": _local_iso(target_date, 9, 0)},
            {"scheduled_at": _local_iso(target_date, 11, 0)},
            {"duration_minutes": 45},
        ):
            reject_res = await async_client.patch(
                f"/api/v1/appointments/{appt1_id}",
                json=bad_patch,
                headers=hdr,
            )
            assert reject_res.status_code == 422, f"Expected 422 for {bad_patch}, got {reject_res.status_code}: {reject_res.text}"

        assert (
            await async_client.post(f"/api/v1/appointments/{appt1_id}/cancel", headers=hdr)
        ).status_code == 422
        assert (
            await async_client.post(f"/api/v1/appointments/{appt2_id}/cancel", headers=hdr)
        ).status_code == 422
    finally:
        await _cleanup_entities(business_ids=[biz_id], user_ids=[uuid.UUID(owner["id"])])
