"""Authentication dependencies for protecting backend endpoints."""

from typing import Optional, Tuple
from fastapi import Request, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.models.session import UserSession
from app.models.user import User
from app.services.auth_service import auth_service

settings = get_settings()


def get_session_token(request: Request) -> Optional[str]:
    """Extracts session token from HttpOnly cookie or Authorization Bearer header."""
    # 1. Primary: HttpOnly Cookie
    cookie_token = request.cookies.get(settings.SESSION_COOKIE_NAME)
    if cookie_token:
        return cookie_token

    # 2. Secondary fallback: Authorization Header
    auth_header = request.headers.get("Authorization")
    if auth_header and auth_header.startswith("Bearer "):
        return auth_header[7:].strip()

    return None


async def get_current_session_context(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> Tuple[User, UserSession]:
    """Authenticates any valid active session (including restricted `verification` sessions)."""
    raw_token = get_session_token(request)
    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    resolved = await auth_service.get_user_and_session_by_token(db, raw_token)
    if resolved is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid, expired, or revoked session.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user, session = resolved
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User account is inactive.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return user, session


async def get_optional_session_context(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> Optional[Tuple[User, UserSession]]:
    """Resolves active session context when present, or None when unauthenticated/invalid."""
    raw_token = get_session_token(request)
    if not raw_token:
        return None
    return await auth_service.get_user_and_session_by_token(db, raw_token)


async def get_current_session_user(
    session_ctx: Tuple[User, UserSession] = Depends(get_current_session_context),
) -> User:
    """Returns current user even if still in email-verification-pending flow (for /auth/me only)."""
    user, _ = session_ctx
    return user


async def get_current_user(
    session_ctx: Tuple[User, UserSession] = Depends(get_current_session_context),
) -> User:
    """Dependency that authenticates and returns a verified active user with full session scope.

    Raises HTTP 401 for missing/invalid/inactive sessions and HTTP 403 when email
    verification has not yet been completed.
    """
    user, session = session_ctx
    if not session.is_full_session or not user.is_verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Please verify your email address before accessing your workspace.",
        )
    return user


async def get_optional_current_user(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> Optional[User]:
    """Dependency that returns current verified full-session user if authenticated, else None."""
    raw_token = get_session_token(request)
    if not raw_token:
        return None

    return await auth_service.get_user_by_session(db, raw_token, require_full_session=True)
