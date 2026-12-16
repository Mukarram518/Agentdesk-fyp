"""Internal Server-to-Server Widget Endpoints (Phase 7B.1.4).

Serves authenticated server-to-server configuration requests from Next.js Proxy
while keeping browser-facing public CORS disabled and isolating rate limits per widget.
"""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import ChatDisabledError
from app.core.internal_auth import (
    INTERNAL_NONCE_HEADER,
    INTERNAL_SIGNATURE_HEADER,
    INTERNAL_TIMESTAMP_HEADER,
    verify_internal_widget_config_request,
)
from app.core.logging import logger
from app.core.rate_limit import (
    enforce_internal_hosted_chat_session_rate_limit,
    enforce_internal_widget_embed_config_rate_limit,
)
from app.schemas.chat import (
    InternalHostedSessionRequest,
    PublicWidgetEmbedConfigResponse,
    PublicWidgetSessionResponse,
)
from app.services.chat_service import (
    ChatService,
    WidgetBusinessNotFoundError,
    WidgetOriginNotAllowedError,
    chat_service,
)

router = APIRouter(include_in_schema=False)


@router.get(
    "/embed-config",
    response_model=PublicWidgetEmbedConfigResponse,
    status_code=status.HTTP_200_OK,
    include_in_schema=False,
    summary="Internal authenticated widget embed configuration endpoint",
)
async def get_internal_widget_embed_config(
    request: Request,
    public_widget_id: uuid.UUID = Query(
        ...,
        description="Non-secret public widget UUID identifying the target business widget.",
    ),
    db: AsyncSession = Depends(get_db),
    service: ChatService = Depends(lambda: chat_service),
) -> PublicWidgetEmbedConfigResponse:
    """Returns sanitized public widget configuration for authenticated Next.js Proxy calls.

    Execution & Security Sequence:
    1. Verify internal HMAC-SHA256 signature, +/-60s timestamp window, and atomic Redis nonce.
    2. Enforce internal per-widget atomic Redis rate limit (120/60s, no shared server IP bucket).
    3. Delegate sanitized configuration lookup strictly to ChatService.get_public_embed_config().
    """
    await verify_internal_widget_config_request(
        public_widget_id=public_widget_id,
        timestamp_header=request.headers.get(INTERNAL_TIMESTAMP_HEADER),
        nonce_header=request.headers.get(INTERNAL_NONCE_HEADER),
        signature_header=request.headers.get(INTERNAL_SIGNATURE_HEADER),
        method=request.method,
        path=request.url.path,
    )

    await enforce_internal_widget_embed_config_rate_limit(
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
        logger.error(
            f"Unexpected error retrieving internal widget embed config: {exc}",
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred while retrieving widget configuration.",
        ) from exc


@router.post(
    "/hosted-session",
    response_model=PublicWidgetSessionResponse,
    status_code=status.HTTP_200_OK,
    include_in_schema=False,
    summary="Internal authenticated hosted public chat session endpoint",
)
async def create_internal_hosted_chat_session(
    request: Request,
    payload: InternalHostedSessionRequest,
    db: AsyncSession = Depends(get_db),
    service: ChatService = Depends(lambda: chat_service),
) -> PublicWidgetSessionResponse:
    """Issues a short-lived public chat JWT for AgentDesk's hosted /chat/{id} link."""
    await verify_internal_widget_config_request(
        public_widget_id=payload.public_widget_id,
        timestamp_header=request.headers.get(INTERNAL_TIMESTAMP_HEADER),
        nonce_header=request.headers.get(INTERNAL_NONCE_HEADER),
        signature_header=request.headers.get(INTERNAL_SIGNATURE_HEADER),
        method=request.method,
        path=request.url.path,
    )

    await enforce_internal_hosted_chat_session_rate_limit(
        public_widget_id=payload.public_widget_id,
    )

    try:
        return await service.create_hosted_chat_session(
            db=db,
            public_widget_id=payload.public_widget_id,
            origin=payload.origin,
            previous_token=payload.previous_token,
        )
    except WidgetBusinessNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc.message or "Widget not found or inactive."),
        ) from exc
    except (WidgetOriginNotAllowedError, ChatDisabledError) as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc.message or "Public chat session is not authorized."),
        ) from exc
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(
            f"Unexpected error creating hosted public chat session: {exc}",
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred while initializing the chat session.",
        ) from exc
