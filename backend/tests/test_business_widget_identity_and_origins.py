"""Automated tests for Phase 7A.1: Public Widget Identity & Origin Management.

Covers:
1. Migration consistency & backfill verification (0011_public_widget_identity).
2. Business widget identity generation, database uniqueness, check constraints, rotation, and transactional rollback.
3. Allowed origins validation (HTTPS, dev localhost, production HTTP rejection, malformed/wildcard/null rejection,
   duplicate normalization, max 20 limit, empty list deny-by-default).
4. Owner-only API authorization, tenant isolation, and secret non-exposure on:
   - GET /api/v1/businesses/current/widget
   - PUT /api/v1/businesses/current/widget
   - PATCH /api/v1/businesses/current/widget
   - POST /api/v1/businesses/current/widget/rotate
"""

import importlib.util
import os
import uuid
from typing import Tuple

from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest
from fastapi import HTTPException
from httpx import AsyncClient
from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.core.widget_auth import MAX_ALLOWED_ORIGINS, validate_allowed_origins
from app.models import Base
from app.models.business import Business
from app.models.business_member import BusinessMember, MemberRole
from app.models.user import User
from app.repositories import business_repository
from app.schemas.business import BusinessWidgetOriginsUpdate
from app.services.business_service import business_service
from tests.conftest import verify_test_user_email

settings = get_settings()


async def create_authenticated_user(
    async_client: AsyncClient, name: str = "Test User"
) -> Tuple[dict, str]:
    """Registers, logs in, and returns (user_data, session_token)."""
    email = f"widget_usr_{uuid.uuid4().hex[:8]}@example.com"
    password = "StrongPassword123!"

    reg_res = await async_client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "full_name": name},
    )
    assert reg_res.status_code == 201
    user_data = reg_res.json()["user"]
    await verify_test_user_email(email)

    login_res = await async_client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login_res.status_code == 200
    session_token = login_res.cookies[settings.SESSION_COOKIE_NAME]
    async_client.cookies.clear()

    return user_data, session_token


async def create_owner_with_business(
    async_client: AsyncClient, name: str = "Widget Biz"
) -> Tuple[dict, str, dict]:
    """Creates an authenticated user and onboards a new business as owner."""
    user, token = await create_authenticated_user(async_client, name="Owner User")
    biz_res = await async_client.post(
        "/api/v1/businesses",
        json={"name": f"{name} {uuid.uuid4().hex[:6]}"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert biz_res.status_code == 201
    return user, token, biz_res.json()


async def attach_user_to_business(
    business_id: uuid.UUID, user_id: uuid.UUID, role: str
) -> None:
    """Attaches a user with a specified membership role directly in the test DB."""
    async with async_session_factory() as db:
        db.add(
            BusinessMember(
                business_id=business_id,
                user_id=user_id,
                role=role,
            )
        )
        await db.commit()


# ============================================================================
# 1. Migration 0011 Consistency & Backfill Verification
# ============================================================================

def test_migration_0011_chain_and_definition():
    """Verifies migration 0011 links cleanly to 0010, includes backfill SQL, and matches ORM model."""
    backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    ini_path = os.path.join(backend_dir, "alembic.ini")
    script_loc = os.path.join(backend_dir, "alembic")

    alembic_cfg = Config(ini_path)
    alembic_cfg.set_main_option("script_location", script_loc)
    script = ScriptDirectory.from_config(alembic_cfg)

    rev_0011 = script.get_revision("0011_public_widget_identity")
    assert rev_0011 is not None
    assert rev_0011.down_revision == "0010_agent_config_schema"
    assert script.get_current_head() in (
        "0011_public_widget_identity",
        "0012_leads_table",
        "0013_lead_notification_outbox",
        "0014_appointments_table",
        "0015_google_calendar_fields",
        "0016_whatsapp_foundation",
        "0017_whatsapp_delivery_states",
        "0018_analytics_snapshots",
        "0019_notification_email",
        "0020_notifications_system",
        "0021_auth_verify_and_reset",
    )

    mig_path = os.path.join(backend_dir, "alembic", "versions", "0011_public_widget_identity.py")
    spec = importlib.util.spec_from_file_location("migration_0011", mig_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert callable(mod.upgrade)
    assert callable(mod.downgrade)

    with open(mig_path, "r", encoding="utf-8") as f:
        content = f.read()

    assert "public_widget_id" in content
    assert "UPDATE businesses" in content
    assert "SET public_widget_id = gen_random_uuid()" in content
    assert "WHERE public_widget_id IS NULL" in content
    assert "ix_businesses_public_widget_id" in content
    assert "widget_token_version" in content
    assert "check_businesses_widget_token_version_positive" in content
    assert "widget_token_version >= 1" in content

    biz_table = Base.metadata.tables["businesses"]
    assert "public_widget_id" in biz_table.c
    assert "widget_token_version" in biz_table.c
    assert biz_table.c["public_widget_id"].nullable is False
    assert biz_table.c["widget_token_version"].nullable is False


@pytest.mark.asyncio
async def test_existing_businesses_backfill_and_server_defaults():
    """Verifies existing businesses have valid public_widget_id and server defaults apply to raw SQL inserts."""
    async with async_session_factory() as db:
        # Simulate pre-existing / raw SQL business insertion relying purely on DB server defaults
        slug = f"raw-sql-biz-{uuid.uuid4().hex[:8]}"
        res = await db.execute(
            text(
                """
                INSERT INTO businesses (name, slug)
                VALUES (:name, :slug)
                RETURNING id, public_widget_id, widget_token_version, allowed_origins
                """
            ),
            {"name": "Legacy Backfill Biz", "slug": slug},
        )
        row = res.mappings().one()
        assert isinstance(row["public_widget_id"], uuid.UUID)
        assert row["widget_token_version"] == 1
        assert row["allowed_origins"] == []

        # Simulate backfill query behavior on nullable rows (verifying SQL statement validity)
        await db.execute(
            text("UPDATE businesses SET public_widget_id = gen_random_uuid() WHERE public_widget_id IS NULL")
        )
        await db.rollback()


# ============================================================================
# 2. Business Widget Identity & Rotation Tests
# ============================================================================

@pytest.mark.asyncio
async def test_new_business_gets_unique_public_widget_id_and_version_1():
    """Verifies newly created businesses receive unique public_widget_id and widget_token_version == 1."""
    async with async_session_factory() as db:
        biz1 = await business_repository.create_business(
            db, name="Alpha Shop", slug=f"alpha-{uuid.uuid4().hex[:8]}"
        )
        biz2 = await business_repository.create_business(
            db, name="Beta Shop", slug=f"beta-{uuid.uuid4().hex[:8]}"
        )
        await db.flush()

        assert isinstance(biz1.public_widget_id, uuid.UUID)
        assert isinstance(biz2.public_widget_id, uuid.UUID)
        assert biz1.public_widget_id != biz2.public_widget_id
        assert biz1.widget_token_version == 1
        assert biz2.widget_token_version == 1
        assert biz1.allowed_origins == []
        await db.rollback()


@pytest.mark.asyncio
async def test_public_widget_id_uniqueness_and_positive_version_constraint():
    """Verifies DB enforces uniqueness on public_widget_id and widget_token_version >= 1."""
    async with async_session_factory() as db:
        shared_widget_id = uuid.uuid4()
        biz1 = Business(
            name="Unique One",
            slug=f"uniq1-{uuid.uuid4().hex[:8]}",
            public_widget_id=shared_widget_id,
        )
        db.add(biz1)
        await db.flush()

        # Duplicate public_widget_id must fail IntegrityError
        biz2 = Business(
            name="Unique Two",
            slug=f"uniq2-{uuid.uuid4().hex[:8]}",
            public_widget_id=shared_widget_id,
        )
        db.add(biz2)
        with pytest.raises(IntegrityError):
            await db.flush()
        await db.rollback()

    async with async_session_factory() as db:
        # Non-positive widget_token_version must fail CheckConstraint
        bad_biz = Business(
            name="Invalid Version Biz",
            slug=f"badver-{uuid.uuid4().hex[:8]}",
            widget_token_version=0,
        )
        db.add(bad_biz)
        with pytest.raises(IntegrityError):
            await db.flush()
        await db.rollback()


@pytest.mark.asyncio
async def test_rotate_public_widget_id_increments_version_and_is_transactional():
    """Verifies rotation changes public_widget_id, increments version, and rolls back atomically on error."""
    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db, name="Rotate Corp", slug=f"rotate-{uuid.uuid4().hex[:8]}"
        )
        await db.commit()
        biz_id = biz.id
        original_widget_id = biz.public_widget_id
        assert biz.widget_token_version == 1

    # Commit rotation 1 -> version 2
    async with async_session_factory() as db:
        rotated = await business_service.rotate_public_widget_id(db, business_id=biz_id)
        await db.commit()
        second_widget_id = rotated.public_widget_id
        assert second_widget_id != original_widget_id
        assert rotated.widget_token_version == 2

        # Old public_widget_id no longer resolves; new one resolves
        assert await business_repository.get_by_public_widget_id(db, original_widget_id) is None
        found = await business_repository.get_by_public_widget_id(db, second_widget_id)
        assert found is not None and found.id == biz_id

    # Simulate transaction failure AFTER rotation -> neither identifier nor version must change
    async with async_session_factory() as db:
        try:
            rotated_uncommitted = await business_service.rotate_public_widget_id(db, business_id=biz_id)
            assert rotated_uncommitted.public_widget_id != second_widget_id
            assert rotated_uncommitted.widget_token_version == 3
            raise RuntimeError("Simulated mid-transaction failure")
        except RuntimeError:
            await db.rollback()

    async with async_session_factory() as db:
        persisted = await business_repository.get_by_id(db, biz_id)
        assert persisted is not None
        assert persisted.public_widget_id == second_widget_id
        assert persisted.widget_token_version == 2


# ============================================================================
# 3. Allowed Origins Validation Unit & Schema Tests
# ============================================================================

def test_validate_allowed_origins_valid_https_and_dev_localhost():
    """Verifies HTTPS origins and development localhost HTTP origins normalize cleanly."""
    origins = validate_allowed_origins(
        [
            "HTTPS://Shop.Example.com/",
            "https://portal.example.com:8443/",
            "https://example.com:443",
            "http://localhost:3000/",
            "http://127.0.0.1:5173",
            "http://[::1]:3000",
        ],
        environment="development",
    )
    assert origins == [
        "https://shop.example.com",
        "https://portal.example.com:8443",
        "https://example.com",
        "http://localhost:3000",
        "http://127.0.0.1:5173",
        "http://[::1]:3000",
    ]


def test_validate_allowed_origins_duplicate_normalization_and_empty_list():
    """Verifies deduplication after normalization and valid empty-list deny-by-default behavior."""
    deduped = validate_allowed_origins(
        [
            "https://example.com",
            "HTTPS://EXAMPLE.COM/",
            "https://example.com:443",
            "http://localhost:3000/",
            "http://LOCALHOST:3000",
        ],
        environment="development",
    )
    assert deduped == ["https://example.com", "http://localhost:3000"]

    empty = validate_allowed_origins([])
    assert empty == []
    biz = Business(name="Empty Origins Biz", slug=f"empty-{uuid.uuid4().hex[:8]}", allowed_origins=empty)
    assert biz.is_origin_allowed("https://example.com") is False


@pytest.mark.parametrize(
    "bad_origin",
    [
        "",
        "   ",
        "*",
        "null",
        "NULL",
        "https://*.example.com",
        "ftp://example.com",
        "javascript:alert(1)",
        "file:///etc/passwd",
        "data:text/html,<script>",
        "https://example.com/chat",
        "https://example.com?foo=bar",
        "https://example.com?",
        "https://example.com#section",
        "https://example.com#",
        "https://user:pass@example.com",
        "https://example .com",
        "not-a-url",
        "http://insecure.example.com",  # non-localhost plain HTTP rejected
    ],
)
def test_validate_allowed_origins_rejects_unsafe_and_malformed(bad_origin: str):
    """Verifies malformed origins, wildcards, null, paths, queries, fragments, and unsafe schemes fail."""
    with pytest.raises(ValueError):
        validate_allowed_origins([bad_origin], environment="development")

    with pytest.raises(ValidationError):
        BusinessWidgetOriginsUpdate(allowed_origins=[bad_origin])


def test_validate_allowed_origins_rejects_http_localhost_in_production():
    """Verifies plain HTTP localhost origins are rejected in production environment."""
    with pytest.raises(ValueError, match="production"):
        validate_allowed_origins(["http://localhost:3000"], environment="production")

    # HTTPS still allowed in production
    assert validate_allowed_origins(["https://app.example.com"], environment="production") == [
        "https://app.example.com"
    ]


def test_validate_allowed_origins_max_limit_enforced():
    """Verifies up to 20 unique origins are accepted and 21 origins are rejected."""
    twenty = [f"https://site{i}.example.com" for i in range(MAX_ALLOWED_ORIGINS)]
    assert len(validate_allowed_origins(twenty)) == 20

    twenty_one = [f"https://site{i}.example.com" for i in range(MAX_ALLOWED_ORIGINS + 1)]
    with pytest.raises(ValueError, match="20"):
        validate_allowed_origins(twenty_one)

    with pytest.raises(ValidationError):
        BusinessWidgetOriginsUpdate(allowed_origins=twenty_one)


# ============================================================================
# 4. API Endpoint Persistence, Authorization & Tenant Isolation Tests
# ============================================================================

@pytest.mark.asyncio
async def test_owner_can_view_update_and_rotate_widget_settings(async_client: AsyncClient):
    """Verifies owner can retrieve widget settings, update allowed_origins via PUT/PATCH, and rotate ID."""
    _, owner_token, biz = await create_owner_with_business(async_client, "Owner Widget Biz")
    headers = {"Authorization": f"Bearer {owner_token}"}

    # 1. GET initial settings
    get_res = await async_client.get("/api/v1/businesses/current/widget", headers=headers)
    assert get_res.status_code == 200
    initial_data = get_res.json()
    assert initial_data["business_id"] == biz["id"]
    initial_public_id = uuid.UUID(initial_data["public_widget_id"])
    assert initial_data["widget_token_version"] == 1
    assert initial_data["allowed_origins"] == []

    # 2. PUT normalized origins (with duplicates & uppercase)
    put_res = await async_client.put(
        "/api/v1/businesses/current/widget",
        headers=headers,
        json={
            "allowed_origins": [
                "HTTPS://Shop.Acme.PK/",
                "https://shop.acme.pk:443",
                "http://localhost:3000/",
            ]
        },
    )
    assert put_res.status_code == 200
    put_data = put_res.json()
    assert put_data["allowed_origins"] == [
        "https://shop.acme.pk",
        "http://localhost:3000",
    ]
    assert put_data["public_widget_id"] == str(initial_public_id)
    assert put_data["widget_token_version"] == 1

    # 3. Verify persistence via subsequent GET
    get_after_put = await async_client.get("/api/v1/businesses/current/widget", headers=headers)
    assert get_after_put.status_code == 200
    assert get_after_put.json()["allowed_origins"] == [
        "https://shop.acme.pk",
        "http://localhost:3000",
    ]

    # 4. PATCH back to empty list (deny-by-default)
    patch_res = await async_client.patch(
        "/api/v1/businesses/current/widget",
        headers=headers,
        json={"allowed_origins": []},
    )
    assert patch_res.status_code == 200
    assert patch_res.json()["allowed_origins"] == []

    # 5. Rotate public_widget_id
    rotate_res = await async_client.post("/api/v1/businesses/current/widget/rotate", headers=headers)
    assert rotate_res.status_code == 200
    rotate_data = rotate_res.json()
    assert rotate_data["business_id"] == biz["id"]
    rotated_id = uuid.UUID(rotate_data["public_widget_id"])
    assert rotated_id != initial_public_id
    assert rotate_data["widget_token_version"] == 2

    # Ensure zero secrets leaked in any response
    for body in (initial_data, put_data, patch_res.json(), rotate_data):
        serialized = str(body).lower()
        assert "widget_token_secret" not in serialized
        assert "secret" not in serialized


@pytest.mark.asyncio
async def test_invalid_origins_and_client_tampering_rejected_422(async_client: AsyncClient):
    """Verifies malformed origins, >20 origins, and injected business_id/version fields return 422."""
    _, owner_token, _ = await create_owner_with_business(async_client, "Validation Biz")
    headers = {"Authorization": f"Bearer {owner_token}"}

    # Wildcard rejected
    res_wild = await async_client.put(
        "/api/v1/businesses/current/widget",
        headers=headers,
        json={"allowed_origins": ["*"]},
    )
    assert res_wild.status_code == 422

    # >20 origins rejected
    res_max = await async_client.put(
        "/api/v1/businesses/current/widget",
        headers=headers,
        json={"allowed_origins": [f"https://s{i}.example.com" for i in range(21)]},
    )
    assert res_max.status_code == 422

    # Injected business_id or widget_token_version rejected
    res_tamper = await async_client.patch(
        "/api/v1/businesses/current/widget",
        headers=headers,
        json={
            "allowed_origins": ["https://valid.example.com"],
            "business_id": str(uuid.uuid4()),
        },
    )
    assert res_tamper.status_code == 422

    res_rotate_tamper = await async_client.post(
        "/api/v1/businesses/current/widget/rotate",
        headers=headers,
        json={"business_id": str(uuid.uuid4())},
    )
    assert res_rotate_tamper.status_code == 422


@pytest.mark.asyncio
async def test_unauthenticated_and_non_owner_member_access_denied(async_client: AsyncClient):
    """Verifies 401 for unauthenticated callers and 403 for non-owner members/admins."""
    # Unauthenticated -> 401
    assert (await async_client.get("/api/v1/businesses/current/widget")).status_code == 401
    assert (
        await async_client.put("/api/v1/businesses/current/widget", json={"allowed_origins": []})
    ).status_code == 401
    assert (
        await async_client.patch("/api/v1/businesses/current/widget", json={"allowed_origins": []})
    ).status_code == 401
    assert (await async_client.post("/api/v1/businesses/current/widget/rotate")).status_code == 401

    # User without any business -> 404
    _, no_biz_token = await create_authenticated_user(async_client, name="No Biz User")
    assert (
        await async_client.get(
            "/api/v1/businesses/current/widget",
            headers={"Authorization": f"Bearer {no_biz_token}"},
        )
    ).status_code == 404

    # Non-owner member and admin -> 403
    _, _, biz = await create_owner_with_business(async_client, "Strict Owner Biz")
    biz_id = uuid.UUID(biz["id"])

    member_user, member_token = await create_authenticated_user(async_client, name="Staff Member")
    await attach_user_to_business(biz_id, uuid.UUID(member_user["id"]), MemberRole.MEMBER.value)

    admin_user, admin_token = await create_authenticated_user(async_client, name="Admin Member")
    await attach_user_to_business(biz_id, uuid.UUID(admin_user["id"]), MemberRole.ADMIN.value)

    for role_token in (member_token, admin_token):
        h = {"Authorization": f"Bearer {role_token}"}
        assert (await async_client.get("/api/v1/businesses/current/widget", headers=h)).status_code == 403
        assert (
            await async_client.put(
                "/api/v1/businesses/current/widget",
                headers=h,
                json={"allowed_origins": ["https://sneaky.example.com"]},
            )
        ).status_code == 403
        assert (
            await async_client.patch(
                "/api/v1/businesses/current/widget",
                headers=h,
                json={"allowed_origins": ["https://sneaky.example.com"]},
            )
        ).status_code == 403
        assert (
            await async_client.post("/api/v1/businesses/current/widget/rotate", headers=h)
        ).status_code == 403


@pytest.mark.asyncio
async def test_cross_tenant_isolation_between_business_owners(async_client: AsyncClient):
    """Verifies Owner B cannot view, update, or rotate Owner A's widget identity or origins."""
    _, token_a, biz_a = await create_owner_with_business(async_client, "Tenant Alpha")
    _, token_b, biz_b = await create_owner_with_business(async_client, "Tenant Beta")

    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}

    await async_client.put(
        "/api/v1/businesses/current/widget",
        headers=headers_a,
        json={"allowed_origins": ["https://alpha.example.com"]},
    )

    # Owner B updates & rotates -> affects ONLY Business B
    await async_client.put(
        "/api/v1/businesses/current/widget",
        headers=headers_b,
        json={"allowed_origins": ["https://beta.example.com"]},
    )
    rot_b = await async_client.post("/api/v1/businesses/current/widget/rotate", headers=headers_b)
    assert rot_b.status_code == 200
    assert rot_b.json()["business_id"] == biz_b["id"]
    assert rot_b.json()["widget_token_version"] == 2

    # Owner A's origins and version remain completely untouched
    res_a = await async_client.get("/api/v1/businesses/current/widget", headers=headers_a)
    assert res_a.status_code == 200
    assert res_a.json()["business_id"] == biz_a["id"]
    assert res_a.json()["allowed_origins"] == ["https://alpha.example.com"]
    assert res_a.json()["widget_token_version"] == 1
