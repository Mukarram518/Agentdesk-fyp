"""Integration tests for AgentDesk Phase 8.5, Step 4 — Lead Inbox & CSV Export API Routes.

Covers all Step 4 functional and security requirements against isolated agentdesk_test & Redis:
1. Unauthenticated (401), non-owner member/admin (403), and no-business user (404) checks.
2. Owner listing (GET /api/v1/leads) with filters, allowlisted sorting, pagination, total count,
   and resistance to client-supplied business_id tampering.
3. Single-lead retrieval (GET /api/v1/leads/{lead_id}) for own-business (200) vs cross-tenant/missing (404).
4. Status update (PATCH /api/v1/leads/{lead_id}) across all 5 approved statuses, rejecting invalid
   statuses and protected field overrides (422), and preventing cross-tenant modification (404).
5. Streamed CSV export (GET /api/v1/leads/export): route precedence before /{lead_id}, CSV headers,
   UTF-8 BOM + Urdu/Unicode + RFC 4180 quoting, formula-injection neutralization, filter/sort
   parity ignoring dashboard limit/offset, empty export handling, rate-limit invocation with trusted
   IDs, HTTP 429 on limit breach, and fail-closed HTTP 503 on Redis unavailability without streaming.
"""

import csv
from datetime import datetime, timedelta, timezone
import io
from typing import List, Tuple
from unittest.mock import MagicMock, patch
import uuid

from httpx import AsyncClient
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import update

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.models import Business, BusinessMember, Lead, User
from app.models.business_member import MemberRole
from app.repositories.lead_repository import lead_repository
from app.services.lead_service import LEAD_CSV_HEADERS, lead_service
from tests.conftest import verify_test_user_email

settings = get_settings()


async def _register_and_login(
    async_client: AsyncClient,
    *,
    name: str = "Owner User",
) -> Tuple[dict, str]:
    email = f"lead_api_{uuid.uuid4().hex[:10]}@example.com"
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
    biz_name: str = "Lead API Biz",
) -> Tuple[dict, str, dict]:
    user, token = await _register_and_login(async_client, name="Lead Owner")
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


async def _create_lead(
    *,
    business_id: uuid.UUID,
    name: str | None,
    contact: str | None,
    need: str | None,
    score: str = "warm",
    status: str = "new",
    buying_signals: List[str] | None = None,
    created_at: datetime | None = None,
    updated_at: datetime | None = None,
) -> Lead:
    async with async_session_factory() as db:
        lead = await lead_repository.create_lead(
            db,
            business_id=business_id,
            name=name,
            contact=contact,
            need=need,
            score=score,
            status=status,
            buying_signals=buying_signals or [],
            source_channel="web",
        )
        if created_at is not None or updated_at is not None:
            values = {}
            if created_at is not None:
                values["created_at"] = created_at
            if updated_at is not None:
                values["updated_at"] = updated_at
            await db.execute(update(Lead).where(Lead.id == lead.id).values(**values))
        await db.commit()
        await db.refresh(lead)
        return lead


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


# ---------------------------------------------------------------------------
# 1. Authentication & Owner Authorization Guards
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_lead_endpoints_require_auth_and_owner_role(async_client: AsyncClient):
    """Unauthenticated gets 401, no-business gets 404, non-owner member/admin gets 403 across all 4 endpoints."""
    owner_user, owner_token, biz = await _create_owner_and_business(async_client, biz_name="AuthGuard")
    biz_id = uuid.UUID(biz["id"])
    member_user, member_token = await _register_and_login(async_client, name="Regular Member")
    admin_user, admin_token = await _register_and_login(async_client, name="Admin Member")
    lonely_user, lonely_token = await _register_and_login(async_client, name="No Biz User")

    try:
        lead = await _create_lead(
            business_id=biz_id,
            name="Guard Lead",
            contact="+923001112233",
            need="Pricing info",
        )

        await _attach_member(biz_id, uuid.UUID(member_user["id"]), MemberRole.MEMBER.value)
        await _attach_member(biz_id, uuid.UUID(admin_user["id"]), MemberRole.ADMIN.value)

        # Unauthenticated -> 401
        assert (await async_client.get("/api/v1/leads")).status_code == 401
        assert (await async_client.get("/api/v1/leads/export")).status_code == 401
        assert (await async_client.get(f"/api/v1/leads/{lead.id}")).status_code == 401
        assert (
            await async_client.patch(f"/api/v1/leads/{lead.id}", json={"status": "contacted"})
        ).status_code == 401

        # Authenticated user with no business -> 404
        assert (
            await async_client.get("/api/v1/leads", headers={"Authorization": f"Bearer {lonely_token}"})
        ).status_code == 404
        assert (
            await async_client.get("/api/v1/leads/export", headers={"Authorization": f"Bearer {lonely_token}"})
        ).status_code == 404

        # Regular member and admin -> 403 on all 4 owner-only endpoints
        for non_owner_token in (member_token, admin_token):
            headers = {"Authorization": f"Bearer {non_owner_token}"}
            assert (await async_client.get("/api/v1/leads", headers=headers)).status_code == 403
            assert (await async_client.get("/api/v1/leads/export", headers=headers)).status_code == 403
            assert (await async_client.get(f"/api/v1/leads/{lead.id}", headers=headers)).status_code == 403
            assert (
                await async_client.patch(
                    f"/api/v1/leads/{lead.id}",
                    json={"status": "contacted"},
                    headers=headers,
                )
            ).status_code == 403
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
# 2. List, Filter, Sort, Pagination, Detail & Tenant Isolation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_lead_list_filters_sorting_pagination_and_tenant_isolation(async_client: AsyncClient):
    """Owner lists filtered/sorted paginated leads with accurate total; client business_id cannot leak tenant B."""
    owner_a, token_a, biz_a = await _create_owner_and_business(async_client, biz_name="List Biz A")
    owner_b, token_b, biz_b = await _create_owner_and_business(async_client, biz_name="List Biz B")
    biz_a_id = uuid.UUID(biz_a["id"])
    biz_b_id = uuid.UUID(biz_b["id"])

    try:
        base = datetime(2026, 10, 1, 9, 0, tzinfo=timezone.utc)
        l1 = await _create_lead(
            business_id=biz_a_id,
            name="Lead One",
            contact="+923001000001",
            need="Starter",
            score="hot",
            status="qualified",
            created_at=base + timedelta(hours=1),
            updated_at=base + timedelta(hours=1),
        )
        l2 = await _create_lead(
            business_id=biz_a_id,
            name="Lead Two",
            contact="+923001000002",
            need="Pro",
            score="hot",
            status="qualified",
            created_at=base + timedelta(hours=2),
            updated_at=base + timedelta(hours=2),
        )
        await _create_lead(
            business_id=biz_a_id,
            name="Lead Three",
            contact="+923001000003",
            need="Enterprise",
            score="hot",
            status="qualified",
            created_at=base + timedelta(hours=3),
            updated_at=base + timedelta(hours=3),
        )
        await _create_lead(
            business_id=biz_a_id,
            name="Lead Warm",
            contact="+923001000004",
            need="Consultation",
            score="warm",
            status="new",
            created_at=base + timedelta(hours=4),
            updated_at=base + timedelta(hours=4),
        )
        lead_b = await _create_lead(
            business_id=biz_b_id,
            name="Tenant B Secret Lead",
            contact="+923009990001",
            need="Private",
            score="hot",
            status="qualified",
            created_at=base + timedelta(hours=2),
            updated_at=base + timedelta(hours=2),
        )

        headers_a = {"Authorization": f"Bearer {token_a}"}

        # Filtered, sorted ascending, paginated slice (even if client tries passing business_id=biz_b_id)
        list_res = await async_client.get(
            "/api/v1/leads",
            params={
                "status": "qualified",
                "score": "hot",
                "date_from": base.isoformat(),
                "date_to": (base + timedelta(hours=3)).isoformat(),
                "sort": "created_at",
                "order": "asc",
                "limit": 1,
                "offset": 1,
                "business_id": str(biz_b_id),
            },
            headers=headers_a,
        )
        assert list_res.status_code == 200, list_res.text
        data = list_res.json()
        assert data["total"] == 3
        assert data["limit"] == 1
        assert data["offset"] == 1
        assert len(data["items"]) == 1
        assert data["items"][0]["id"] == str(l2.id)
        assert data["items"][0]["business_id"] == str(biz_a_id)

        # Default sort created_at DESC returns Lead Warm first (total 4 for Business A)
        default_res = await async_client.get("/api/v1/leads", headers=headers_a)
        assert default_res.status_code == 200
        default_data = default_res.json()
        assert default_data["total"] == 4
        assert default_data["items"][0]["name"] == "Lead Warm"
        assert all(item["business_id"] == str(biz_a_id) for item in default_data["items"])

        # Invalid filters rejected with 422
        for bad_params in (
            {"sort": "name"},
            {"order": "up"},
            {"status": "closed"},
            {"score": "vip"},
            {"date_from": (base + timedelta(days=2)).isoformat(), "date_to": base.isoformat()},
        ):
            bad_res = await async_client.get("/api/v1/leads", params=bad_params, headers=headers_a)
            assert bad_res.status_code == 422

        # Owner can retrieve own lead (200), but cross-tenant/missing lead returns 404 and bad UUID returns 422
        get_own = await async_client.get(f"/api/v1/leads/{l1.id}", headers=headers_a)
        assert get_own.status_code == 200
        assert get_own.json()["id"] == str(l1.id)
        assert get_own.json()["business_id"] == str(biz_a_id)

        get_cross = await async_client.get(f"/api/v1/leads/{lead_b.id}", headers=headers_a)
        assert get_cross.status_code == 404

        get_missing = await async_client.get(f"/api/v1/leads/{uuid.uuid4()}", headers=headers_a)
        assert get_missing.status_code == 404

        get_bad_uuid = await async_client.get("/api/v1/leads/not-a-uuid", headers=headers_a)
        assert get_bad_uuid.status_code == 422
    finally:
        await _cleanup_entities(
            business_ids=[biz_a_id, biz_b_id],
            user_ids=[uuid.UUID(owner_a["id"]), uuid.UUID(owner_b["id"])],
        )


# ---------------------------------------------------------------------------
# 3. PATCH /api/v1/leads/{lead_id} Status Updates & Field Protection
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_lead_patch_status_validation_protected_fields_and_cross_tenant(async_client: AsyncClient):
    """Owner updates approved statuses cleanly; invalid status/protected fields return 422; cross-tenant returns 404."""
    owner_a, token_a, biz_a = await _create_owner_and_business(async_client, biz_name="Patch Biz A")
    owner_b, token_b, biz_b = await _create_owner_and_business(async_client, biz_name="Patch Biz B")
    biz_a_id = uuid.UUID(biz_a["id"])
    biz_b_id = uuid.UUID(biz_b["id"])

    try:
        lead_a = await _create_lead(
            business_id=biz_a_id,
            name="Zainab Noor",
            contact="+923331234567",
            need="Annual package",
            score="hot",
            status="new",
        )
        lead_b = await _create_lead(
            business_id=biz_b_id,
            name="Tenant B Lead",
            contact="+923339998877",
            need="Other",
            score="cold",
            status="new",
        )
        headers_a = {"Authorization": f"Bearer {token_a}"}

        # All 5 approved lowercase statuses succeed and never mutate protected score/business_id
        for target_status in ("contacted", "qualified", "converted", "lost", "new"):
            res = await async_client.patch(
                f"/api/v1/leads/{lead_a.id}",
                json={"status": target_status},
                headers=headers_a,
            )
            assert res.status_code == 200, res.text
            body = res.json()
            assert body["status"] == target_status
            assert body["score"] == "hot"
            assert body["business_id"] == str(biz_a_id)

        # Invalid statuses & protected field modifications rejected with 422
        for bad_payload in (
            {"status": "closed"},
            {"status": "QUALIFIED"},
            {"status": "qualified", "score": "cold"},
            {"status": "qualified", "business_id": str(biz_b_id)},
            {"status": "qualified", "conversation_id": str(uuid.uuid4())},
            {"status": "qualified", "name": "Tampered"},
            {},
        ):
            bad_res = await async_client.patch(
                f"/api/v1/leads/{lead_a.id}",
                json=bad_payload,
                headers=headers_a,
            )
            assert bad_res.status_code == 422

        # Cross-tenant PATCH rejected with 404 and leaves Business B lead untouched
        cross_res = await async_client.patch(
            f"/api/v1/leads/{lead_b.id}",
            json={"status": "converted"},
            headers=headers_a,
        )
        assert cross_res.status_code == 404

        verify_b = await async_client.get(
            f"/api/v1/leads/{lead_b.id}",
            headers={"Authorization": f"Bearer {token_b}"},
        )
        assert verify_b.status_code == 200
        assert verify_b.json()["status"] == "new"
    finally:
        await _cleanup_entities(
            business_ids=[biz_a_id, biz_b_id],
            user_ids=[uuid.UUID(owner_a["id"]), uuid.UUID(owner_b["id"])],
        )


# ---------------------------------------------------------------------------
# 4. GET /api/v1/leads/export Streaming CSV, Sanitization & Rate Limiting
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_lead_export_streams_sanitized_csv_ignoring_pagination_and_route_precedence(
    async_client: AsyncClient,
):
    """Export route precedes /{lead_id}, streams UTF-8 BOM formula-safe CSV, honors filters/sort without pagination, and handles empty exports."""
    owner_a, token_a, biz_a = await _create_owner_and_business(async_client, biz_name="Export Biz A")
    owner_b, token_b, biz_b = await _create_owner_and_business(async_client, biz_name="Export Biz B")
    biz_a_id = uuid.UUID(biz_a["id"])
    biz_b_id = uuid.UUID(biz_b["id"])

    try:
        base = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
        # Create 55 leads (> default dashboard limit=50) including formula injection and Urdu/quoted content
        async with async_session_factory() as db:
            for idx in range(55):
                ts = base + timedelta(minutes=idx)
                name = f"Lead {idx:02d}"
                contact = f"+923007{idx:06d}"
                need = "Standard demo"
                if idx == 0:
                    name = '=CMD|"/C calc"!A0'
                    contact = "  +923001234567"
                    need = "\t-1+SUM(1,1)"
                elif idx == 1:
                    name = "احمد علی"
                    contact = "ahmad@example.com"
                    need = 'Plan "Pro, Plus"\nاردو تفصیلات'
                elif idx == 2:
                    name = None
                    contact = None
                    need = "\r@HYPERLINK(\"http://evil.example\",\"click\")"

                db.add(
                    Lead(
                        business_id=biz_a_id,
                        name=name,
                        contact=contact,
                        need=need,
                        score="hot" if idx < 53 else "warm",
                        status="qualified" if idx < 53 else "new",
                        buying_signals=["@EVIL", "explicit_buy_intent"] if idx == 0 else ["clear_need"],
                        source_channel="web",
                        created_at=ts,
                        updated_at=ts,
                    )
                )
            db.add(
                Lead(
                    business_id=biz_b_id,
                    name="Cross Tenant Hidden",
                    contact="+923999999999",
                    need="Do Not Leak",
                    score="hot",
                    status="qualified",
                    source_channel="web",
                )
            )
            await db.commit()

        headers_a = {"Authorization": f"Bearer {token_a}"}

        # Verify export passes filters/sort without dashboard pagination and calls limiter with trusted UUIDs
        with patch(
            "app.api.v1.leads.enforce_lead_export_rate_limit",
            wraps=__import__("app.core.rate_limit", fromlist=["enforce_lead_export_rate_limit"]).enforce_lead_export_rate_limit,
        ) as spy_limit:
            export_res = await async_client.get(
                "/api/v1/leads/export",
                params={
                    "status": "qualified",
                    "score": "hot",
                    "sort": "created_at",
                    "order": "asc",
                    "limit": 2,
                    "offset": 10,
                    "business_id": str(biz_b_id),
                },
                headers=headers_a,
            )

        assert export_res.status_code == 200, export_res.text
        assert spy_limit.call_count == 1
        call_args, call_kwargs = spy_limit.call_args
        assert call_args == (uuid.UUID(owner_a["id"]), biz_a_id)
        assert call_kwargs == {"redis_client": None}

        assert export_res.headers["content-type"].startswith("text/csv")
        assert "charset=utf-8" in export_res.headers["content-type"].lower()
        assert export_res.headers["content-disposition"] == 'attachment; filename="leads.csv"'
        assert export_res.headers.get("cache-control") == "no-store"
        assert export_res.headers.get("x-content-type-options") == "nosniff"

        raw_bytes = export_res.content
        assert raw_bytes.startswith(b"\xef\xbb\xbf")
        rows = list(csv.reader(io.StringIO(raw_bytes.decode("utf-8-sig"), newline="")))
        assert rows[0] == list(LEAD_CSV_HEADERS)
        # All 53 matching Business A leads exported (ignoring limit=2/offset=10; excluding 2 warm/new & Biz B)
        assert len(rows) == 1 + 53
        assert all("Cross Tenant Hidden" not in row for row in rows)

        # Formula injection neutralization, Urdu & RFC 4180 quoting verified in streamed HTTP CSV
        assert rows[1][1] == '\'=CMD|"/C calc"!A0'
        assert rows[1][2] == "'  +923001234567"
        assert rows[1][3] == "'\t-1+SUM(1,1)"
        assert rows[1][6] == "'@EVIL; explicit_buy_intent"

        assert rows[2][1] == "احمد علی"
        assert rows[2][2] == "ahmad@example.com"
        assert rows[2][3] == 'Plan "Pro, Plus"\nاردو تفصیلات'

        assert rows[3][1] == ""
        assert rows[3][2] == ""
        assert rows[3][3] == '\'\r@HYPERLINK("http://evil.example","click")'

        # Empty filtered export streams valid header-only CSV
        empty_res = await async_client.get(
            "/api/v1/leads/export",
            params={"status": "lost"},
            headers=headers_a,
        )
        assert empty_res.status_code == 200
        assert empty_res.content.startswith(b"\xef\xbb\xbf")
        empty_rows = list(csv.reader(io.StringIO(empty_res.content.decode("utf-8-sig"), newline="")))
        assert empty_rows == [list(LEAD_CSV_HEADERS)]
    finally:
        await _cleanup_entities(
            business_ids=[biz_a_id, biz_b_id],
            user_ids=[uuid.UUID(owner_a["id"]), uuid.UUID(owner_b["id"])],
        )


@pytest.mark.asyncio
async def test_lead_export_rate_limit_429_and_fail_closed_503_before_streaming(
    async_client: AsyncClient,
):
    """Exceeding export limit returns 429; Redis error returns sanitized 503 without starting CSV stream."""
    owner, token, biz = await _create_owner_and_business(async_client, biz_name="Export Limit Biz")
    biz_id = uuid.UUID(biz["id"])
    headers = {"Authorization": f"Bearer {token}"}

    try:
        # 5 allowed requests (default LEAD_EXPORT_RATE_LIMIT_USER = 5)
        for _ in range(5):
            res_ok = await async_client.get("/api/v1/leads/export", headers=headers)
            assert res_ok.status_code == 200

        # 6th request -> 429 and stream generator is NOT invoked
        with patch.object(
            lead_service,
            "export_leads_csv",
            side_effect=AssertionError("CSV stream must not start when rate-limited"),
        ):
            res_429 = await async_client.get("/api/v1/leads/export", headers=headers)
        assert res_429.status_code == 429
        assert int(res_429.headers["Retry-After"]) >= 1

        # Redis failure -> fail-closed 503 with sanitized detail and stream is NOT invoked
        broken_redis = MagicMock()

        async def broken_eval(*args, **kwargs):
            raise RedisConnectionError("redis://internal-redis-secret:6379/0 unavailable")

        broken_redis.eval = broken_eval
        with patch("app.core.rate_limit.get_redis_client", return_value=broken_redis):
            with patch.object(
                lead_service,
                "export_leads_csv",
                side_effect=AssertionError("CSV stream must not start when Redis is down"),
            ):
                res_503 = await async_client.get("/api/v1/leads/export", headers=headers)

        assert res_503.status_code == 503
        assert res_503.headers.get("Retry-After") == "5"
        assert "internal-redis-secret" not in res_503.text
        assert "6379" not in res_503.text
    finally:
        await _cleanup_entities(
            business_ids=[biz_id],
            user_ids=[uuid.UUID(owner["id"])],
        )
