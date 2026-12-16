"""Comprehensive tests for Phase 17 Stage 1: Unified Input Validation & Notification Email Separation."""

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
from typing import Optional
import uuid

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from httpx import AsyncClient
import pytest
from pydantic import ValidationError
from sqlalchemy import inspect, text

from app.core.config import get_settings
from app.core.database import async_session_factory, enforce_test_database_isolation, engine
from app.core.security import hash_password
from app.core.validators import (
    are_phone_numbers_equivalent,
    normalize_filter_datetime,
    normalize_pakistani_phone,
    validate_and_normalize_email,
    validate_and_normalize_phone,
    validate_and_normalize_slug,
    validate_and_normalize_tags,
    validate_password_strength,
)
from app.models.business_member import BusinessMember, MemberRole
from app.models.conversation import Conversation
from app.models.lead import Lead
from app.models.lead_notification_outbox import LeadNotificationOutbox
from app.models.user import User
from app.providers.email import EmailDeliveryError, EmailMessage, MockEmailProvider, SMTPEmailProvider
from app.providers.messaging.base import normalize_whatsapp_recipient
from app.repositories.business_repository import business_repository
from app.schemas.appointment import AppointmentCreate
from app.schemas.conversation import ConversationFilterParams
from app.schemas.knowledge import FAQCreate
from app.services.business_service import business_service
from app.services.lead_notification_service import LeadNotificationService, LeadNotificationStatus
from tests.conftest import verify_test_user_email

settings = get_settings()


async def _register_and_login(
    async_client: AsyncClient,
    *,
    email: Optional[str] = None,
    password: str = "StrongPassword123!",
    full_name: str = "Owner User",
) -> tuple[dict, str]:
    target_email = email or f"stage1_{uuid.uuid4().hex[:8]}@example.com"
    reg = await async_client.post(
        "/api/v1/auth/register",
        json={"email": target_email, "password": password, "full_name": full_name},
    )
    assert reg.status_code == 201, reg.text
    await verify_test_user_email(target_email)
    login = await async_client.post(
        "/api/v1/auth/login",
        json={"email": target_email, "password": password},
    )
    assert login.status_code == 200, login.text
    token = login.cookies[settings.SESSION_COOKIE_NAME]
    async_client.cookies.clear()
    return reg.json()["user"], token


async def _create_owner_business(
    async_client: AsyncClient,
    *,
    name: str = "Karachi Wellness Clinic",
    email: Optional[str] = None,
) -> tuple[dict, str, uuid.UUID]:
    user, token = await _register_and_login(async_client, email=email)
    res = await async_client.post(
        "/api/v1/businesses",
        json={"name": name, "slug": f"clinic-{uuid.uuid4().hex[:8]}"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res.status_code == 201, res.text
    return user, token, uuid.UUID(res.json()["id"])


async def _cleanup_businesses(*business_ids: uuid.UUID) -> None:
    if not business_ids:
        return
    async with async_session_factory() as db:
        for bid in business_ids:
            await db.execute(text("DELETE FROM businesses WHERE id = :bid"), {"bid": bid})
        await db.commit()


# ============================================================================
# 1. Centralized Validators: Email, Password, Pakistani Phone, Bounds
# ============================================================================


@pytest.mark.parametrize(
    ("raw_phone", "expected"),
    [
        ("+923001234567", "+923001234567"),
        (" +92 300 1234567 ", "+923001234567"),
        ("+92 (321) 987-6543", "+923219876543"),
        ("03001234567", "+923001234567"),
        ("0300-1234567", "+923001234567"),
        ("(0333) 123-4567", "+923331234567"),
        ("923451234567", "+923451234567"),
        ("0092 312 1234567", "+923121234567"),
        ("۰۳۰۰-۱۲۳۴۵۶۷", "+923001234567"),
        ("٠٣٠٠١٢٣٤٥٦٧", "+923001234567"),
    ],
)
def test_pakistani_phone_normalization_positive_and_unicode(raw_phone: str, expected: str):
    res = normalize_pakistani_phone(raw_phone)
    assert res.is_valid is True, f"{raw_phone} rejected: {res.reason}"
    assert res.normalized_phone == expected


@pytest.mark.parametrize(
    "bad_phone",
    [
        "",
        "   ",
        "02112345678",  # Karachi landline (10 national digits)
        "021-12345678",
        "+922112345678",
        "042-35761234",  # Lahore landline
        "051-1234567",  # Islamabad landline (9 national digits)
        "+92511234567",
        "04001234567",  # invalid non-3 mobile prefix
        "+924001234567",
        "01001234567",
        "00921001234567",
        "0300123456",  # 9 national digits (too short)
        "+92300123456",
        "030012345678",  # 11 national digits (too long)
        "+9230012345678",
        "+9203001234567",  # extra leading zero after +92
        "+14155552671",  # non-Pakistani international
        "3001234567",  # ambiguous bare local without 0 or country prefix
        "00000000000",  # single repeated digit
        "+92-300-123+45",
        "0300(1234567",
        "0300123\x004567",
    ],
)
def test_pakistani_phone_normalization_rejects_invalid(bad_phone: str):
    res = normalize_pakistani_phone(bad_phone)
    assert res.is_valid is False
    assert res.normalized_phone is None


def test_whatsapp_international_e164_preserved_and_legacy_phone_equivalence():
    intl = validate_and_normalize_phone("+1 (415) 555-2671", require_pakistani=False)
    assert intl.is_valid is True
    assert intl.normalized_phone == "+14155552671"

    pk = validate_and_normalize_phone("0300-1234567", require_pakistani=False)
    assert pk.is_valid is True
    assert pk.normalized_phone == "+923001234567"

    # Inbound/outbound WhatsApp E.164 normalization remains international-capable
    assert normalize_whatsapp_recipient("+1 650 555 0000") == "16505550000"
    assert normalize_whatsapp_recipient("+44 7911 123456") == "447911123456"
    assert normalize_whatsapp_recipient("+92 300 1234567") == "923001234567"

    assert are_phone_numbers_equivalent("03001234567", "+923001234567") is True
    assert are_phone_numbers_equivalent("03001234567", "+923009999999") is False


def test_password_complexity_boundaries_and_classes():
    assert validate_password_strength("Aa1!aaaa") is None  # min 8
    assert validate_password_strength("Aa1!" + ("a" * 124)) is None  # max 128

    for bad_pw in [
        "",
        "        ",
        "Aa1!aaa",  # 7 chars
        "Aa1!" + ("a" * 125),  # 129 chars
        "aa1!aaaa",  # missing uppercase
        "AA1!AAAA",  # missing lowercase
        "Aa!aaaaa",  # missing digit
        "Aa1aaaaa",  # missing special char
        " Aa1!aaaa",  # leading space
        "Aa1!aaaa ",  # trailing space
        "Aa1!\nbbb",  # control char
    ]:
        assert validate_password_strength(bad_pw) is not None, f"Should fail: {bad_pw!r}"


def test_email_validation_bounds_whitespace_and_normalization():
    ok = validate_and_normalize_email("  Owner.Alerts+Tag@Clinic.PK  ")
    assert ok.is_valid is True
    assert ok.normalized_email == "owner.alerts+tag@clinic.pk"

    local_64 = "a" * 64
    domain_189 = f"{'b' * 63}.{'c' * 63}.{'d' * 57}.com"
    exact_254 = f"{local_64}@{domain_189}"
    assert len(exact_254) == 254
    assert validate_and_normalize_email(exact_254).is_valid is True

    too_long = f"x{exact_254}"
    assert len(too_long) == 255
    assert validate_and_normalize_email(too_long).is_valid is False

    for bad in [
        "",
        "   ",
        "user name@example.com",
        "user@domain",
        "user@domain..com",
        ".user@example.com",
        "user.@example.com",
        "bad\r\n@example.com",
    ]:
        assert validate_and_normalize_email(bad).is_valid is False


def test_misc_schema_consistency_rules():
    # Naive filter datetime normalizes to UTC
    naive = datetime(2026, 12, 16, 10, 0)
    assert normalize_filter_datetime(naive).tzinfo == timezone.utc
    filt = ConversationFilterParams(
        date_from=datetime(2026, 12, 16, 8, 0),
        date_to=datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc),
    )
    assert filt.date_from.tzinfo == timezone.utc

    # Slug lowercase normalization
    assert validate_and_normalize_slug("  Acme-Dental  ") == "acme-dental"

    # Tags deduplication & limits
    assert validate_and_normalize_tags(["Hours", "hours", " Pricing "]) == ["Hours", "Pricing"]
    with pytest.raises(ValidationError):
        FAQCreate(answer="Yes", tags=[f"t{i}" for i in range(21)])
    with pytest.raises(ValidationError):
        FAQCreate(answer="Yes", tags=["x" * 51])

    # AppointmentCreate enforces duration <= 1440 and Pakistani phone normalization
    appt = AppointmentCreate(
        customer_name="Bilal Khan",
        customer_phone="0300-1234567",
        scheduled_at=datetime.now(timezone.utc) + timedelta(days=1),
        duration_minutes=1440,
    )
    assert appt.customer_phone == "+923001234567"
    with pytest.raises(ValidationError):
        AppointmentCreate(
            customer_name="Bilal Khan",
            customer_phone="+923001234567",
            scheduled_at=datetime.now(timezone.utc) + timedelta(days=1),
            duration_minutes=1441,
        )
    with pytest.raises(ValidationError):
        AppointmentCreate(
            customer_name="Bilal Khan",
            customer_phone="+14155552671",
            scheduled_at=datetime.now(timezone.utc) + timedelta(days=1),
        )


@pytest.mark.asyncio
async def test_smtp_provider_rejects_malformed_and_crlf_addresses():
    provider = SMTPEmailProvider(
        host="smtp.example.com",
        port=587,
        from_email="  Alerts@Example.COM ",
    )
    assert provider.from_email == "alerts@example.com"
    with pytest.raises(EmailDeliveryError):
        await provider.send(
            EmailMessage(
                recipient="bad\r\n@example.com",
                subject="Test",
                html_body="<p>Hi</p>",
                text_body="Hi",
            )
        )


# ============================================================================
# 2. Existing Account Login Compatibility vs New Password Policy
# ============================================================================


@pytest.mark.asyncio
async def test_existing_user_with_legacy_password_can_still_login(async_client: AsyncClient):
    legacy_email = f"legacy_{uuid.uuid4().hex[:8]}@example.com"
    legacy_password = "legacyuser1"  # no uppercase or special char

    # New registration with weak password must be rejected cleanly
    bad_reg = await async_client.post(
        "/api/v1/auth/register",
        json={"email": legacy_email, "password": legacy_password},
    )
    assert bad_reg.status_code == 422

    # Pre-existing account persisted prior to Stage 1 policy
    async with async_session_factory() as db:
        user = User(
            email=legacy_email,
            password_hash=hash_password(legacy_password),
            full_name="Legacy Owner",
            is_active=True,
            is_verified=True,
        )
        db.add(user)
        await db.commit()
        user_id = user.id

    try:
        login_res = await async_client.post(
            "/api/v1/auth/login",
            json={"email": f"  {legacy_email.upper()}  ", "password": legacy_password},
        )
        assert login_res.status_code == 200
        assert login_res.json()["user"]["email"] == legacy_email
        async_client.cookies.clear()
    finally:
        async with async_session_factory() as db:
            await db.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": user_id})
            await db.commit()


# ============================================================================
# 3. Migration 0019 Upgrade & Downgrade Preserves Existing Businesses
# ============================================================================


@pytest.mark.asyncio
async def test_alembic_0019_notification_email_upgrade_and_downgrade():
    enforce_test_database_isolation(get_settings().async_database_url)
    backend_dir = Path(__file__).resolve().parents[1]
    alembic_cfg = Config(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))

    script = ScriptDirectory.from_config(alembic_cfg)
    assert script.get_current_head() in (
        "0019_notification_email",
        "0020_notifications_system",
        "0021_auth_verify_and_reset",
    )

    await engine.dispose()
    await asyncio.to_thread(command.upgrade, alembic_cfg, "head")
    await engine.dispose()

    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db,
            name="Pre-Downgrade Business",
            slug=f"mig19-{uuid.uuid4().hex[:8]}",
        )
        await db.commit()
        biz_id = biz.id

    try:
        await engine.dispose()
        await asyncio.to_thread(command.downgrade, alembic_cfg, "0018_analytics_snapshots")
        async with engine.connect() as conn:
            cols_down = await conn.run_sync(
                lambda sc: {c["name"] for c in inspect(sc).get_columns("businesses")}
            )
            assert "notification_email" not in cols_down
            assert "notification_email_verified" not in cols_down
            row = (
                await conn.execute(
                    text("SELECT name FROM businesses WHERE id = :bid"), {"bid": biz_id}
                )
            ).scalar_one_or_none()
            assert row == "Pre-Downgrade Business"
    finally:
        await asyncio.to_thread(command.upgrade, alembic_cfg, "head")
        await engine.dispose()

    async with engine.connect() as conn:
        cols_up = await conn.run_sync(
            lambda sc: {c["name"] for c in inspect(sc).get_columns("businesses")}
        )
        assert {
            "notification_email",
            "notification_email_verified",
            "notification_email_verified_at",
            "notification_email_verification_token_hash",
            "notification_email_verification_expires_at",
        }.issubset(cols_up)

    await _cleanup_businesses(biz_id)


# ============================================================================
# 4. Integration Email Separation, Verification Flow, & Lead Notification Gating
# ============================================================================


@pytest.mark.asyncio
async def test_notification_email_separation_verification_gating_and_tenant_isolation(
    async_client: AsyncClient,
    monkeypatch,
):
    owner_a_email = f"owner_a_{uuid.uuid4().hex[:8]}@example.com"
    owner_b_email = f"owner_b_{uuid.uuid4().hex[:8]}@example.com"
    user_a, token_a, biz_a_id = await _create_owner_business(
        async_client, name="Clinic A", email=owner_a_email
    )
    user_b, token_b, biz_b_id = await _create_owner_business(
        async_client, name="Clinic B", email=owner_b_email
    )

    mock_provider = MockEmailProvider()
    import importlib
    bs_mod = importlib.import_module("app.services.business_service")
    monkeypatch.setattr(bs_mod, "get_email_provider", lambda: mock_provider)

    # Create a non-owner member in Business A to test 403 authorization
    member_user, member_token = await _register_and_login(async_client)
    async with async_session_factory() as db:
        db.add(
            BusinessMember(
                business_id=biz_a_id,
                user_id=uuid.UUID(member_user["id"]),
                role=MemberRole.MEMBER.value,
            )
        )
        # Also set an independent Google Calendar account email to verify 3-way separation
        await db.execute(
            text(
                "UPDATE businesses SET google_calendar_account_email = 'gcal-ops@gmail.com' "
                "WHERE id = :bid"
            ),
            {"bid": biz_a_id},
        )
        await db.commit()

    try:
        # 1) Non-owner cannot view or mutate notification settings
        m_get = await async_client.get(
            "/api/v1/businesses/current/notification-settings",
            headers={"Authorization": f"Bearer {member_token}"},
        )
        assert m_get.status_code == 403

        # 2) Initial default suggests login email and keeps Google Calendar separate
        init_res = await async_client.get(
            "/api/v1/businesses/current/notification-settings",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert init_res.status_code == 200
        init_data = init_res.json()
        assert init_data["suggested_login_email"] == owner_a_email
        assert init_data["notification_email"] is None
        assert init_data["effective_recipient_email"] == owner_a_email
        assert init_data["delivery_enabled"] is True
        assert init_data["verification_required"] is False
        assert init_data["google_calendar_account_email"] == "gcal-ops@gmail.com"

        # 3) Setting alternative notification_email pauses delivery until verified, without changing login or GCal
        alt_email = "  Alerts.Desk@ClinicA.PK  "
        patch_alt = await async_client.patch(
            "/api/v1/businesses/current/notification-settings",
            json={"notification_email": alt_email},
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert patch_alt.status_code == 200
        alt_data = patch_alt.json()
        assert alt_data["notification_email"] == "alerts.desk@clinica.pk"
        assert alt_data["notification_email_verified"] is False
        assert alt_data["delivery_enabled"] is False
        assert alt_data["verification_required"] is True
        assert alt_data["effective_recipient_email"] is None
        assert alt_data["suggested_login_email"] == owner_a_email
        assert alt_data["google_calendar_account_email"] == "gcal-ops@gmail.com"

        # Verify DB User.email and google_calendar_account_email untouched
        me_res = await async_client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert me_res.json()["email"] == owner_a_email

        # 4) Unverified alternative email blocks automated lead email delivery
        async with async_session_factory() as db:
            conv = Conversation(
                business_id=biz_a_id,
                channel="web",
                status="active",
                language="en",
            )
            db.add(conv)
            await db.flush()
            lead1 = Lead(
                business_id=biz_a_id,
                conversation_id=conv.id,
                name="Sara Khan",
                contact="+923001112233",
                need="Cleaning",
                score="hot",
                status="new",
                source_channel="web",
            )
            db.add(lead1)
            await db.flush()
            outbox1 = LeadNotificationOutbox(
                lead_id=lead1.id,
                business_id=biz_a_id,
                status="pending",
            )
            db.add(outbox1)
            await db.commit()
            lead1_id = lead1.id

        notif_svc = LeadNotificationService(email_provider=mock_provider)
        res_unverified = await notif_svc.notify_lead(lead1_id)
        assert res_unverified.status == LeadNotificationStatus.NOTIFICATION_EMAIL_UNVERIFIED
        assert len(mock_provider.sent_messages) == 0

        # 5) Owner sends verification email -> raw token stays secret from API response
        send_res = await async_client.post(
            "/api/v1/businesses/current/notification-email/send-verification",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert send_res.status_code == 200
        assert send_res.json()["recipient_email"] == "alerts.desk@clinica.pk"
        assert len(mock_provider.sent_messages) == 1
        sent_msg = mock_provider.sent_messages[-1]
        assert sent_msg.recipient == "alerts.desk@clinica.pk"
        match = re.search(r"notification_verify_token=([A-Za-z0-9_-]+)", sent_msg.text_body)
        assert match is not None
        raw_verify_token = match.group(1)
        assert raw_verify_token not in send_res.text

        # Cross-tenant owner B cannot verify Clinic A's token
        cross_verify = await async_client.post(
            "/api/v1/businesses/current/notification-email/verify",
            json={"token": raw_verify_token},
            headers={"Authorization": f"Bearer {token_b}"},
        )
        assert cross_verify.status_code == 422

        # Wrong token rejected with 400
        wrong_verify = await async_client.post(
            "/api/v1/businesses/current/notification-email/verify",
            json={"token": "wrong_token_value_12345678"},
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert wrong_verify.status_code == 400

        # Valid token verifies Clinic A's alternative notification email
        ok_verify = await async_client.post(
            "/api/v1/businesses/current/notification-email/verify",
            json={"token": raw_verify_token},
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert ok_verify.status_code == 200
        vdata = ok_verify.json()
        assert vdata["notification_email"] == "alerts.desk@clinica.pk"
        assert vdata["notification_email_verified"] is True
        assert vdata["delivery_enabled"] is True
        assert vdata["effective_recipient_email"] == "alerts.desk@clinica.pk"

        # 6) New hot lead now delivers strictly to verified alternative notification_email
        async with async_session_factory() as db:
            conv2 = Conversation(
                business_id=biz_a_id,
                channel="web",
                status="active",
                language="en",
            )
            db.add(conv2)
            await db.flush()
            lead2 = Lead(
                business_id=biz_a_id,
                conversation_id=conv2.id,
                name="Omar Tariq",
                contact="omar@example.com",
                need="Consultation",
                score="hot",
                status="new",
                source_channel="web",
            )
            db.add(lead2)
            await db.flush()
            outbox2 = LeadNotificationOutbox(
                lead_id=lead2.id,
                business_id=biz_a_id,
                status="pending",
            )
            db.add(outbox2)
            await db.commit()
            lead2_id = lead2.id

        res_verified = await notif_svc.notify_lead(lead2_id)
        assert res_verified.status == LeadNotificationStatus.SENT
        assert mock_provider.sent_messages[-1].recipient == "alerts.desk@clinica.pk"

        # 7) PATCH /api/v1/businesses/current clears notification_email back to owner login email
        clear_res = await async_client.patch(
            "/api/v1/businesses/current",
            json={"notification_email": ""},
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert clear_res.status_code == 200
        assert clear_res.json()["notification_email"] is None

        # Setting directly to own login email marks verified immediately without verification step
        own_res = await async_client.patch(
            "/api/v1/businesses/current/notification-settings",
            json={"notification_email": owner_a_email.upper()},
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert own_res.status_code == 200
        assert own_res.json()["notification_email"] == owner_a_email
        assert own_res.json()["notification_email_verified"] is True
        assert own_res.json()["delivery_enabled"] is True

        # Ensure unused helper function didn't leave business_service warnings
        assert business_service is not None
    finally:
        await _cleanup_businesses(biz_a_id, biz_b_id)
        async with async_session_factory() as db:
            for uid in (user_a["id"], user_b["id"], member_user["id"]):
                await db.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": uuid.UUID(uid)})
            await db.commit()
