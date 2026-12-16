"""Authentication service coordinating registration, login, session lifecycle, and Google OAuth."""

import asyncio
from datetime import datetime, timedelta, timezone
import hmac
import time
from typing import Optional, Tuple, Dict, Any
from urllib.parse import urlencode
import httpx
from fastapi import BackgroundTasks, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings, unwrap_secret
from app.core.logging import logger
from app.core.security import (
    dummy_verify_password,
    generate_reset_token,
    generate_session_token,
    generate_verification_code,
    hash_password,
    hash_reset_token,
    hash_session_token,
    hash_verification_code,
    validate_password_strength,
    verify_password,
    verify_verification_code,
)
from app.models.session import SESSION_SCOPE_FULL, SESSION_SCOPE_VERIFICATION, UserSession
from app.models.user import User
from app.providers.email import (
    EmailMessage,
    get_email_provider,
    render_password_reset_email,
    render_signup_verification_email,
)
from app.repositories.password_reset_repository import (
    PasswordResetRepository,
    password_reset_repository,
)
from app.repositories.session_repository import SessionRepository, session_repository
from app.repositories.user_repository import UserRepository, user_repository

settings = get_settings()


class AuthService:
    """Service encapsulating authentication business logic."""

    def __init__(
        self,
        user_repo: UserRepository = user_repository,
        session_repo: SessionRepository = session_repository,
        password_reset_repo: PasswordResetRepository = password_reset_repository,
    ) -> None:
        self.user_repo = user_repo
        self.session_repo = session_repo
        self.password_reset_repo = password_reset_repo

    @staticmethod
    def _ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
        if dt is None:
            return None
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)

    @staticmethod
    def _remaining_resend_cooldown(user: User, now: datetime) -> int:
        current_settings = get_settings()
        cooldown = int(current_settings.EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS)
        if cooldown <= 0 or user.email_verification_sent_at is None:
            return 0
        sent_at = user.email_verification_sent_at
        if sent_at.tzinfo is None:
            sent_at = sent_at.replace(tzinfo=timezone.utc)
        elapsed = (now - sent_at).total_seconds()
        if elapsed >= cooldown:
            return 0
        return max(1, int(cooldown - elapsed + 0.999))

    async def _send_signup_verification_email(
        self,
        *,
        user: User,
        raw_code: str,
    ) -> bool:
        current_settings = get_settings()
        ttl_minutes = max(1, (int(current_settings.EMAIL_VERIFICATION_EXPIRE_SECONDS) + 59) // 60)
        subject, html_body, text_body = render_signup_verification_email(
            recipient_name=user.full_name,
            verification_code=raw_code,
            expires_minutes=ttl_minutes,
        )
        try:
            provider = get_email_provider()
            send_res = await provider.send(
                EmailMessage(
                    recipient=user.email,
                    subject=subject,
                    html_body=html_body,
                    text_body=text_body,
                    metadata={
                        "purpose": "signup_verification",
                        "dev_verification_code": raw_code,
                    },
                )
            )
            if send_res is not None and not getattr(send_res, "success", True):
                logger.warning(
                    "Signup verification email dispatch failed user_id=%s error_type=%s",
                    user.id,
                    "EmailDeliveryError",
                )
                return False
            return True
        except Exception as exc:
            logger.warning(
                "Signup verification email dispatch failed user_id=%s error_type=%s",
                user.id,
                type(exc).__name__,
            )
            return False

    async def _create_session_token(
        self,
        db: AsyncSession,
        *,
        user_id,
        session_scope: str,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> str:
        current_settings = get_settings()
        raw_token = generate_session_token()
        token_hash = hash_session_token(raw_token)
        expires_at = datetime.now(timezone.utc) + timedelta(
            seconds=current_settings.SESSION_EXPIRE_SECONDS
        )
        await self.session_repo.create_session(
            db=db,
            user_id=user_id,
            token_hash=token_hash,
            expires_at=expires_at,
            ip_address=ip_address,
            user_agent=user_agent,
            session_scope=session_scope,
        )
        return raw_token

    async def register(
        self,
        db: AsyncSession,
        email: str,
        password: str,
        full_name: Optional[str] = None,
        *,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> Tuple[User, str, bool, int]:
        """Registers an unverified user, dispatches a 6-digit code, and starts a restricted verification session."""
        # 1. Validate password policy
        strength_error = validate_password_strength(password)
        if strength_error:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=strength_error,
            )

        # 2. Check for duplicate email
        normalized_email = email.strip().lower()
        existing_user = await self.user_repo.get_by_email(db, normalized_email)
        if existing_user:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An account with this email address already exists.",
            )

        # 3. Hash password using Argon2id
        pw_hash = hash_password(password)

        # 4. Persist unverified user entity
        user = await self.user_repo.create_user(
            db=db,
            email=normalized_email,
            password_hash=pw_hash,
            full_name=full_name,
            is_verified=False,
            google_sub=None,
        )

        # 5. Generate & hash 6-digit verification code + restricted verification session
        current_settings = get_settings()
        now = datetime.now(timezone.utc)
        raw_code = generate_verification_code()
        code_hash = hash_verification_code(raw_code, user.id)
        expires_at = now + timedelta(seconds=current_settings.EMAIL_VERIFICATION_EXPIRE_SECONDS)
        await self.user_repo.set_verification_challenge(
            db,
            user,
            code_hash=code_hash,
            expires_at=expires_at,
            sent_at=now,
        )

        raw_token = await self._create_session_token(
            db,
            user_id=user.id,
            session_scope=SESSION_SCOPE_VERIFICATION,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        await db.commit()
        await db.refresh(user)

        email_sent = await self._send_signup_verification_email(user=user, raw_code=raw_code)
        cooldown_seconds = int(current_settings.EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS)
        if not email_sent:
            user.email_verification_sent_at = None
            await db.commit()
            cooldown_seconds = 0

        return user, raw_token, email_sent, cooldown_seconds

    async def login(
        self,
        db: AsyncSession,
        email: str,
        password: str,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> Tuple[User, str, bool, int]:
        """Authenticates credentials and establishes either a full or verification-restricted session.

        Guarantees:
        - Generic error messages that do not leak whether an account exists.
        - Constant-time dummy verification when user is not found.
        - Unverified users receive only a restricted `verification` session, never normal workspace access.
        - Persists only the SHA-256 hash of the generated session token.
        """
        normalized_email = email.strip().lower()
        user = await self.user_repo.get_by_email(db, normalized_email)

        # If user does not exist or has no password hash (e.g. Google-only account)
        if user is None or not user.password_hash:
            dummy_verify_password()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password.",
            )

        # Verify password safely using Argon2id
        if not verify_password(password, user.password_hash):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password.",
            )

        # Verify account active status
        if not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password.",
            )

        current_settings = get_settings()
        now = datetime.now(timezone.utc)

        if not user.is_verified:
            challenge_exp = self._ensure_utc(user.email_verification_expires_at)
            needs_new_code = (
                not user.email_verification_code_hash
                or challenge_exp is None
                or challenge_exp <= now
            )
            remaining_cooldown = self._remaining_resend_cooldown(user, now)
            raw_code_to_send: Optional[str] = None

            if needs_new_code and remaining_cooldown == 0:
                raw_code_to_send = generate_verification_code()
                await self.user_repo.set_verification_challenge(
                    db,
                    user,
                    code_hash=hash_verification_code(raw_code_to_send, user.id),
                    expires_at=now + timedelta(seconds=current_settings.EMAIL_VERIFICATION_EXPIRE_SECONDS),
                    sent_at=now,
                )
                remaining_cooldown = int(current_settings.EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS)

            raw_token = await self._create_session_token(
                db,
                user_id=user.id,
                session_scope=SESSION_SCOPE_VERIFICATION,
                ip_address=ip_address,
                user_agent=user_agent,
            )
            await db.commit()
            await db.refresh(user)

            if raw_code_to_send is not None:
                sent_ok = await self._send_signup_verification_email(user=user, raw_code=raw_code_to_send)
                if not sent_ok:
                    user.email_verification_sent_at = None
                    await db.commit()
                    remaining_cooldown = 0

            return user, raw_token, True, remaining_cooldown

        raw_token = await self._create_session_token(
            db,
            user_id=user.id,
            session_scope=SESSION_SCOPE_FULL,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        await db.commit()
        return user, raw_token, False, 0

    async def verify_email_code(
        self,
        db: AsyncSession,
        *,
        code: str,
        session_user: Optional[User] = None,
        current_session: Optional[UserSession] = None,
        email: Optional[str] = None,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> Tuple[User, Optional[str], bool]:
        """Verifies a user's 6-digit signup code and upgrades a verification session to a full session."""
        generic_invalid_detail = "Invalid or expired verification code."
        current_settings = get_settings()
        max_attempts = int(current_settings.EMAIL_VERIFICATION_MAX_ATTEMPTS)
        now = datetime.now(timezone.utc)

        target_user: Optional[User] = session_user
        if target_user is not None:
            if email is not None and email.strip().lower() != target_user.email:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=generic_invalid_detail,
                )
        elif email:
            target_user = await self.user_repo.get_by_email(db, email)

        if target_user is None or not target_user.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=generic_invalid_detail,
            )

        if target_user.is_verified:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This email address is already verified.",
            )

        challenge_exp = self._ensure_utc(target_user.email_verification_expires_at)
        if (
            not target_user.email_verification_code_hash
            or challenge_exp is None
            or challenge_exp <= now
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=generic_invalid_detail,
            )

        if int(target_user.email_verification_attempts or 0) >= max_attempts:
            target_user.email_verification_code_hash = None
            target_user.email_verification_expires_at = None
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Too many incorrect attempts. Please request a new verification code.",
            )

        if not verify_verification_code(
            code,
            target_user.email_verification_code_hash,
            target_user.id,
        ):
            attempts = await self.user_repo.record_failed_verification_attempt(
                db,
                target_user,
                max_attempts=max_attempts,
            )
            await db.commit()
            if attempts >= max_attempts:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Too many incorrect attempts. Please request a new verification code.",
                )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=generic_invalid_detail,
            )

        # Code matches: mark verified, clear challenge, rotate session if authenticated into verification flow
        await self.user_repo.mark_email_verified(db, target_user)

        new_raw_token: Optional[str] = None
        requires_login = True
        if current_session is not None and current_session.user_id == target_user.id:
            await self.session_repo.revoke_session(db, current_session.token_hash)
            new_raw_token = await self._create_session_token(
                db,
                user_id=target_user.id,
                session_scope=SESSION_SCOPE_FULL,
                ip_address=ip_address,
                user_agent=user_agent,
            )
            requires_login = False

        await db.commit()
        await db.refresh(target_user)
        return target_user, new_raw_token, requires_login

    async def resend_verification_code(
        self,
        db: AsyncSession,
        *,
        session_user: Optional[User] = None,
        email: Optional[str] = None,
    ) -> Tuple[str, int]:
        """Generates a new 6-digit verification code (invalidating prior codes) while enforcing cooldown."""
        current_settings = get_settings()
        cooldown = int(current_settings.EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS)
        now = datetime.now(timezone.utc)

        if session_user is not None:
            if email is not None and email.strip().lower() != session_user.email:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Cannot request a verification code for a different account.",
                )
            if session_user.is_verified:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="This email address is already verified.",
                )

            remaining = self._remaining_resend_cooldown(session_user, now)
            if remaining > 0:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail=f"Please wait {remaining} seconds before requesting another verification code.",
                    headers={"Retry-After": str(remaining)},
                )

            raw_code = generate_verification_code()
            await self.user_repo.set_verification_challenge(
                db,
                session_user,
                code_hash=hash_verification_code(raw_code, session_user.id),
                expires_at=now + timedelta(seconds=current_settings.EMAIL_VERIFICATION_EXPIRE_SECONDS),
                sent_at=now,
            )
            await db.commit()

            sent_ok = await self._send_signup_verification_email(user=session_user, raw_code=raw_code)
            if not sent_ok:
                session_user.email_verification_sent_at = None
                await db.commit()
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="We could not send the verification email right now. Please try again shortly.",
                )

            return "A new 6-digit verification code has been sent to your email.", cooldown

        # Unauthenticated resend request: generic response prevents email enumeration
        generic_msg = (
            "If an unverified account exists for this email address, a new verification code has been sent."
        )
        if not email:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Please enter your email address.",
            )

        target_user = await self.user_repo.get_by_email(db, email)
        if (
            target_user is not None
            and target_user.is_active
            and target_user.password_hash is not None
            and not target_user.is_verified
        ):
            remaining = self._remaining_resend_cooldown(target_user, now)
            if remaining == 0:
                raw_code = generate_verification_code()
                await self.user_repo.set_verification_challenge(
                    db,
                    target_user,
                    code_hash=hash_verification_code(raw_code, target_user.id),
                    expires_at=now + timedelta(seconds=current_settings.EMAIL_VERIFICATION_EXPIRE_SECONDS),
                    sent_at=now,
                )
                await db.commit()
                sent_ok = await self._send_signup_verification_email(user=target_user, raw_code=raw_code)
                if not sent_ok:
                    target_user.email_verification_sent_at = None
                    await db.commit()
        return generic_msg, cooldown

    @staticmethod
    async def _dispatch_password_reset_email(
        *,
        recipient: str,
        recipient_name: Optional[str],
        reset_url: str,
        expires_minutes: int,
    ) -> None:
        subject, html_body, text_body = render_password_reset_email(
            recipient_name=recipient_name,
            reset_url=reset_url,
            expires_minutes=expires_minutes,
        )
        try:
            provider = get_email_provider()
            await provider.send(
                EmailMessage(
                    recipient=recipient,
                    subject=subject,
                    html_body=html_body,
                    text_body=text_body,
                )
            )
        except Exception as exc:
            logger.warning(
                "Password reset email delivery failed error_type=%s",
                type(exc).__name__,
            )

    async def forgot_password(
        self,
        db: AsyncSession,
        *,
        email: str,
        ip_address: Optional[str] = None,
        background_tasks: Optional[BackgroundTasks] = None,
    ) -> str:
        """Handles forgot-password requests without leaking account existence or auth provider."""
        generic_msg = (
            "If an account with that email address exists, we have sent password reset instructions."
        )
        current_settings = get_settings()
        started = time.monotonic()

        try:
            user = await self.user_repo.get_by_email(db, email)
            # Only active local-password accounts receive reset tokens and reset emails.
            # Google-only (password_hash is None) and nonexistent accounts are handled identically
            # to prevent enumeration of account existence or sign-in method.
            if user is not None and user.is_active and user.password_hash is not None:
                now = datetime.now(timezone.utc)
                await self.password_reset_repo.invalidate_active_tokens_for_user(
                    db, user.id, revoked_at=now
                )
                raw_token = generate_reset_token()
                token_hash = hash_reset_token(raw_token)
                expires_at = now + timedelta(
                    seconds=current_settings.PASSWORD_RESET_EXPIRE_SECONDS
                )
                await self.password_reset_repo.create_reset_token(
                    db,
                    user_id=user.id,
                    token_hash=token_hash,
                    expires_at=expires_at,
                    requested_ip=ip_address,
                )
                await db.commit()

                frontend_base = (
                    current_settings.FRONTEND_URL or "http://localhost:3000"
                ).rstrip("/")
                reset_url = f"{frontend_base}/reset-password?{urlencode({'token': raw_token})}"
                ttl_minutes = max(
                    1, (int(current_settings.PASSWORD_RESET_EXPIRE_SECONDS) + 59) // 60
                )
                if background_tasks is not None:
                    background_tasks.add_task(
                        self._dispatch_password_reset_email,
                        recipient=user.email,
                        recipient_name=user.full_name,
                        reset_url=reset_url,
                        expires_minutes=ttl_minutes,
                    )
                else:
                    await self._dispatch_password_reset_email(
                        recipient=user.email,
                        recipient_name=user.full_name,
                        reset_url=reset_url,
                        expires_minutes=ttl_minutes,
                    )
        finally:
            min_response_seconds = max(
                0.0,
                min(float(current_settings.FORGOT_PASSWORD_MIN_RESPONSE_SECONDS), 1.0),
            )
            elapsed = time.monotonic() - started
            remaining = min_response_seconds - elapsed
            if remaining > 0:
                await asyncio.sleep(remaining)

        return generic_msg

    async def validate_reset_token(
        self,
        db: AsyncSession,
        *,
        raw_token: str,
    ) -> Tuple[bool, Optional[str]]:
        """Non-destructively checks whether a reset token is currently valid."""
        invalid_msg = "This password reset link is invalid or has expired. Please request a new one."
        token_hash = hash_reset_token(raw_token)
        reset_record = await self.password_reset_repo.get_by_token_hash(db, token_hash)
        if reset_record is None or not reset_record.is_usable:
            return False, invalid_msg

        user = await self.user_repo.get_by_id(db, reset_record.user_id)
        if user is None or not user.is_active or user.password_hash is None:
            return False, invalid_msg
        return True, None

    async def reset_password(
        self,
        db: AsyncSession,
        *,
        raw_token: str,
        new_password: str,
    ) -> str:
        """Validates reset token, updates password hash, invalidates tokens, and revokes sessions."""
        invalid_msg = "This password reset link is invalid or has expired. Please request a new one."
        strength_error = validate_password_strength(new_password)
        if strength_error:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=strength_error,
            )

        token_hash = hash_reset_token(raw_token)
        reset_record = await self.password_reset_repo.get_by_token_hash(
            db, token_hash, for_update=True
        )
        if reset_record is None or not reset_record.is_usable:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=invalid_msg,
            )

        user = await self.user_repo.get_by_id(db, reset_record.user_id)
        if user is None or not user.is_active or user.password_hash is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=invalid_msg,
            )

        now = datetime.now(timezone.utc)
        await self.user_repo.update_password_hash(
            db, user, password_hash=hash_password(new_password)
        )
        await self.password_reset_repo.mark_used(db, reset_record, used_at=now)
        await self.password_reset_repo.invalidate_active_tokens_for_user(
            db, user.id, revoked_at=now
        )
        await self.session_repo.revoke_all_for_user(db, user.id)
        await db.commit()

        return "Your password has been reset successfully. Please sign in with your new password."

    async def logout(self, db: AsyncSession, raw_token: Optional[str]) -> bool:
        """Revokes the active session corresponding to the provided token."""
        if not raw_token:
            return False
        token_hash = hash_session_token(raw_token)
        return await self.session_repo.revoke_session(db, token_hash)

    async def get_user_and_session_by_token(
        self,
        db: AsyncSession,
        raw_token: Optional[str],
    ) -> Optional[Tuple[User, UserSession]]:
        """Resolves authenticated User and UserSession from a raw session token."""
        if not raw_token:
            return None

        token_hash = hash_session_token(raw_token)
        session = await self.session_repo.get_by_token_hash(db, token_hash)

        if session is None or not session.is_valid:
            return None

        if not session.user or not session.user.is_active:
            return None

        await self.session_repo.touch_session(db, session.id)
        return session.user, session

    async def get_user_by_session(
        self,
        db: AsyncSession,
        raw_token: Optional[str],
        *,
        require_full_session: bool = True,
    ) -> Optional[User]:
        """Resolves authenticated User from a raw session token.

        Validates that session exists, is not revoked, is not expired, and when
        `require_full_session=True`, requires a verified account and full session scope.
        """
        resolved = await self.get_user_and_session_by_token(db, raw_token)
        if resolved is None:
            return None
        user, session = resolved
        if require_full_session and (not session.is_full_session or not user.is_verified):
            return None
        return user

    def get_google_auth_url(
        self,
        state: str,
        *,
        code_challenge: Optional[str] = None,
    ) -> str:
        """Generates Google OAuth 2.0 authorization URL."""
        client_secret = unwrap_secret(settings.GOOGLE_CLIENT_SECRET)
        if not settings.GOOGLE_CLIENT_ID or not client_secret:
            raise HTTPException(
                status_code=status.HTTP_501_NOT_IMPLEMENTED,
                detail="Google OAuth is not configured on this server.",
            )

        params = {
            "client_id": settings.GOOGLE_CLIENT_ID,
            "redirect_uri": settings.GOOGLE_REDIRECT_URI or f"{settings.BACKEND_HOST}/api/v1/auth/google/callback",
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "access_type": "online",
            "prompt": "select_account",
        }
        if code_challenge:
            params["code_challenge"] = code_challenge
            params["code_challenge_method"] = "S256"
        return f"https://accounts.google.com/o/oauth2/v2/auth?{urlencode(params)}"

    async def handle_google_callback(
        self,
        db: AsyncSession,
        code: str,
        state: str,
        expected_state: Optional[str],
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
        mock_userinfo: Optional[Dict[str, Any]] = None,
        code_verifier: Optional[str] = None,
    ) -> Tuple[User, str]:
        """Handles Google OAuth authorization code exchange and session establishment.

        Follows strict security rules:
        - Validates OAuth state in constant time.
        - Rejects unverified email addresses.
        - Does NOT automatically link accounts by email without prior explicit setup.
        """
        # 1. State validation against CSRF (constant-time)
        if not state or not expected_state or not hmac.compare_digest(state, expected_state):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid or expired OAuth state parameter.",
            )

        # 2. Exchange code for tokens & fetch userinfo
        if mock_userinfo is not None:
            userinfo = mock_userinfo
        else:
            client_secret = unwrap_secret(settings.GOOGLE_CLIENT_SECRET)
            if not settings.GOOGLE_CLIENT_ID or not client_secret:
                raise HTTPException(
                    status_code=status.HTTP_501_NOT_IMPLEMENTED,
                    detail="Google OAuth is not configured.",
                )

            token_url = "https://oauth2.googleapis.com/token"
            data = {
                "client_id": settings.GOOGLE_CLIENT_ID,
                "client_secret": client_secret,
                "code": code,
                "grant_type": "authorization_code",
                "redirect_uri": settings.GOOGLE_REDIRECT_URI,
            }
            if code_verifier:
                data["code_verifier"] = code_verifier
            try:
                async with httpx.AsyncClient(timeout=10.0) as client:
                    token_res = await client.post(token_url, data=data)
                    if token_res.status_code != 200:
                        error_code: Optional[str] = None
                        try:
                            payload = token_res.json()
                            if isinstance(payload, dict) and payload.get("error"):
                                error_code = str(payload.get("error"))[:64]
                        except Exception:
                            error_code = None
                        logger.warning(
                            "Google token exchange failed status=%s error_code=%s",
                            token_res.status_code,
                            error_code or "unknown",
                        )
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Failed to exchange authorization code with Google.",
                        )
                    token_data = token_res.json()
                    access_token = token_data.get("access_token")

                    # Fetch userinfo
                    userinfo_res = await client.get(
                        "https://www.googleapis.com/oauth2/v3/userinfo",
                        headers={"Authorization": f"Bearer {access_token}"},
                    )
                    if userinfo_res.status_code != 200:
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Failed to retrieve profile from Google.",
                        )
                    userinfo = userinfo_res.json()
            except HTTPException:
                raise
            except Exception as e:
                logger.error("Error during Google OAuth flow error_type=%s", type(e).__name__)
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail="Error communicating with Google identity services.",
                )

        # 3. Validate userinfo attributes
        google_sub = userinfo.get("sub")
        email = userinfo.get("email")
        email_verified = userinfo.get("email_verified", False)
        full_name = userinfo.get("name")

        if not google_sub or not email:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Incomplete identity information returned by Google.",
            )

        # Reject unverified emails
        if email_verified is not True:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Google account email is not verified.",
            )

        normalized_email = email.strip().lower()

        # 4. Lookup by google_sub first
        user = await self.user_repo.get_by_google_sub(db, google_sub)
        if user is None:
            # Check if email exists on another account
            existing_email_user = await self.user_repo.get_by_email(db, normalized_email)
            if existing_email_user:
                # Do not automatically link accounts
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        "An account with this email address already exists. "
                        "Automatic account linking is not permitted."
                    ),
                )

            # Create new user
            user = await self.user_repo.create_user(
                db=db,
                email=normalized_email,
                password_hash=None,
                full_name=full_name,
                is_verified=True,
                google_sub=google_sub,
            )

        if not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="User account is inactive.",
            )

        # 5. Establish session
        raw_token = generate_session_token()
        token_hash = hash_session_token(raw_token)
        expires_at = datetime.now(timezone.utc) + timedelta(
            seconds=settings.SESSION_EXPIRE_SECONDS
        )

        await self.session_repo.create_session(
            db=db,
            user_id=user.id,
            token_hash=token_hash,
            expires_at=expires_at,
            ip_address=ip_address,
            user_agent=user_agent,
        )

        return user, raw_token


auth_service = AuthService()
