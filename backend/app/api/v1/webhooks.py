"""Public HTTPS webhook endpoints for Meta WhatsApp Business Cloud API (Phase 11 Stage 3)."""

import json
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import PlainTextResponse
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.logging import logger
from app.core.rate_limit import (
    enforce_whatsapp_webhook_rate_limit,
    enforce_whatsapp_webhook_verify_rate_limit,
)
from app.core.whatsapp_security import (
    WHATSAPP_SIGNATURE_HEADER,
    read_bounded_raw_body,
    verify_whatsapp_challenge,
    verify_whatsapp_signature,
)
from app.schemas.whatsapp_webhook import (
    WhatsAppWebhookAckResponse,
    WhatsAppWebhookPayload,
)
from app.services.whatsapp_webhook_service import (
    WhatsAppWebhookService,
    whatsapp_webhook_service,
)

router = APIRouter()


@router.get(
    "/whatsapp",
    response_class=PlainTextResponse,
    status_code=status.HTTP_200_OK,
    summary="Meta WhatsApp webhook verification endpoint",
)
async def verify_whatsapp_webhook(
    request: Request,
    hub_mode: Optional[str] = Query(default=None, alias="hub.mode"),
    hub_verify_token: Optional[str] = Query(default=None, alias="hub.verify_token"),
    hub_challenge: Optional[str] = Query(default=None, alias="hub.challenge"),
) -> PlainTextResponse:
    """Validate Meta `hub.mode` and `hub.verify_token` and echo `hub.challenge`."""
    await enforce_whatsapp_webhook_verify_rate_limit(request)
    challenge = verify_whatsapp_challenge(
        mode=hub_mode,
        verify_token=hub_verify_token,
        challenge=hub_challenge,
    )
    return PlainTextResponse(content=challenge, status_code=status.HTTP_200_OK)


@router.post(
    "/whatsapp",
    response_model=WhatsAppWebhookAckResponse,
    status_code=status.HTTP_200_OK,
    summary="Receive signed Meta WhatsApp webhook events",
)
async def receive_whatsapp_webhook(
    request: Request,
    db: AsyncSession = Depends(get_db),
    service: WhatsAppWebhookService = Depends(lambda: whatsapp_webhook_service),
) -> WhatsAppWebhookAckResponse:
    """Enforce IP rate limit, verify HMAC-SHA256 signature over raw bytes, and persist deduplicated events."""
    await enforce_whatsapp_webhook_rate_limit(request)

    raw_body = await read_bounded_raw_body(request)

    verify_whatsapp_signature(
        raw_body=raw_body,
        signature_header=request.headers.get(WHATSAPP_SIGNATURE_HEADER),
    )

    try:
        decoded_body = raw_body.decode("utf-8")
        raw_json = json.loads(decoded_body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.warning("Rejected WhatsApp webhook POST with invalid UTF-8 or malformed JSON.")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Malformed webhook JSON payload.",
        ) from exc

    try:
        payload = WhatsAppWebhookPayload.model_validate(raw_json)
    except ValidationError as exc:
        logger.warning("Rejected WhatsApp webhook POST due to schema validation failure.")
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid WhatsApp webhook payload structure.",
        ) from exc

    arq_pool = getattr(request.app.state, "arq_pool", None)
    return await service.process_verified_webhook(db, payload=payload, arq_pool=arq_pool)
