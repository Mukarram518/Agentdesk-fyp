"""Authentication endpoints for AgentDesk."""

import base64
import hashlib
import secrets
from typing import Optional, Tuple
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.core.rate_limit import (
    enforce_forgot_password_rate_limit,
    enforce_login_rate_limit,
    enforce_oauth_rate_limit,
    enforce_resend_verification_rate_limit,
    enforce_reset_password_rate_limit,
    enforce_verify_email_rate_limit,
    get_trusted_client_ip,
    rate_limit_register,
)
from app.api.dependencies.auth import (
    get_current_session_user,
    get_optional_session_context,
    get_session_token,
)
from app.models.session import UserSession
from app.models.user import User
from app.schemas.auth import (
    AuthResponse,
    ForgotPasswordRequest,
    ForgotPasswordResponse,
    GoogleAuthUrlResponse,
    LoginRequest,
    LogoutResponse,
    RegisterRequest,
    ResendVerificationRequest,
    ResendVerificationResponse,
    ResetPasswordRequest,
    ResetPasswordResponse,
    UserResponse,
    ValidateResetTokenRequest,
    ValidateResetTokenResponse,
    VerifyEmailRequest,
    VerifyEmailResponse,
)
from app.services.auth_service import auth_service

settings = get_settings()

router = APIRouter()


def _generate_pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _set_session_cookie(target_response: Response, raw_token: str) -> None:
    current_settings = get_settings()
    target_response.set_cookie(
        key=current_settings.SESSION_COOKIE_NAME,
        value=raw_token,
        httponly=current_settings.SESSION_COOKIE_HTTPONLY,
        secure=current_settings.SESSION_COOKIE_SECURE,
        samesite=current_settings.SESSION_COOKIE_SAMESITE,
        max_age=current_settings.SESSION_EXPIRE_SECONDS,
        path="/",
    )


def _clear_session_cookie(target_response: Response) -> None:
    current_settings = get_settings()
    target_response.delete_cookie(
        key=current_settings.SESSION_COOKIE_NAME,
        path="/",
        httponly=current_settings.SESSION_COOKIE_HTTPONLY,
        secure=current_settings.SESSION_COOKIE_SECURE,
        samesite=current_settings.SESSION_COOKIE_SAMESITE,
    )


def _clear_oauth_cookies(target_response: Response, *, secure: bool) -> None:
    for cookie_key in ("oauth_state", "oauth_code_verifier"):
        target_response.delete_cookie(
            key=cookie_key,
            path="/",
            httponly=True,
            secure=secure,
            samesite="lax",
        )


@router.post(
    "/register",
    response_model=AuthResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register new user account",
    dependencies=[Depends(rate_limit_register)],
)
async def register(
    payload: RegisterRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> AuthResponse:
    """Registers an unverified user, emails a 6-digit code, and starts a verification-only session."""
    current_settings = get_settings()
    ip_address = get_trusted_client_ip(
        request, trusted_proxies=current_settings.TRUSTED_PROXY_IPS
    )
    user_agent = request.headers.get("user-agent")
    user, raw_token, email_sent, cooldown_seconds = await auth_service.register(
        db=db,
        email=payload.email,
        password=payload.password,
        full_name=payload.full_name,
        ip_address=ip_address,
        user_agent=user_agent,
    )
    _set_session_cookie(response, raw_token)
    msg = (
        "We sent a 6-digit verification code to your email address."
        if email_sent
        else "Account created, but we could not send the verification email yet. Please click Resend Code."
    )
    return AuthResponse(
        user=UserResponse.from_orm_user(user),
        requires_verification=True,
        verification_email_sent=email_sent,
        cooldown_seconds=cooldown_seconds,
        message=msg,
    )


@router.post(
    "/login",
    response_model=AuthResponse,
    summary="Authenticate user and establish session",
)
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> AuthResponse:
    """Authenticates credentials, enforces IP+account rate limits, and sets HttpOnly session cookie."""
    await enforce_login_rate_limit(request, email=payload.email)
    current_settings = get_settings()
    ip_address = get_trusted_client_ip(
        request, trusted_proxies=current_settings.TRUSTED_PROXY_IPS
    )
    user_agent = request.headers.get("user-agent")

    user, raw_token, requires_verification, cooldown_seconds = await auth_service.login(
        db=db,
        email=payload.email,
        password=payload.password,
        ip_address=ip_address,
        user_agent=user_agent,
    )

    _set_session_cookie(response, raw_token)

    return AuthResponse(
        user=UserResponse.from_orm_user(user),
        requires_verification=requires_verification,
        verification_email_sent=(not requires_verification or user.email_verification_sent_at is not None),
        cooldown_seconds=cooldown_seconds if requires_verification else None,
        message=(
            "Please verify your email address to continue."
            if requires_verification
            else None
        ),
    )


@router.post(
    "/verify-email",
    response_model=VerifyEmailResponse,
    summary="Verify signup email with 6-digit code",
)
async def verify_email(
    payload: VerifyEmailRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    session_ctx: Optional[Tuple[User, UserSession]] = Depends(get_optional_session_context),
) -> VerifyEmailResponse:
    """Validates the 6-digit code and upgrades active verification sessions to full sessions."""
    session_user = session_ctx[0] if session_ctx else None
    current_session = session_ctx[1] if session_ctx else None
    ident = session_user.email if session_user else payload.email
    await enforce_verify_email_rate_limit(request, identifier=ident)

    current_settings = get_settings()
    ip_address = get_trusted_client_ip(
        request, trusted_proxies=current_settings.TRUSTED_PROXY_IPS
    )
    user_agent = request.headers.get("user-agent")

    user, new_raw_token, requires_login = await auth_service.verify_email_code(
        db=db,
        code=payload.code,
        session_user=session_user,
        current_session=current_session,
        email=payload.email,
        ip_address=ip_address,
        user_agent=user_agent,
    )
    if new_raw_token:
        _set_session_cookie(response, new_raw_token)

    return VerifyEmailResponse(
        verified=True,
        message=(
            "Your email has been verified. Redirecting to your workspace."
            if not requires_login
            else "Your email has been verified. Please sign in to continue."
        ),
        user=UserResponse.from_orm_user(user),
        requires_login=requires_login,
    )


@router.post(
    "/resend-verification",
    response_model=ResendVerificationResponse,
    summary="Resend 6-digit signup verification code",
)
async def resend_verification(
    request: Request,
    payload: Optional[ResendVerificationRequest] = None,
    db: AsyncSession = Depends(get_db),
    session_ctx: Optional[Tuple[User, UserSession]] = Depends(get_optional_session_context),
) -> ResendVerificationResponse:
    """Issues a fresh 6-digit verification code with cooldown and rate limiting."""
    session_user = session_ctx[0] if session_ctx else None
    body_email = payload.email if payload else None
    ident = session_user.email if session_user else body_email
    await enforce_resend_verification_rate_limit(request, identifier=ident)

    message, cooldown_seconds = await auth_service.resend_verification_code(
        db=db,
        session_user=session_user,
        email=body_email,
    )
    return ResendVerificationResponse(message=message, cooldown_seconds=cooldown_seconds)


@router.post(
    "/forgot-password",
    response_model=ForgotPasswordResponse,
    summary="Request password reset email",
)
async def forgot_password(
    payload: ForgotPasswordRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
) -> ForgotPasswordResponse:
    """Handles password-reset requests identically across existing, Google-only, and unknown emails."""
    await enforce_forgot_password_rate_limit(request, email=payload.email)
    current_settings = get_settings()
    ip_address = get_trusted_client_ip(
        request, trusted_proxies=current_settings.TRUSTED_PROXY_IPS
    )
    message = await auth_service.forgot_password(
        db=db,
        email=payload.email,
        ip_address=ip_address,
        background_tasks=background_tasks,
    )
    return ForgotPasswordResponse(message=message)


@router.post(
    "/reset-password/validate",
    response_model=ValidateResetTokenResponse,
    summary="Validate password reset token usability",
)
async def validate_reset_token(
    payload: ValidateResetTokenRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> ValidateResetTokenResponse:
    """Checks whether a single-use password reset token is valid without consuming it."""
    await enforce_reset_password_rate_limit(request)
    is_valid, message = await auth_service.validate_reset_token(
        db=db, raw_token=payload.token
    )
    return ValidateResetTokenResponse(valid=is_valid, message=message)


@router.post(
    "/reset-password",
    response_model=ResetPasswordResponse,
    summary="Reset password with single-use token",
)
async def reset_password(
    payload: ResetPasswordRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> ResetPasswordResponse:
    """Updates user password using a valid reset token and revokes all active user sessions."""
    await enforce_reset_password_rate_limit(request)
    message = await auth_service.reset_password(
        db=db,
        raw_token=payload.token,
        new_password=payload.new_password,
    )
    _clear_session_cookie(response)
    return ResetPasswordResponse(message=message)


@router.post(
    "/logout",
    response_model=LogoutResponse,
    summary="Revoke session and clear authentication cookie",
)
async def logout(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> LogoutResponse:
    """Revokes the active session in database and clears the browser session cookie."""
    raw_token = get_session_token(request)
    if raw_token:
        await auth_service.logout(db, raw_token)

    _clear_session_cookie(response)
    return LogoutResponse(success=True)


@router.get(
    "/me",
    response_model=UserResponse,
    summary="Retrieve authenticated current user profile",
)
async def get_me(
    current_user: User = Depends(get_current_session_user),
) -> UserResponse:
    """Returns profile information for the authenticated user session (including verified status)."""
    return UserResponse.from_orm_user(current_user)


@router.get(
    "/google",
    summary="Initiate Google OAuth 2.0 flow",
)
async def google_login(
    request: Request,
    response: Response,
    redirect: bool = True,
):
    """Generates PKCE-protected Google OAuth URL and sets HttpOnly CSRF state cookies."""
    await enforce_oauth_rate_limit(request, scope="google_auth")
    current_settings = get_settings()
    state = secrets.token_urlsafe(32)
    code_verifier, code_challenge = _generate_pkce_pair()
    auth_url = auth_service.get_google_auth_url(state, code_challenge=code_challenge)

    target_response: Response = (
        RedirectResponse(url=auth_url, status_code=status.HTTP_302_FOUND)
        if redirect
        else response
    )
    target_response.set_cookie(
        key="oauth_state",
        value=state,
        httponly=True,
        secure=current_settings.SESSION_COOKIE_SECURE,
        samesite="lax",
        max_age=600,
        path="/",
    )
    target_response.set_cookie(
        key="oauth_code_verifier",
        value=code_verifier,
        httponly=True,
        secure=current_settings.SESSION_COOKIE_SECURE,
        samesite="lax",
        max_age=600,
        path="/",
    )

    if redirect:
        return target_response

    return GoogleAuthUrlResponse(authorization_url=auth_url)


@router.get(
    "/google/callback",
    summary="Handle Google OAuth 2.0 callback",
)
async def google_callback(
    request: Request,
    code: str,
    state: str,
    db: AsyncSession = Depends(get_db),
):
    """Processes Google OAuth callback, verifies PKCE/state, sets session cookie, and redirects."""
    await enforce_oauth_rate_limit(request, scope="google_auth_callback")
    current_settings = get_settings()
    expected_state = request.cookies.get("oauth_state")
    code_verifier = request.cookies.get("oauth_code_verifier")
    ip_address = get_trusted_client_ip(
        request, trusted_proxies=current_settings.TRUSTED_PROXY_IPS
    )
    user_agent = request.headers.get("user-agent")

    try:
        user, raw_token = await auth_service.handle_google_callback(
            db=db,
            code=code,
            state=state,
            expected_state=expected_state,
            ip_address=ip_address,
            user_agent=user_agent,
            code_verifier=code_verifier,
        )
    except HTTPException as exc:
        err_res = JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
            headers=dict(exc.headers) if exc.headers else None,
        )
        _clear_oauth_cookies(err_res, secure=current_settings.SESSION_COOKIE_SECURE)
        return err_res

    redirect_res = RedirectResponse(
        url=f"{current_settings.FRONTEND_URL}/",
        status_code=status.HTTP_302_FOUND,
    )

    # Set session cookie
    redirect_res.set_cookie(
        key=current_settings.SESSION_COOKIE_NAME,
        value=raw_token,
        httponly=current_settings.SESSION_COOKIE_HTTPONLY,
        secure=current_settings.SESSION_COOKIE_SECURE,
        samesite=current_settings.SESSION_COOKIE_SAMESITE,
        max_age=current_settings.SESSION_EXPIRE_SECONDS,
        path="/",
    )

    # Clear OAuth state cookies
    _clear_oauth_cookies(redirect_res, secure=current_settings.SESSION_COOKIE_SECURE)

    return redirect_res
