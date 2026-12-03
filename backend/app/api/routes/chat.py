"""AgentDesk Web Chat API Routes (Phase 7 - Step 5F).

Provides public chat endpoint for embeddable web chat widgets:
- POST /api/v1/chat/messages: Submits a chat message turn with verified widget token.

Security guarantees:
- Derives tenant identity strictly from verified widget authentication claims.
- Accepts tokens exclusively via headers (X-Widget-Token or Authorization: Bearer).
- Rejects tokens supplied in query parameters with HTTP 401.
- Enforces Origin header validation for POST requests with HTTP 403 (no Referer fallback).
- Rejects unauthorized origins with HTTP 403.
- Enforces turnkey request idempotency and distributed lock coordination via ChatService.
- Safe error mapping (404 for missing conversations, 503 for lock/Redis issues, 500 for unexpected).
- Zero leakage of internal prompts, RAG sources, provider metadata, or credentials.
"""

import logging
from datetime import datetime, timezone, timedelta
from typing import Optional
import uuid
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.widget import (
    VerifiedWidgetContext,
    _extract_raw_origin_header,
    get_verified_widget_business,
    get_verified_widget_context,
)
from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import ChatDisabledError, ServiceUnavailableError
from app.core.rate_limit import (
    enforce_chat_message_rate_limit,
    enforce_preview_token_rate_limit,
    enforce_public_widget_embed_config_rate_limit,
    enforce_public_widget_session_rate_limit,
)
from app.core.widget_auth import (
    WidgetTokenConfigurationError,
    generate_widget_token,
    normalize_origin,
)
from app.models.business import Business
from app.models.business_member import MemberRole
from app.models.user import User
from app.schemas.chat import (
    ChatMessageRequest,
    ChatMessageResponse,
    ChatPreviewTokenRequest,
    ChatPreviewTokenResponse,
    PublicWidgetEmbedConfigResponse,
    PublicWidgetSessionRequest,
    PublicWidgetSessionResponse,
)
from app.services.business_service import business_service
from app.services.chat_service import (
    ChatLeaseLostError,
    ChatLockTimeoutError,
    ChatService,
    chat_service,
    ConversationNotFoundError,
    WidgetBusinessNotFoundError,
    WidgetOriginNotAllowedError,
)

logger = logging.getLogger(__name__)

router = APIRouter()


# =====================================================================
# Strict Widget Security Dependency Composition
# =====================================================================

def enforce_widget_request_security(request: Request) -> None:
    """Enforces chat-specific widget transport and origin constraints.

    Guarantees:
    1. Rejects widget tokens supplied in query parameters with HTTP 401.
    2. Requires widget tokens strictly via approved request headers:
       - Primary: X-Widget-Token: <token>
       - Secondary: Authorization: Bearer <token>
    3. Requires explicit, non-empty Origin header on POST requests with HTTP 403 (no Referer fallback).
    """
    # 1. Reject tokens in query parameters
    if "widget_token" in request.query_params:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Widget token in query parameter is not allowed. Tokens must be sent via headers.",
            headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
        )

    # 2. Enforce token from approved headers only (reject if missing from headers)
    header_token = request.headers.get("X-Widget-Token")
    if not (header_token and header_token.strip()):
        auth_header = request.headers.get("Authorization", "").strip()
        parts = auth_header.split(None, 1)
        if not (len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip()):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing widget authentication token in request headers.",
                headers={"WWW-Authenticate": 'Bearer error="missing_token"'},
            )

    # 3. Require explicit, non-empty Origin header (disallow Referer fallback)
    origin = request.headers.get("Origin")
    if not origin or not origin.strip():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Missing or invalid request origin header.",
        )


async def get_chat_widget_business(
    _: None = Depends(enforce_widget_request_security),
    business: Business = Depends(get_verified_widget_business),
) -> Business:
    """Authenticates and authorizes the Business tenant for web chat turns.

    Composes:
    - enforce_widget_request_security: Rejects query-string tokens and enforces Origin header.
    - get_verified_widget_business: Validates cryptographic JWT claims, resolves the active
      business tenant, and authorizes the origin against allowed_origins.
    """
    return business


async def get_chat_widget_context(
    _: None = Depends(enforce_widget_request_security),
    context: VerifiedWidgetContext = Depends(get_verified_widget_context),
) -> VerifiedWidgetContext:
    """Authenticates and authorizes the Business tenant and verified claims for web chat turns."""
    return context


# =====================================================================
# Preview Token Endpoint
# =====================================================================

@router.post(
    "/preview-token",
    response_model=ChatPreviewTokenResponse,
    status_code=status.HTTP_200_OK,
    summary="Issue short-lived widget preview token for dashboard chat preview",
)
async def create_preview_token(
    request: Request,
    payload: Optional[ChatPreviewTokenRequest] = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ChatPreviewTokenResponse:
    """Issues a short-lived widget preview token for authenticated business owners and admins.

    Security Guarantees:
    - Authenticates strictly via user session (get_current_user).
    - Resolves business and membership via business_service.get_current_user_business().
    - Never trusts payload.business_id: verifies caller is an active member with owner/admin role.
    - Rejects regular 'member' role with HTTP 403.
    - Enforces atomic Redis rate limits (client IP, user.id, business.id) after authorization.
    - Generates signed HMAC token with is_preview=True and short expiration.
    - Never logs or exposes the signing secret or complete raw token.
    """
    target_business_id = payload.business_id if payload else None

    # Resolve business and membership using existing business_service
    result = await business_service.get_current_user_business(
        db=db,
        user_id=user.id,
        business_id=target_business_id,
    )
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Business not found or access denied.",
        )

    business, membership = result

    # Check authorized roles: owner and admin only (reject regular members)
    if membership.role not in (MemberRole.OWNER.value, MemberRole.ADMIN.value):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only business owners and admins are authorized to obtain preview tokens.",
        )

    await enforce_preview_token_rate_limit(
        request=request,
        user_id=user.id,
        business_id=business.id,
    )

    # Calculate expiration and issue preview token
    settings = get_settings()
    validity_minutes = settings.WIDGET_TOKEN_EXPIRE_MINUTES or 15
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(minutes=validity_minutes)

    token = generate_widget_token(
        business_id=business.id,
        expire_minutes=validity_minutes,
        issued_at=now,
        is_preview=True,
        user_id=user.id,
    )

    logger.info(
        f"Issued chat preview token for business_id={business.id} "
        f"to user_id={user.id} role={membership.role}"
    )

    return ChatPreviewTokenResponse(
        token=token,
        expires_at=expires_at,
    )


# =====================================================================
# Public Widget Session Exchange Endpoint (Phase 7A.2.3)
# =====================================================================


@router.post(
    "/widget/session",
    response_model=PublicWidgetSessionResponse,
    status_code=status.HTTP_200_OK,
    summary="Exchange public_widget_id for an origin-bound public widget JWT",
)
async def create_public_widget_session(
    payload: PublicWidgetSessionRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    service: ChatService = Depends(lambda: chat_service),
) -> PublicWidgetSessionResponse:
    """Exchanges a non-secret public_widget_id and verified Origin for a public widget JWT.

    Security Guarantees:
    - Enforces atomic Redis rate limits by client IP and public_widget_id (fail-closed HTTP 503).
    - Requires a valid, non-empty HTTP Origin header without falling back to Referer (HTTP 403).
    - Rejects Origin: null, wildcards, paths, queries, fragments, and non-HTTP schemes.
    - Delegates business lookup, allowed_origins verification, chat_enabled check, and JWT issuance
      to ChatService.create_public_widget_session().
    - Never exposes internal exceptions or signing secrets.
    """
    await enforce_public_widget_session_rate_limit(
        request=request,
        public_widget_id=payload.public_widget_id,
    )

    raw_origin = _extract_raw_origin_header(request)
    normalized_origin = normalize_origin(raw_origin)
    if not normalized_origin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Missing or invalid request origin header.",
        )

    try:
        return await service.create_public_widget_session(
            db=db,
            public_widget_id=payload.public_widget_id,
            origin=normalized_origin,
        )
    except WidgetBusinessNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc.message or "Widget not found or inactive."),
        ) from exc
    except (WidgetOriginNotAllowedError, ChatDisabledError) as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc.message or "Widget session request is not authorized."),
        ) from exc
    except WidgetTokenConfigurationError as exc:
        logger.error(f"Widget token configuration error during session issuance: {exc}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Widget authentication is misconfigured on the server.",
        ) from exc
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(f"Unexpected error creating public widget session: {exc}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred while creating the widget session.",
        ) from exc


# =====================================================================
# Public Widget Embed Configuration Endpoint (Phase 7B.1.1)
# =====================================================================


@router.get(
    "/widget/embed-config",
    response_model=PublicWidgetEmbedConfigResponse,
    status_code=status.HTTP_200_OK,
    summary="Get sanitized public widget configuration for hosted iframe & CSP",
)
async def get_public_widget_embed_config(
    request: Request,
    public_widget_id: uuid.UUID = Query(
        ...,
        description="Non-secret public widget UUID identifying the target business widget.",
    ),
    db: AsyncSession = Depends(get_db),
    service: ChatService = Depends(lambda: chat_service),
) -> PublicWidgetEmbedConfigResponse:
    """Returns sanitized public configuration for a widget identifier.

    Security Guarantees:
    - Enforces atomic Redis rate limits (client IP 60/60s, widget 120/60s) before DB lookup.
    - Fails closed with sanitized HTTP 503 + Retry-After: 5 if Redis is unavailable.
    - Resolves active business strictly via public_widget_id (HTTP 404 when missing/inactive).
    - Never exposes business_id, public_widget_id, widget_token_version, secrets, or owner data.
    """
    await enforce_public_widget_embed_config_rate_limit(
        request=request,
        public_widget_id=public_widget_id,
    )

    try:
        return await service.get_public_embed_config(
            db=db,
            public_widget_id=public_widget_id,
        )
    except WidgetBusinessNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc.message or "Widget not found or inactive."),
        ) from exc
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(f"Unexpected error retrieving public widget embed config: {exc}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred while retrieving widget configuration.",
        ) from exc


# =====================================================================
# Chat Endpoint
# =====================================================================

@router.post(
    "/messages",
    response_model=ChatMessageResponse,
    status_code=status.HTTP_200_OK,
    summary="Submit a chat message turn via web chat widget",
)
async def send_chat_message(
    payload: ChatMessageRequest,
    request: Request,
    widget_context: VerifiedWidgetContext = Depends(get_chat_widget_context),
    db: AsyncSession = Depends(get_db),
    service: ChatService = Depends(lambda: chat_service),
) -> ChatMessageResponse:
    """Processes a conversational chat turn for an authenticated web chat widget.

    Coordinates:
    - Atomic multi-dimension Redis rate limiting before lock/DB/LLM execution
    - Distributed locking per (business_id, request_id)
    - Conversation creation or thread ownership validation
    - Idempotent user message persistence (Transaction 1)
    - Multi-agent AI Orchestration (non-transactional inference)
    - Lease-loss verification
    - Idempotent assistant reply persistence (Transaction 2)
    - Sanitized ChatMessageResponse matching documented public contract
    """
    business = widget_context.business
    verified_user_id = widget_context.verified_user_id
    verified_origin = (
        None if widget_context.payload.is_preview else widget_context.payload.origin
    )

    await enforce_chat_message_rate_limit(
        request=request,
        business_id=business.id,
        is_preview=widget_context.payload.is_preview,
        origin=verified_origin,
    )

    try:
        arq_pool = getattr(request.app.state, "arq_pool", None)
        response = await service.handle_chat_turn(
            db=db,
            business_id=business.id,
            request=payload,
            business=business,
            user_id=verified_user_id,
            arq_pool=arq_pool,
        )
        return response
    except ChatDisabledError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc.message or "Chat is currently disabled for this business."),
        ) from exc
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc.message or "Conversation not found or access denied."),
        ) from exc
    except (ChatLockTimeoutError, ChatLeaseLostError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc.message or "Chat coordination temporarily unavailable. Please retry shortly."),
            headers={"Retry-After": "2"},
        ) from exc
    except ServiceUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Chat service temporarily unavailable. Please retry shortly.",
            headers={"Retry-After": "5"},
        ) from exc
    except HTTPException:
        # Re-raise explicit HTTP exceptions without alteration
        raise
    except Exception as exc:
        logger.error(
            f"Unexpected error processing chat turn for business={business.id}: {exc}",
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred while processing your chat request.",
        ) from exc
