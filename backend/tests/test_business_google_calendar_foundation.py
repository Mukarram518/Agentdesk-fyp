"""Focused migration, model, and repository tests for Phase 10 Step 2."""

import asyncio
import base64
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import uuid

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from pydantic import SecretStr
import pytest
from sqlalchemy import inspect, select, text

from app.core.config import get_settings
from app.core.database import async_session_factory, enforce_test_database_isolation, engine
from app.core.encryption import (
    CURRENT_KEY_VERSION,
    EncryptionConfigurationError,
    EncryptionOperationError,
)
from app.models import Appointment, AppointmentStatus, Business
from app.repositories import business_repository
from app.schemas.business import (
    BusinessBookingSettingsResponse,
    BusinessResponse,
    BusinessWidgetSettingsResponse,
)


def _new_test_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")


@pytest.mark.asyncio
async def test_alembic_0015_google_calendar_migration_upgrade_downgrade_preserves_data():
    """Verify migration 0015 cleanly adds/drops nullable Calendar columns without losing data."""
    enforce_test_database_isolation(get_settings().async_database_url)

    backend_dir = Path(__file__).resolve().parents[1]
    alembic_cfg = Config(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))

    script = ScriptDirectory.from_config(alembic_cfg)
    assert script.get_current_head() in (
        "0015_google_calendar_fields",
        "0016_whatsapp_foundation",
        "0017_whatsapp_delivery_states",
        "0018_analytics_snapshots",
        "0019_notification_email",
        "0020_notifications_system",
        "0021_auth_verify_and_reset",
    )
    rev = script.get_revision("0015_google_calendar_fields")
    assert rev is not None
    assert rev.down_revision == "0014_appointments_table"

    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db,
            name="Pre-Migration Clinic",
            slug=f"pre-mig-{uuid.uuid4().hex[:8]}",
        )
        appt = Appointment(
            business_id=biz.id,
            customer_name="Existing Customer",
            customer_phone="+923001112233",
            scheduled_at=datetime.now(timezone.utc) + timedelta(days=2),
            duration_minutes=30,
            status=AppointmentStatus.CONFIRMED.value,
        )
        db.add(appt)
        await db.commit()
        biz_id = biz.id
        appt_id = appt.id

    def _inspect_businesses(sync_conn):
        inspector = inspect(sync_conn)
        return {col["name"]: col for col in inspector.get_columns("businesses")}

    await engine.dispose()
    try:
        await asyncio.to_thread(
            command.downgrade, alembic_cfg, "0014_appointments_table"
        )
        async with engine.connect() as conn:
            cols_down = await conn.run_sync(_inspect_businesses)
            rev_row = await conn.execute(
                text("SELECT version_num FROM alembic_version LIMIT 1")
            )
            assert rev_row.scalar_one() == "0014_appointments_table"
            biz_exists = (
                await conn.execute(
                    text("SELECT name FROM businesses WHERE id = :id"),
                    {"id": biz_id},
                )
            ).scalar_one_or_none()
            appt_exists = (
                await conn.execute(
                    text("SELECT customer_name FROM appointments WHERE id = :id"),
                    {"id": appt_id},
                )
            ).scalar_one_or_none()

        assert "google_calendar_id" not in cols_down
        assert "google_calendar_account_email" not in cols_down
        assert "google_refresh_token" not in cols_down
        assert biz_exists == "Pre-Migration Clinic"
        assert appt_exists == "Existing Customer"
    finally:
        await asyncio.to_thread(command.upgrade, alembic_cfg, "head")
        await engine.dispose()

    async with engine.connect() as conn:
        cols_up = await conn.run_sync(_inspect_businesses)
        rev_row = await conn.execute(
            text("SELECT version_num FROM alembic_version LIMIT 1")
        )
        assert rev_row.scalar_one() == script.get_current_head()

        cal_row = (
            await conn.execute(
                text(
                    """
                    SELECT google_calendar_id, google_calendar_account_email, google_refresh_token
                    FROM businesses
                    WHERE id = :id
                    """
                ),
                {"id": biz_id},
            )
        ).one()
        appt_after = (
            await conn.execute(
                text("SELECT status FROM appointments WHERE id = :id"),
                {"id": appt_id},
            )
        ).scalar_one_or_none()

    for col_name in (
        "google_calendar_id",
        "google_calendar_account_email",
        "google_refresh_token",
    ):
        assert col_name in cols_up
        assert cols_up[col_name]["nullable"] is True

    assert cal_row == (None, None, None)
    assert appt_after == AppointmentStatus.CONFIRMED.value


@pytest.mark.asyncio
async def test_business_defaults_and_schemas_never_expose_refresh_token(monkeypatch):
    """Existing Business behavior, defaults, repr, and API schemas remain safe and non-leaking."""
    test_key = _new_test_key()
    monkeypatch.setattr(get_settings(), "ENCRYPTION_KEY", SecretStr(test_key))
    secret_token = "1//0gSensitiveRefreshTokenDoNotExpose"

    async with async_session_factory() as db:
        business = await business_repository.create_business(
            db,
            name="Safe Schema Clinic",
            slug=f"safe-schema-{uuid.uuid4().hex[:8]}",
        )
        assert business.google_calendar_id is None
        assert business.google_calendar_account_email is None
        assert business.google_refresh_token is None

        await business_repository.save_google_calendar_integration(
            db,
            business_id=business.id,
            google_calendar_id="primary",
            google_calendar_account_email="Doctor@Example.COM",
            refresh_token=secret_token,
        )
        await db.commit()
        await db.refresh(business)

        encrypted_col = business.google_refresh_token
        assert encrypted_col is not None
        assert secret_token not in encrypted_col

        biz_resp = BusinessResponse.from_orm_business(business, role="owner").model_dump_json()
        widget_resp = BusinessWidgetSettingsResponse.from_orm_business(business).model_dump_json()
        booking_resp = BusinessBookingSettingsResponse.from_orm_business(business).model_dump_json()

        for payload in (biz_resp, widget_resp, booking_resp, repr(business)):
            assert "google_refresh_token" not in payload
            assert secret_token not in payload
            assert encrypted_col not in payload


@pytest.mark.asyncio
async def test_repository_save_retrieve_update_clear_and_tenant_binding(monkeypatch):
    """Test encrypted persistence, retrieval, partial updates, tenant AAD binding, and clearing."""
    test_key = _new_test_key()
    monkeypatch.setattr(get_settings(), "ENCRYPTION_KEY", SecretStr(test_key))

    plaintext_a = "1//0gRefreshTokenBusinessA"
    rotated_a = "1//0gRotatedRefreshTokenBusinessA"
    plaintext_b = "1//0gRefreshTokenBusinessB"

    async with async_session_factory() as db:
        biz_a = await business_repository.create_business(
            db,
            name="Business Alpha",
            slug=f"alpha-{uuid.uuid4().hex[:8]}",
        )
        biz_b = await business_repository.create_business(
            db,
            name="Business Beta",
            slug=f"beta-{uuid.uuid4().hex[:8]}",
        )
        appt_a = Appointment(
            business_id=biz_a.id,
            customer_name="Ali Raza",
            customer_phone="+923009876543",
            scheduled_at=datetime.now(timezone.utc) + timedelta(days=3),
            duration_minutes=45,
            status=AppointmentStatus.CONFIRMED.value,
        )
        db.add(appt_a)
        await db.flush()
        biz_a_id = biz_a.id
        biz_b_id = biz_b.id
        appt_a_id = appt_a.id

        saved_a = await business_repository.save_google_calendar_integration(
            db,
            business_id=biz_a_id,
            google_calendar_id="  primary  ",
            google_calendar_account_email="  Owner.Alpha@Gmail.COM ",
            refresh_token=plaintext_a,
        )
        assert saved_a is not None
        assert saved_a.google_calendar_id == "primary"
        assert saved_a.google_calendar_account_email == "owner.alpha@gmail.com"
        assert saved_a.google_refresh_token is not None
        assert saved_a.google_refresh_token.startswith(f"{CURRENT_KEY_VERSION}:")
        assert plaintext_a not in saved_a.google_refresh_token

        await business_repository.save_google_calendar_integration(
            db,
            business_id=biz_b_id,
            google_calendar_id="work@group.calendar.google.com",
            google_calendar_account_email="owner.beta@gmail.com",
            refresh_token=plaintext_b,
        )
        await db.commit()

        raw_db_token = (
            await db.execute(
                text("SELECT google_refresh_token FROM businesses WHERE id = :id"),
                {"id": biz_a_id},
            )
        ).scalar_one()
        assert raw_db_token.startswith(f"{CURRENT_KEY_VERSION}:")
        assert plaintext_a not in raw_db_token

        # Retrieve decrypted integration for Business A
        retrieved_a = await business_repository.get_google_calendar_integration(
            db, business_id=biz_a_id
        )
        assert retrieved_a is not None
        assert retrieved_a.business_id == biz_a_id
        assert retrieved_a.google_calendar_id == "primary"
        assert retrieved_a.google_calendar_account_email == "owner.alpha@gmail.com"
        assert retrieved_a.google_refresh_token == plaintext_a
        assert retrieved_a.has_refresh_token is True
        assert plaintext_a not in repr(retrieved_a)

        # Metadata-only retrieval must not return plaintext refresh token
        meta_a = await business_repository.get_google_calendar_integration(
            db, business_id=biz_a_id, include_refresh_token=False
        )
        assert meta_a is not None
        assert meta_a.google_calendar_id == "primary"
        assert meta_a.google_refresh_token is None
        assert meta_a.has_refresh_token is True

        # Partial update: select a different calendar ID without touching email or token
        updated_cal = await business_repository.update_google_calendar_integration(
            db,
            business_id=biz_a_id,
            google_calendar_id="clinic-bookings@group.calendar.google.com",
        )
        assert updated_cal is not None
        assert updated_cal.google_calendar_id == "clinic-bookings@group.calendar.google.com"
        assert updated_cal.google_calendar_account_email == "owner.alpha@gmail.com"
        assert updated_cal.google_refresh_token == raw_db_token

        # Rotate refresh token only -> new ciphertext, decrypts to new plaintext
        await business_repository.update_google_calendar_integration(
            db,
            business_id=biz_a_id,
            refresh_token=rotated_a,
        )
        await db.commit()

        rotated_db_token = (
            await db.execute(
                text("SELECT google_refresh_token FROM businesses WHERE id = :id"),
                {"id": biz_a_id},
            )
        ).scalar_one()
        assert rotated_db_token != raw_db_token
        assert rotated_a not in rotated_db_token

        retrieved_rotated = await business_repository.get_google_calendar_integration(
            db, business_id=biz_a_id
        )
        assert retrieved_rotated is not None
        assert retrieved_rotated.google_refresh_token == rotated_a
        assert retrieved_rotated.google_calendar_id == "clinic-bookings@group.calendar.google.com"

        # Tenant isolation / AAD binding: Business A ciphertext cannot decrypt under Business B
        await db.execute(
            text("UPDATE businesses SET google_refresh_token = :tok WHERE id = :id"),
            {"tok": rotated_db_token, "id": biz_b_id},
        )
        await db.flush()
        with pytest.raises(EncryptionOperationError):
            await business_repository.get_google_calendar_integration(
                db, business_id=biz_b_id
            )

        # Restore Business B valid token before testing clear
        await business_repository.save_google_calendar_integration(
            db,
            business_id=biz_b_id,
            google_calendar_id="work@group.calendar.google.com",
            google_calendar_account_email="owner.beta@gmail.com",
            refresh_token=plaintext_b,
        )
        await db.commit()

        # Clear Business A integration data; business & appointments & Business B stay intact
        cleared_a = await business_repository.clear_google_calendar_integration(
            db, business_id=biz_a_id
        )
        await db.commit()

        assert cleared_a is not None
        assert cleared_a.google_calendar_id is None
        assert cleared_a.google_calendar_account_email is None
        assert cleared_a.google_refresh_token is None
        assert cleared_a.name == "Business Alpha"

        cleared_view = await business_repository.get_google_calendar_integration(
            db, business_id=biz_a_id
        )
        assert cleared_view is not None
        assert cleared_view.google_calendar_id is None
        assert cleared_view.google_calendar_account_email is None
        assert cleared_view.google_refresh_token is None
        assert cleared_view.has_refresh_token is False

        # Existing Appointment for Business A and Calendar data for Business B preserved
        appt_check = (
            await db.execute(select(Appointment).where(Appointment.id == appt_a_id))
        ).scalar_one()
        assert appt_check.status == AppointmentStatus.CONFIRMED.value

        biz_b_view = await business_repository.get_google_calendar_integration(
            db, business_id=biz_b_id
        )
        assert biz_b_view is not None
        assert biz_b_view.google_refresh_token == plaintext_b


@pytest.mark.asyncio
async def test_repository_fail_closed_without_encryption_key_and_rejects_blank_token(monkeypatch):
    """Repository fails closed without ENCRYPTION_KEY and rejects blank refresh tokens."""
    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db,
            name="Fail Closed Clinic",
            slug=f"fail-closed-{uuid.uuid4().hex[:8]}",
        )
        await db.commit()

        monkeypatch.setattr(get_settings(), "ENCRYPTION_KEY", None)
        with pytest.raises(EncryptionConfigurationError):
            await business_repository.save_google_calendar_integration(
                db,
                business_id=biz.id,
                google_calendar_id="primary",
                google_calendar_account_email="owner@example.com",
                refresh_token="1//0gToken",
            )

        with pytest.raises(ValueError):
            await business_repository.save_google_calendar_integration(
                db,
                business_id=biz.id,
                google_calendar_id="primary",
                google_calendar_account_email="owner@example.com",
                refresh_token="   ",
            )

        with pytest.raises(ValueError):
            await business_repository.update_google_calendar_integration(
                db,
                business_id=biz.id,
                refresh_token="   ",
            )

        missing = await business_repository.get_google_calendar_integration(
            db, business_id=uuid.uuid4()
        )
        assert missing is None
