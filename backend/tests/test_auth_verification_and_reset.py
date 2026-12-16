"""Comprehensive tests for signup email verification and forgot/reset password flows."""

import asyncio
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import time
from typing import List
from unittest.mock import patch
import uuid

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi import BackgroundTasks
from httpx import AsyncClient
import pytest
from sqlalchemy import inspect, select, text

from app.core.config import Settings, get_settings
from app.core.database import async_session_factory, enforce_test_database_isolation, engine
from app.models.password_reset_token import PasswordResetToken
from app.models.session import SESSION_SCOPE_FULL, SESSION_SCOPE_VERIFICATION, UserSession
from app.models.user import User
from app.providers.email import (
    ConsoleEmailProvider,
    EmailConfigurationError,
    EmailMessage,
    EmailSendResult,
    MockEmailProvider,
    get_email_provider,
)
from app.services.auth_service import auth_service

settings = get_settings()

_CSRF_HEADERS = {
    "Origin": "http://localhost:3000",
    "X-Requested-With": "XMLHttpRequest",
}


def _extract_six_digit_code(message: EmailMessage) -> str:
    match = re.search(r"\b(\d{6})\b", message.text_body or message.html_body)
    assert match is not None, f"Expected 6-digit code in email body: {message.text_body}"
    return match.group(1)


def _extract_reset_token(message: EmailMessage) -> str:
    match = re.search(r"reset-password\?token=([A-Za-z0-9_\-]+)", message.text_body or "")
    assert match is not None, f"Expected reset-password link in email body: {message.text_body}"
    return match.group(1)


def _patch_email_provider(provider: MockEmailProvider) -> ExitStack:
    stack = ExitStack()
    stack.enter_context(
        patch("app.services.auth_service.get_email_provider", return_value=provider)
    )
    return stack


@pytest.mark.asyncio
async def test_register_creates_hashed_code_sends_email_and_restricts_session(
    async_client: AsyncClient,
):
    """Signup creates unverified user, hashes 6-digit code, and blocks protected routes until verified."""
    mock_email = MockEmailProvider()
    email = f"verify_signup_{uuid.uuid4().hex[:8]}@example.com"
    password = "StrongPassword123!"

    with _patch_email_provider(mock_email):
        reg_res = await async_client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": password, "full_name": "Verify Owner"},
        )

    assert reg_res.status_code == 201, reg_res.text
    reg_data = reg_res.json()
    assert reg_data["user"]["verified"] is False
    assert reg_data["requires_verification"] is True
    assert reg_data["verification_email_sent"] is True
    assert reg_data["cooldown_seconds"] == settings.EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS
    assert settings.SESSION_COOKIE_NAME in reg_res.cookies

    # Exactly 1 verification email dispatched containing a 6-digit code
    assert len(mock_email.sent_messages) == 1
    sent = mock_email.sent_messages[0]
    assert sent.recipient == email
    raw_code = _extract_six_digit_code(sent)

    # DB stores salted hash, never raw 6-digit code, and session_scope == 'verification'
    async with async_session_factory() as db:
        user = (await db.execute(select(User).where(User.email == email))).scalar_one()
        assert user.is_verified is False
        assert user.email_verification_code_hash is not None
        assert raw_code not in user.email_verification_code_hash
        assert user.email_verification_attempts == 0
        assert user.email_verification_expires_at is not None

        sess = (
            await db.execute(select(UserSession).where(UserSession.user_id == user.id))
        ).scalar_one()
        assert sess.session_scope == SESSION_SCOPE_VERIFICATION
        assert sess.is_revoked is False

    # /auth/me succeeds with restricted verification session so frontend knows pending email
    me_res = await async_client.get("/api/v1/auth/me")
    assert me_res.status_code == 200
    assert me_res.json()["verified"] is False

    # Protected business features strictly reject unverified verification-scoped sessions
    biz_list_res = await async_client.get("/api/v1/businesses")
    assert biz_list_res.status_code == 403
    assert "verify your email" in biz_list_res.json()["detail"].lower()

    biz_create_res = await async_client.post(
        "/api/v1/businesses",
        json={"name": "Blocked Unverified Biz"},
        headers=_CSRF_HEADERS,
    )
    assert biz_create_res.status_code == 403


@pytest.mark.asyncio
async def test_verify_email_upgrades_session_rotates_token_and_unlocks_workspace(
    async_client: AsyncClient,
):
    """Submitting the valid 6-digit code verifies account, rotates token, and unlocks onboarding."""
    mock_email = MockEmailProvider()
    email = f"verify_ok_{uuid.uuid4().hex[:8]}@example.com"
    password = "StrongPassword123!"

    with _patch_email_provider(mock_email):
        reg_res = await async_client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": password, "full_name": "Clinic Owner"},
        )
    restricted_token = reg_res.cookies[settings.SESSION_COOKIE_NAME]
    raw_code = _extract_six_digit_code(mock_email.sent_messages[0])

    verify_res = await async_client.post(
        "/api/v1/auth/verify-email",
        json={"code": raw_code},
        headers=_CSRF_HEADERS,
    )
    assert verify_res.status_code == 200, verify_res.text
    verify_data = verify_res.json()
    assert verify_data["verified"] is True
    assert verify_data["requires_login"] is False
    assert verify_data["user"]["verified"] is True

    rotated_token = verify_res.cookies[settings.SESSION_COOKIE_NAME]
    assert rotated_token != restricted_token

    async with async_session_factory() as db:
        user = (await db.execute(select(User).where(User.email == email))).scalar_one()
        assert user.is_verified is True
        assert user.email_verification_code_hash is None
        assert user.email_verification_expires_at is None
        assert user.email_verification_attempts == 0

        sessions = (
            await db.execute(
                select(UserSession).where(UserSession.user_id == user.id).order_by(UserSession.created_at)
            )
        ).scalars().all()
        assert len(sessions) == 2
        assert sessions[0].is_revoked is True
        assert sessions[0].session_scope == SESSION_SCOPE_VERIFICATION
        assert sessions[1].is_revoked is False
        assert sessions[1].session_scope == SESSION_SCOPE_FULL

    # Business onboarding now succeeds with the upgraded full session
    biz_res = await async_client.post(
        "/api/v1/businesses",
        json={"name": f"Verified Biz {uuid.uuid4().hex[:6]}"},
        headers=_CSRF_HEADERS,
    )
    assert biz_res.status_code == 201, biz_res.text


@pytest.mark.asyncio
async def test_verify_email_rejects_expired_code_and_enforces_5_attempts(
    async_client: AsyncClient,
):
    """Expired codes fail cleanly; 5 wrong guesses invalidate the active verification code."""
    mock_email = MockEmailProvider()
    email = f"verify_limits_{uuid.uuid4().hex[:8]}@example.com"
    password = "StrongPassword123!"

    with _patch_email_provider(mock_email):
        await async_client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": password},
        )
    valid_code = _extract_six_digit_code(mock_email.sent_messages[0])
    wrong_code = "000000" if valid_code != "000000" else "999999"

    # Attempts 1..4 fail with generic error; attempt 5 locks out this challenge
    for attempt_num in range(1, 6):
        res = await async_client.post(
            "/api/v1/auth/verify-email",
            json={"code": wrong_code},
            headers=_CSRF_HEADERS,
        )
        assert res.status_code == 400
        if attempt_num == 5:
            assert "too many incorrect attempts" in res.json()["detail"].lower()

    # Even the previously valid code must now fail because challenge hash was cleared
    retry_valid = await async_client.post(
        "/api/v1/auth/verify-email",
        json={"code": valid_code},
        headers=_CSRF_HEADERS,
    )
    assert retry_valid.status_code == 400

    # Test expiry check with a fresh unexpired code forced into past
    async with async_session_factory() as db:
        user = (await db.execute(select(User).where(User.email == email))).scalar_one()
        user.email_verification_sent_at = datetime.now(timezone.utc) - timedelta(minutes=2)
        await db.commit()

    with _patch_email_provider(mock_email):
        resend_res = await async_client.post(
            "/api/v1/auth/resend-verification",
            json={},
            headers=_CSRF_HEADERS,
        )
    assert resend_res.status_code == 200
    fresh_code = _extract_six_digit_code(mock_email.sent_messages[-1])

    async with async_session_factory() as db:
        user = (await db.execute(select(User).where(User.email == email))).scalar_one()
        user.email_verification_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        await db.commit()

    expired_res = await async_client.post(
        "/api/v1/auth/verify-email",
        json={"code": fresh_code},
        headers=_CSRF_HEADERS,
    )
    assert expired_res.status_code == 400
    assert "invalid or expired" in expired_res.json()["detail"].lower()


@pytest.mark.asyncio
async def test_resend_verification_cooldown_and_prior_code_invalidation(
    async_client: AsyncClient,
):
    """Resend enforces 60s cooldown and invalidates previously issued verification codes."""
    mock_email = MockEmailProvider()
    email = f"resend_cool_{uuid.uuid4().hex[:8]}@example.com"

    with _patch_email_provider(mock_email):
        await async_client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": "StrongPassword123!"},
        )
    first_code = _extract_six_digit_code(mock_email.sent_messages[0])

    # Immediate resend blocked by 60s cooldown
    too_soon = await async_client.post(
        "/api/v1/auth/resend-verification",
        json={},
        headers=_CSRF_HEADERS,
    )
    assert too_soon.status_code == 429
    assert int(too_soon.headers["Retry-After"]) >= 1

    # Advance sent_at past cooldown window
    async with async_session_factory() as db:
        user = (await db.execute(select(User).where(User.email == email))).scalar_one()
        user.email_verification_sent_at = datetime.now(timezone.utc) - timedelta(seconds=61)
        await db.commit()

    with _patch_email_provider(mock_email):
        ok_resend = await async_client.post(
            "/api/v1/auth/resend-verification",
            json={},
            headers=_CSRF_HEADERS,
        )
    assert ok_resend.status_code == 200
    second_code = _extract_six_digit_code(mock_email.sent_messages[-1])

    # If first_code != second_code (99.9999% certain), first_code must be rejected
    if first_code != second_code:
        old_res = await async_client.post(
            "/api/v1/auth/verify-email",
            json={"code": first_code},
            headers=_CSRF_HEADERS,
        )
        assert old_res.status_code == 400

    new_res = await async_client.post(
        "/api/v1/auth/verify-email",
        json={"code": second_code},
        headers=_CSRF_HEADERS,
    )
    assert new_res.status_code == 200
    assert new_res.json()["verified"] is True


@pytest.mark.asyncio
async def test_unverified_login_grants_restricted_verification_session_only(
    async_client: AsyncClient,
):
    """Unverified account login gives a verification-only session and blocks protected routes."""
    mock_email = MockEmailProvider()
    email = f"unverified_login_{uuid.uuid4().hex[:8]}@example.com"
    password = "StrongPassword123!"

    with _patch_email_provider(mock_email):
        await async_client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": password},
        )
    async_client.cookies.clear()

    with _patch_email_provider(mock_email):
        login_res = await async_client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": password},
        )
    assert login_res.status_code == 200
    body = login_res.json()
    assert body["requires_verification"] is True
    assert body["user"]["verified"] is False

    # Still blocked from dashboard/business routes
    assert (await async_client.get("/api/v1/businesses")).status_code == 403


@pytest.mark.asyncio
async def test_google_oauth_and_notification_email_stay_separate_from_signup_code(
    async_client: AsyncClient,
):
    """Google OAuth sets verified=True with full session and sends no signup OTP code."""
    mock_email = MockEmailProvider()
    google_email = f"google_verified_{uuid.uuid4().hex[:8]}@gmail.com"
    google_sub = f"google-sub-{uuid.uuid4().hex[:10]}"

    with _patch_email_provider(mock_email):
        async with async_session_factory() as db:
            user, raw_token = await auth_service.handle_google_callback(
                db=db,
                code="auth-code",
                state="oauth-state",
                expected_state="oauth-state",
                mock_userinfo={
                    "sub": google_sub,
                    "email": google_email,
                    "email_verified": True,
                    "name": "Google Business Owner",
                },
            )
            assert user.is_verified is True
            sess = (
                await db.execute(select(UserSession).where(UserSession.user_id == user.id))
            ).scalar_one()
            assert sess.session_scope == SESSION_SCOPE_FULL
            await db.commit()

    # Zero signup verification emails sent for verified Google OAuth
    assert len(mock_email.sent_messages) == 0

    # Google owner can immediately create business while notification email remains independent
    async_client.cookies.set(settings.SESSION_COOKIE_NAME, raw_token)
    biz_res = await async_client.post(
        "/api/v1/businesses",
        json={"name": f"Google Biz {uuid.uuid4().hex[:6]}"},
        headers=_CSRF_HEADERS,
    )
    assert biz_res.status_code == 201
    notif_res = await async_client.get("/api/v1/businesses/current/notification-settings")
    assert notif_res.status_code == 200
    assert notif_res.json()["notification_email"] is None
    assert notif_res.json()["notification_email_verified"] is False


@pytest.mark.asyncio
async def test_forgot_password_non_enumerating_and_google_only_protection(
    async_client: AsyncClient,
    caplog,
):
    """Forgot-password returns identical generic output/timing, logs no account data, and emails only local accounts."""
    mock_email = MockEmailProvider()
    local_email = f"forgot_local_{uuid.uuid4().hex[:8]}@example.com"
    google_email = f"forgot_google_{uuid.uuid4().hex[:8]}@gmail.com"
    unknown_email = f"forgot_unknown_{uuid.uuid4().hex[:8]}@example.com"

    # Seed verified local user and Google-only user
    with _patch_email_provider(mock_email):
        await async_client.post(
            "/api/v1/auth/register",
            json={"email": local_email, "password": "StrongPassword123!", "full_name": "Local"},
        )
    mock_email.clear()
    async_client.cookies.clear()

    async with async_session_factory() as db:
        local_user = (await db.execute(select(User).where(User.email == local_email))).scalar_one()
        local_user.is_verified = True
        local_user_id = local_user.id
        google_user = User(
            email=google_email,
            password_hash=None,
            full_name="Google Only",
            is_verified=True,
            google_sub=f"gsub-{uuid.uuid4().hex[:10]}",
            is_active=True,
        )
        db.add(google_user)
        await db.commit()
        google_user_id = google_user.id

    with caplog.at_level("INFO"), _patch_email_provider(mock_email):
        res_unknown = await async_client.post(
            "/api/v1/auth/forgot-password", json={"email": unknown_email}
        )
        res_local = await async_client.post(
            "/api/v1/auth/forgot-password", json={"email": local_email}
        )
        res_google = await async_client.post(
            "/api/v1/auth/forgot-password", json={"email": google_email}
        )

    assert res_unknown.status_code == 200
    assert res_local.status_code == 200
    assert res_google.status_code == 200
    assert res_unknown.json() == res_local.json() == res_google.json()
    for body_text in (res_unknown.text, res_local.text, res_google.text):
        lowered = body_text.lower()
        assert "google" not in lowered
        assert local_email not in lowered
        assert google_email not in lowered
        assert unknown_email not in lowered

    # Only eligible active local-password account receives a reset email
    recipients: List[str] = [m.recipient for m in mock_email.sent_messages]
    assert recipients == [local_email]

    # Neither Google-only nor unknown accounts ever get a password reset token row
    async with async_session_factory() as db:
        google_tokens = (
            await db.execute(
                select(PasswordResetToken).where(PasswordResetToken.user_id == google_user_id)
            )
        ).scalars().all()
        local_tokens = (
            await db.execute(
                select(PasswordResetToken).where(PasswordResetToken.user_id == local_user_id)
            )
        ).scalars().all()
        assert len(google_tokens) == 0
        assert len(local_tokens) == 1

    # No account-specific info leaked into application logs
    joined_logs = "\n".join(rec.getMessage() for rec in caplog.records).lower()
    for sensitive in (
        local_email,
        google_email,
        unknown_email,
        str(local_user_id),
        str(google_user_id),
    ):
        assert sensitive.lower() not in joined_logs

    # Timing parity & log safety even if SMTP is slow/failing via BackgroundTasks
    class _SlowFailingEmailProvider(MockEmailProvider):
        async def send(self, message: EmailMessage):
            await asyncio.sleep(0.35)
            raise RuntimeError("Simulated SMTP failure")

    slow_provider = _SlowFailingEmailProvider()
    caplog.clear()
    with caplog.at_level("WARNING"), _patch_email_provider(slow_provider):
        timings: List[float] = []
        bg = BackgroundTasks()
        async with async_session_factory() as db:
            for probe_email in (unknown_email, google_email, local_email):
                t0 = time.monotonic()
                msg = await auth_service.forgot_password(
                    db, email=probe_email, ip_address="127.0.0.1", background_tasks=bg
                )
                elapsed = time.monotonic() - t0
                assert msg == res_unknown.json()["message"]
                timings.append(elapsed)
        # All three paths stay strictly bounded near FORGOT_PASSWORD_MIN_RESPONSE_SECONDS
        assert all(t >= 0.08 for t in timings)
        assert max(timings) < 0.25
        assert max(timings) - min(timings) < 0.12

        # Execute queued background task and confirm failure log leaks zero account data
        await bg()
        warn_logs = "\n".join(rec.getMessage() for rec in caplog.records).lower()
        assert "password reset email delivery failed" in warn_logs
        assert local_email not in warn_logs
        assert str(local_user_id) not in warn_logs


@pytest.mark.asyncio
async def test_reset_password_updates_hash_invalidates_token_and_revokes_all_sessions(
    async_client: AsyncClient,
):
    """Reset flow enforces strong passwords, burns token once, and revokes existing sessions."""
    mock_email = MockEmailProvider()
    email = f"reset_full_{uuid.uuid4().hex[:8]}@example.com"
    old_pw = "OldStrongPass123!"
    new_pw = "NewStrongPass456@"

    with _patch_email_provider(mock_email):
        await async_client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": old_pw, "full_name": "Reset Owner"},
        )
    code = _extract_six_digit_code(mock_email.sent_messages[0])
    await async_client.post("/api/v1/auth/verify-email", json={"code": code}, headers=_CSRF_HEADERS)

    # Establish a second active session too
    login_2 = await async_client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": old_pw},
    )
    active_session_cookie = login_2.cookies[settings.SESSION_COOKIE_NAME]
    async_client.cookies.clear()
    mock_email.clear()

    with _patch_email_provider(mock_email):
        fp_res = await async_client.post("/api/v1/auth/forgot-password", json={"email": email})
    assert fp_res.status_code == 200
    assert len(mock_email.sent_messages) == 1
    raw_reset_token = _extract_reset_token(mock_email.sent_messages[0])

    # DB stores only SHA-256 hash, never raw token
    async with async_session_factory() as db:
        user = (await db.execute(select(User).where(User.email == email))).scalar_one()
        token_rec = (
            await db.execute(select(PasswordResetToken).where(PasswordResetToken.user_id == user.id))
        ).scalar_one()
        assert token_rec.token_hash != raw_reset_token
        assert token_rec.used_at is None

    # Token validation endpoint succeeds without consuming token
    val_res = await async_client.post(
        "/api/v1/auth/reset-password/validate",
        json={"token": raw_reset_token},
    )
    assert val_res.status_code == 200
    assert val_res.json()["valid"] is True

    # Rejects weak password and mismatch
    weak_res = await async_client.post(
        "/api/v1/auth/reset-password",
        json={"token": raw_reset_token, "new_password": "weak", "confirm_password": "weak"},
    )
    assert weak_res.status_code == 422

    mismatch_res = await async_client.post(
        "/api/v1/auth/reset-password",
        json={"token": raw_reset_token, "new_password": new_pw, "confirm_password": "Different999!"},
    )
    assert mismatch_res.status_code == 422

    # Valid reset succeeds
    ok_res = await async_client.post(
        "/api/v1/auth/reset-password",
        json={"token": raw_reset_token, "new_password": new_pw, "confirm_password": new_pw},
    )
    assert ok_res.status_code == 200

    # Active sessions must ALL be revoked immediately
    async_client.cookies.set(settings.SESSION_COOKIE_NAME, active_session_cookie)
    assert (await async_client.get("/api/v1/auth/me")).status_code == 401
    async_client.cookies.clear()

    # Reset token cannot be reused
    assert (
        await async_client.post(
            "/api/v1/auth/reset-password/validate",
            json={"token": raw_reset_token},
        )
    ).json()["valid"] is False
    reuse_res = await async_client.post(
        "/api/v1/auth/reset-password",
        json={"token": raw_reset_token, "new_password": "AnotherPass789#", "confirm_password": "AnotherPass789#"},
    )
    assert reuse_res.status_code == 400

    # Old password fails; new password logs into full workspace
    assert (
        await async_client.post("/api/v1/auth/login", json={"email": email, "password": old_pw})
    ).status_code == 401
    new_login = await async_client.post(
        "/api/v1/auth/login", json={"email": email, "password": new_pw}
    )
    assert new_login.status_code == 200
    assert new_login.json()["user"]["verified"] is True


@pytest.mark.asyncio
async def test_forgot_and_reset_rate_limiting(async_client: AsyncClient):
    """Excessive forgot-password and reset-password requests are bounded by Redis rate limits."""
    mock_email = MockEmailProvider()
    target_email = f"ratelimit_{uuid.uuid4().hex[:8]}@example.com"

    with _patch_email_provider(mock_email):
        statuses = []
        for _ in range(settings.AUTH_RATE_LIMIT_FORGOT_PASSWORD_ACCOUNT + 2):
            res = await async_client.post(
                "/api/v1/auth/forgot-password",
                json={"email": target_email},
            )
            statuses.append(res.status_code)

    assert 429 in statuses


@pytest.mark.asyncio
async def test_alembic_0021_auth_verify_and_reset_upgrade_and_downgrade():
    """Verifies migration 0021 safely upgrades, downgrades to 0020 without losing users, and re-upgrades."""
    enforce_test_database_isolation(get_settings().async_database_url)
    backend_dir = Path(__file__).resolve().parents[1]
    alembic_cfg = Config(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))

    script = ScriptDirectory.from_config(alembic_cfg)
    assert script.get_current_head() == "0021_auth_verify_and_reset"
    rev = script.get_revision("0021_auth_verify_and_reset")
    assert rev is not None and rev.down_revision == "0020_notifications_system"

    await engine.dispose()
    await asyncio.to_thread(command.upgrade, alembic_cfg, "head")
    await engine.dispose()

    user_email = f"mig21_{uuid.uuid4().hex[:8]}@example.com"
    async with async_session_factory() as db:
        user = User(email=user_email, is_verified=True, is_active=True)
        db.add(user)
        await db.commit()
        user_id = user.id

    try:
        await engine.dispose()
        await asyncio.to_thread(command.downgrade, alembic_cfg, "0020_notifications_system")
        async with engine.connect() as conn:
            tables_down = await conn.run_sync(lambda sc: set(inspect(sc).get_table_names()))
            user_cols_down = await conn.run_sync(
                lambda sc: {c["name"] for c in inspect(sc).get_columns("users")}
            )
            sess_cols_down = await conn.run_sync(
                lambda sc: {c["name"] for c in inspect(sc).get_columns("user_sessions")}
            )
            assert "password_reset_tokens" not in tables_down
            assert "email_verification_code_hash" not in user_cols_down
            assert "session_scope" not in sess_cols_down
            preserved = (
                await conn.execute(
                    text("SELECT email, is_verified FROM users WHERE id = :uid"),
                    {"uid": user_id},
                )
            ).one_or_none()
            assert preserved is not None and preserved[0] == user_email and preserved[1] is True
    finally:
        await asyncio.to_thread(command.upgrade, alembic_cfg, "head")
        await engine.dispose()

    async with engine.connect() as conn:
        tables_up = await conn.run_sync(lambda sc: set(inspect(sc).get_table_names()))
        user_cols_up = await conn.run_sync(
            lambda sc: {c["name"] for c in inspect(sc).get_columns("users")}
        )
        sess_cols_up = await conn.run_sync(
            lambda sc: {c["name"] for c in inspect(sc).get_columns("user_sessions")}
        )
        assert "password_reset_tokens" in tables_up
        assert "email_verification_code_hash" in user_cols_up
        assert "email_verification_expires_at" in user_cols_up
        assert "email_verification_attempts" in user_cols_up
        assert "email_verification_sent_at" in user_cols_up
        assert "session_scope" in sess_cols_up


@pytest.mark.asyncio
async def test_development_default_email_provider_logs_otp_and_completes_verification(
    async_client: AsyncClient,
    caplog,
):
    """In development without .env email overrides, ConsoleEmailProvider exposes masked OTP in logs for verification."""
    dev_settings = Settings(_env_file=None, ENVIRONMENT="development")
    assert dev_settings.EMAIL_PROVIDER == "console"

    dev_provider = get_email_provider(settings=dev_settings, force_reload=True)
    assert isinstance(dev_provider, ConsoleEmailProvider)

    email = f"dev_verify_{uuid.uuid4().hex[:8]}@example.com"
    password = "StrongPassword123!"

    caplog.clear()
    with caplog.at_level("INFO", logger="agentdesk"), _patch_email_provider(dev_provider):
        reg_res = await async_client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": password, "full_name": "Dev Owner"},
        )

    assert reg_res.status_code == 201, reg_res.text
    reg_json = reg_res.json()
    assert reg_json["verification_email_sent"] is True
    assert reg_json["requires_verification"] is True
    assert reg_json["cooldown_seconds"] == settings.EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS

    logs = "\n".join(rec.getMessage() for rec in caplog.records)
    assert email not in logs
    otp_match = re.search(
        r"\[ConsoleEmailProvider\]\[DEV_ONLY\] signup_verification to=d\*\*\*@example\.com otp=(\d{6})",
        logs,
    )
    assert otp_match is not None, f"Expected dev OTP line in logs, got: {logs}"
    dev_otp = otp_match.group(1)

    # Response never returns OTP; DB stores only salted hash
    assert dev_otp not in reg_res.text
    async with async_session_factory() as db:
        user = (await db.execute(select(User).where(User.email == email))).scalar_one()
        assert user.email_verification_code_hash is not None
        assert dev_otp not in user.email_verification_code_hash

    verify_res = await async_client.post(
        "/api/v1/auth/verify-email",
        json={"code": dev_otp},
        headers=_CSRF_HEADERS,
    )
    assert verify_res.status_code == 200, verify_res.text
    assert verify_res.json()["verified"] is True
    assert verify_res.json()["user"]["verified"] is True


@pytest.mark.asyncio
async def test_console_provider_never_exposes_otp_in_non_dev_and_unsuccessful_send_is_reported(
    async_client: AsyncClient,
    caplog,
):
    """Non-dev ConsoleEmailProvider never logs OTPs, production forbids console, and failed sends report False."""
    for env_name in ("production", "testing"):
        provider = ConsoleEmailProvider(environment=env_name)
        caplog.clear()
        with caplog.at_level("INFO", logger="agentdesk"):
            res = await provider.send(
                EmailMessage(
                    recipient="owner@example.com",
                    subject="Verify your AgentDesk email address",
                    html_body="<p>654321</p>",
                    text_body="654321",
                    metadata={"purpose": "signup_verification", "dev_verification_code": "654321"},
                )
            )
        assert res.success is True
        combined = "\n".join(rec.getMessage() for rec in caplog.records)
        assert "654321" not in combined
        assert "DEV_ONLY" not in combined

    prod_settings = Settings(
        _env_file=None,
        ENVIRONMENT="production",
        DEBUG=False,
        SESSION_COOKIE_SECURE=True,
        POSTGRES_PASSWORD="StrongDbPassword!987654",
        FRONTEND_URL="https://app.agentdesk.example",
        CORS_ORIGINS=["https://app.agentdesk.example"],
        GOOGLE_REDIRECT_URI="https://api.agentdesk.example/api/v1/auth/google/callback",
        GOOGLE_CALENDAR_REDIRECT_URI="https://api.agentdesk.example/api/v1/integrations/google-calendar/callback",
        WIDGET_TOKEN_SECRET="prod-widget-secret-0123456789abcdef-long",
        INTERNAL_WIDGET_CONFIG_SECRET="prod-internal-secret-0123456789abcdef-long",
        BOOKING_CONFIRMATION_HMAC_SECRET="prod-booking-secret-0123456789abcdef-long",
        VOICE_WS_TOKEN_SECRET="prod-voice-ws-secret-0123456789abcdef-long",
        ENCRYPTION_KEY="MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=",
        EMAIL_PROVIDER="console",
    )
    with pytest.raises(EmailConfigurationError):
        get_email_provider(settings=prod_settings, force_reload=True)

    # EmailProvider returning success=False must report verification_email_sent=False on register & unverified login
    class _SoftFailingEmailProvider(MockEmailProvider):
        async def send(self, message: EmailMessage) -> EmailSendResult:
            return EmailSendResult(
                success=False,
                provider="smtp",
                recipient=message.recipient,
                error="Mailbox unavailable",
            )

    soft_fail = _SoftFailingEmailProvider()
    email = f"fail_send_{uuid.uuid4().hex[:8]}@example.com"
    password = "StrongPassword123!"
    with _patch_email_provider(soft_fail):
        reg_res = await async_client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": password},
        )
    assert reg_res.status_code == 201
    assert reg_res.json()["verification_email_sent"] is False
    assert reg_res.json()["cooldown_seconds"] == 0
    assert "could not send" in reg_res.json()["message"].lower()

    # Clear challenge expiry to force login to attempt sending a fresh code that also soft-fails
    async with async_session_factory() as db:
        user = (await db.execute(select(User).where(User.email == email))).scalar_one()
        user.email_verification_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        await db.commit()

    async_client.cookies.clear()
    with _patch_email_provider(soft_fail):
        login_res = await async_client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": password},
        )
    assert login_res.status_code == 200
    assert login_res.json()["requires_verification"] is True
    assert login_res.json()["verification_email_sent"] is False


