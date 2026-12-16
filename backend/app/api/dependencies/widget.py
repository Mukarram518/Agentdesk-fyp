"""Widget authentication and origin verification dependencies for public chat endpoints."""

from dataclasses import dataclass
from typing import Optional
import uuid
from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.widget_auth import (
    WidgetTokenConfigurationError,
    WidgetTokenError,
    WidgetTokenExpiredError,
    WidgetTokenInvalidSignatureError,
    WidgetTokenPayload,
    normalize_origin,
    validate_public_origin_policy,
    verify_widget_token,
)
from app.models.business import Business
from app.models.business_member import MemberRole
from app.repositories.business_repository import business_repository
from app.repositories.user_repository import user_repository


def get_widget_token(request: Request) -> str:
    """Extracts widget token strictly from X-Widget-Token or Authorization: Bearer headers.

    Rejects query-string tokens (HTTP 401).

    Raises:
        HTTPException 401: If token is supplied in query params or missing from headers.
    """
    if "widget_token" in request.query_params:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Widget token in query parameter is not allowed. Tokens must be sent via headers.",
            headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
        )

    # 1. Primary: Dedicated X-Widget-Token header
    token = request.headers.get("X-Widget-Token")
    if token and token.strip():
        return token.strip()

    # 2. Secondary: Authorization: Bearer <token> (case-insensitive scheme)
    auth_header = request.headers.get("Authorization")
    if auth_header and auth_header.strip():
        parts = auth_header.strip().split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            bearer_token = parts[1].strip()
            if bearer_token:
                return bearer_token

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Missing widget authentication token.",
        headers={"WWW-Authenticate": "Bearer error=\"missing_token\""},
    )


def get_widget_origin(request: Request) -> Optional[str]:
    """Extracts and normalizes the request origin strictly from the Origin header (no Referer fallback)."""
    raw_origin = _extract_raw_origin_header(request)
    if not raw_origin or not raw_origin.strip():
        return None
    return normalize_origin(raw_origin)


async def get_verified_widget_payload(
    token: str = Depends(get_widget_token),
) -> WidgetTokenPayload:
    """Verifies the widget token signature and expiration, returning verified claims.

    Guarantees:
    - Verifies HMAC-SHA256 signature against WIDGET_TOKEN_SECRET.
    - Verifies token has not expired and was not issued in the future.
    - Derives business_id strictly from the cryptographic token claims.
    """
    try:
        return verify_widget_token(token)
    except WidgetTokenExpiredError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Widget token has expired.",
            headers={"WWW-Authenticate": "Bearer error=\"token_expired\""},
        ) from e
    except WidgetTokenInvalidSignatureError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid widget token signature.",
            headers={"WWW-Authenticate": "Bearer error=\"invalid_token\""},
        ) from e
    except WidgetTokenConfigurationError as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Widget authentication is misconfigured on the server.",
        ) from e
    except WidgetTokenError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Malformed or invalid widget token.",
            headers={"WWW-Authenticate": "Bearer error=\"invalid_token\""},
        ) from e


def verify_business_origin(
    candidate_origin: Optional[str],
    business: Business,
    is_preview: bool = False,
) -> None:
    """Verifies that the candidate origin is explicitly permitted for the business or preview.

    Raises:
        HTTPException 403: If origin is missing, malformed, or unauthorized.
    """
    if not candidate_origin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Missing or invalid request origin header.",
        )

    if is_preview:
        from app.core.widget_auth import validate_preview_origin

        if not validate_preview_origin(candidate_origin):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Origin is not authorized for preview.",
            )
    else:
        if not business.is_origin_allowed(candidate_origin):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Origin is not authorized for this business.",
            )


def _extract_raw_origin_header(request: Request) -> Optional[str]:
    """Extracts the raw Origin header without falling back to Referer."""
    raw_origin = request.headers.get("Origin")
    if raw_origin is None and hasattr(request.headers, "items"):
        for header_name, header_value in request.headers.items():
            if isinstance(header_name, str) and header_name.lower() == "origin":
                return header_value
    return raw_origin


async def get_verified_widget_business(
    request: Request,
    payload: WidgetTokenPayload = Depends(get_verified_widget_payload),
    db: AsyncSession = Depends(get_db),
) -> Business:
    """Resolves and authorizes the Business tenant for a widget request.

    Security guarantees:
    - Resolves business strictly from the verified token's business_id claim.
    - Verifies the business exists and is active.
    - For public tokens (is_preview=False):
      - Enforces payload.token_version == business.widget_token_version (HTTP 401 on mismatch).
      - Normalizes incoming Origin strictly (no Referer fallback) and requires exact match
        against payload.origin (HTTP 403 on mismatch or missing/invalid Origin).
      - Verifies the origin remains in business.allowed_origins (HTTP 403 if removed/disallowed).
    - For preview tokens (is_preview=True):
      - Preserves trusted dashboard-origin validation without checking token_version or allowed_origins.
    - Never trusts an unverified client-supplied business ID.
    """
    business = await business_repository.get_by_id(
        db=db,
        business_id=payload.business_id,
        only_active=True,
    )
    if business is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Business not found or inactive.",
        )

    if payload.is_preview:
        if payload.user_id is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Preview token is missing required user identity.",
                headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
            )
        preview_user = await user_repository.get_by_id(db, payload.user_id)
        if preview_user is None or not preview_user.is_active:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Preview user account is inactive or no longer valid.",
                headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
            )
        membership = await business_repository.get_membership(
            db,
            business_id=business.id,
            user_id=payload.user_id,
        )
        if membership is None or membership.role not in (
            MemberRole.OWNER.value,
            MemberRole.ADMIN.value,
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="User is no longer authorized for chat preview.",
            )
        candidate_origin = get_widget_origin(request)
        verify_business_origin(candidate_origin, business, is_preview=True)
        return business

    # Public widget token authorization: fail closed on missing/invalid/revoked version
    if (
        payload.token_version is None
        or type(payload.token_version) is not int
        or payload.token_version < 1
        or payload.token_version != business.widget_token_version
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Widget token has been revoked or is no longer valid.",
            headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
        )

    # Normalize incoming Origin directly (never fall back to Referer) and enforce environment origin policy
    raw_origin = _extract_raw_origin_header(request)
    normalized_request_origin = normalize_origin(raw_origin)
    if not normalized_request_origin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Missing or invalid request origin header.",
        )

    policy_request_origin = validate_public_origin_policy(normalized_request_origin)
    if not policy_request_origin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Origin is not authorized for this business or widget token.",
        )

    # Enforce exact match between incoming policy-validated Origin and signed JWT origin claim
    normalized_token_origin = validate_public_origin_policy(payload.origin)
    if (
        not normalized_token_origin
        or payload.origin != normalized_token_origin
        or policy_request_origin != normalized_token_origin
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Origin is not authorized for this business or widget token.",
        )

    # Public hosted shareable links must originate from a trusted first-party frontend origin;
    # third-party embeds must match the business's explicit allowed_origins list.
    if payload.is_hosted_link:
        verify_business_origin(policy_request_origin, business, is_preview=True)
    else:
        verify_business_origin(policy_request_origin, business, is_preview=False)

    return business


@dataclass(frozen=True)
class VerifiedWidgetContext:
    """Verified business tenant and JWT claims derived from a single widget request."""

    business: Business
    payload: WidgetTokenPayload

    @property
    def verified_user_id(self) -> Optional[uuid.UUID]:
        """Returns the signed preview user_id strictly for preview tokens; always None for public tokens."""
        if self.payload.is_preview:
            return self.payload.user_id
        return None


async def get_verified_widget_context(
    business: Business = Depends(get_verified_widget_business),
    payload: WidgetTokenPayload = Depends(get_verified_widget_payload),
) -> VerifiedWidgetContext:
    """Resolves verified Business and WidgetTokenPayload using FastAPI per-request dependency caching."""
    return VerifiedWidgetContext(business=business, payload=payload)
