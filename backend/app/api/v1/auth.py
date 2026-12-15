"""Authentication endpoints for AgentDesk."""

import base64
import hashlib
import secrets
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.core.rate_limit import (
    enforce_login_rate_limit,
    enforce_oauth_rate_limit,
    get_trusted_client_ip,
    rate_limit_register,
)
from app.api.dependencies.auth import (
    get_current_user,
    get_session_token,
)
from app.models.user import User
from app.schemas.auth import (
    RegisterRequest,
    LoginRequest,
    UserResponse,
    AuthResponse,
    LogoutResponse,
    GoogleAuthUrlResponse,
)
from app.services.auth_service import auth_service

settings = get_settings()

router = APIRouter()


def _generate_pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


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
    db: AsyncSession = Depends(get_db),
) -> AuthResponse:
    """Registers a new user account with secure Argon2id password hashing.

    Validates:
    - RFC compliant email format
    - Password complexity policy (8-128 chars, letters, digits/symbols)
    - Duplicate email rejection with HTTP 409
    """
    user = await auth_service.register(
        db=db,
        email=payload.email,
        password=payload.password,
        full_name=payload.full_name,
    )
    return AuthResponse(user=UserResponse.from_orm_user(user))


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

    user, raw_token = await auth_service.login(
        db=db,
        email=payload.email,
        password=payload.password,
        ip_address=ip_address,
        user_agent=user_agent,
    )

    # Set secure HttpOnly session cookie
    response.set_cookie(
        key=current_settings.SESSION_COOKIE_NAME,
        value=raw_token,
        httponly=current_settings.SESSION_COOKIE_HTTPONLY,
        secure=current_settings.SESSION_COOKIE_SECURE,
        samesite=current_settings.SESSION_COOKIE_SAMESITE,
        max_age=current_settings.SESSION_EXPIRE_SECONDS,
        path="/",
    )

    return AuthResponse(user=UserResponse.from_orm_user(user))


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

    # Invalidate session cookie
    response.delete_cookie(
        key=settings.SESSION_COOKIE_NAME,
        path="/",
        httponly=settings.SESSION_COOKIE_HTTPONLY,
        secure=settings.SESSION_COOKIE_SECURE,
        samesite=settings.SESSION_COOKIE_SAMESITE,
    )

    return LogoutResponse(success=True)


@router.get(
    "/me",
    response_model=UserResponse,
    summary="Retrieve authenticated current user profile",
)
async def get_me(
    current_user: User = Depends(get_current_user),
) -> UserResponse:
    """Returns profile information for the authenticated user session."""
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
