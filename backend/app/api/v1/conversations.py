"""Authenticated, owner-restricted Conversation History API routes (Phase 13)."""

from datetime import datetime
from typing import Optional, Tuple
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.business import require_business_owner
from app.core.database import get_db
from app.core.logging import logger
from app.models.business import Business
from app.models.business_member import BusinessMember
from app.schemas.conversation import (
    ConversationDetailResponse,
    ConversationFilterParams,
    ConversationListResponse,
    ConversationMessageFilterParams,
    ConversationMessagesResponse,
    ConversationSortField,
    ConversationSortOrder,
)
from app.services.conversation_service import (
    ConversationNotFoundError,
    ConversationValidationError,
    conversation_service,
)

router = APIRouter()


def get_conversation_list_filters(
    channel: Optional[str] = Query(
        default=None,
        description="Filter by channel ('web', 'whatsapp', 'voice').",
    ),
    language: Optional[str] = Query(
        default=None,
        description="Filter by conversation language ('en', 'ur', 'mixed').",
    ),
    status_param: Optional[str] = Query(
        default=None,
        alias="status",
        description="Filter by status ('active', 'completed', 'abandoned', 'failed').",
    ),
    q: Optional[str] = Query(
        default=None,
        description="Search across conversation messages, summary, and linked customer/lead/appointment.",
    ),
    date_from: Optional[datetime] = Query(
        default=None,
        description="Inclusive lower bound for conversation start timestamp (ISO-8601).",
    ),
    date_to: Optional[datetime] = Query(
        default=None,
        description="Inclusive upper bound for conversation start timestamp (ISO-8601).",
    ),
    sort: str = Query(
        default=ConversationSortField.STARTED_AT.value,
        description="Allowlisted sort field ('started_at', 'created_at', 'updated_at').",
    ),
    order: str = Query(
        default=ConversationSortOrder.DESC.value,
        description="Sort direction ('asc' or 'desc').",
    ),
    limit: int = Query(
        default=20,
        description="Maximum conversations per page (1-100).",
    ),
    offset: int = Query(
        default=0,
        description="Pagination offset (>= 0).",
    ),
) -> ConversationFilterParams:
    """Builds and validates tenant conversation list filter parameters."""
    try:
        return ConversationFilterParams(
            channel=channel,
            language=language,
            status=status_param,
            q=q,
            date_from=date_from,
            date_to=date_to,
            sort=sort,
            order=order,
            limit=limit,
            offset=offset,
        )
    except (ValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid conversation query filter or pagination parameters.",
        ) from exc


def get_conversation_message_filters(
    limit: int = Query(
        default=50,
        description="Maximum messages per page (1-100).",
    ),
    offset: int = Query(
        default=0,
        description="Pagination offset (>= 0).",
    ),
) -> ConversationMessageFilterParams:
    """Builds and validates pagination parameters for message transcript queries."""
    try:
        return ConversationMessageFilterParams(limit=limit, offset=offset)
    except (ValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid message pagination parameters.",
        ) from exc


@router.get(
    "",
    response_model=ConversationListResponse,
    status_code=status.HTTP_200_OK,
    summary="List conversations for the authenticated business",
)
async def list_conversations(
    filters: ConversationFilterParams = Depends(get_conversation_list_filters),
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> ConversationListResponse:
    """Returns paginated, filtered conversations belonging strictly to the owner's business."""
    business, _ = business_and_member
    try:
        return await conversation_service.list_conversations(
            db,
            business_id=business.id,
            filters=filters,
        )
    except HTTPException:
        raise
    except (ConversationValidationError, ValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid conversation filter parameters.",
        ) from exc
    except Exception as exc:
        logger.warning(
            "Failed listing conversations business_id=%s error_type=%s",
            business.id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to retrieve conversation history right now.",
        ) from exc


@router.get(
    "/{conversation_id}",
    response_model=ConversationDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve a conversation with its metadata and chronological messages",
)
async def get_conversation(
    conversation_id: uuid.UUID,
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> ConversationDetailResponse:
    """Returns conversation detail strictly scoped to the owner's business (404 on missing/cross-tenant)."""
    business, _ = business_and_member
    try:
        return await conversation_service.get_conversation_detail(
            db,
            business_id=business.id,
            conversation_id=conversation_id,
        )
    except HTTPException:
        raise
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found.",
        ) from exc
    except (ConversationValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid conversation identifier.",
        ) from exc
    except Exception as exc:
        logger.warning(
            "Failed retrieving conversation_id=%s business_id=%s error_type=%s",
            conversation_id,
            business.id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to retrieve conversation details right now.",
        ) from exc


@router.get(
    "/{conversation_id}/messages",
    response_model=ConversationMessagesResponse,
    status_code=status.HTTP_200_OK,
    summary="List chronological messages inside a tenant-owned conversation",
)
async def get_conversation_messages(
    conversation_id: uuid.UUID,
    pagination: ConversationMessageFilterParams = Depends(get_conversation_message_filters),
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> ConversationMessagesResponse:
    """Returns paginated chronological messages strictly scoped to the owner's business."""
    business, _ = business_and_member
    try:
        return await conversation_service.list_conversation_messages(
            db,
            business_id=business.id,
            conversation_id=conversation_id,
            limit=pagination.limit,
            offset=pagination.offset,
        )
    except HTTPException:
        raise
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found.",
        ) from exc
    except (ConversationValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid conversation message query parameters.",
        ) from exc
    except Exception as exc:
        logger.warning(
            "Failed retrieving conversation messages conversation_id=%s business_id=%s error_type=%s",
            conversation_id,
            business.id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to retrieve conversation messages right now.",
        ) from exc
