"""Controlled Lead capture and update tools exposed exclusively to LeadAgent (Phase 8.3)."""

from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.logging import logger
from app.orchestrator.schemas import AgentType
from app.repositories.lead_repository import (
    CrossTenantConversationError,
    DuplicateLeadError,
)
from app.services.lead_scoring import LeadQualificationSignals
from app.services.lead_service import (
    LeadAgentDisabledError,
    LeadInsufficientInformationError,
    LeadNotFoundError,
    LeadService,
    LeadValidationError,
    lead_service as default_lead_service,
)
from app.tools.base import BaseTool, ToolExecutionContext, ToolResult


def _validate_bool_signal(value: Any, *, field_name: str, allow_none: bool) -> Optional[bool]:
    if value is None and allow_none:
        return None
    if not isinstance(value, bool):
        raise ValueError(f"Field '{field_name}' must be a boolean.")
    return value


class CreateLeadArgs(BaseModel):
    """Strict arguments for capturing a qualified prospective lead.

    Security guarantees:
    - `extra='forbid'` rejects `business_id`, `conversation_id`, `score`,
      `classification`, `status`, and any unexpected fields.
    - `business_id`, `conversation_id`, and `source_channel` are derived solely
      from trusted `ToolExecutionContext`.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: Optional[str] = Field(
        default=None,
        max_length=255,
        description="Customer's name if provided in the conversation.",
    )
    contact: Optional[str] = Field(
        default=None,
        max_length=255,
        description="Customer's valid phone number or email address.",
    )
    need: Optional[str] = Field(
        default=None,
        max_length=4000,
        description="Clear summary of the customer's business need or requested service.",
    )
    explicit_buy_intent: bool = Field(
        default=False,
        description="True if the customer explicitly expressed intent to buy, subscribe, or proceed.",
    )
    asked_pricing_or_quote: bool = Field(
        default=False,
        description="True if the customer asked about pricing, fees, packages, or a quotation.",
    )
    requested_callback: bool = Field(
        default=False,
        description="True if the customer requested a phone call, WhatsApp reply, or team follow-up.",
    )
    urgency_or_timeline: bool = Field(
        default=False,
        description="True if the customer mentioned an urgent need or target start timeline.",
    )

    @field_validator(
        "explicit_buy_intent",
        "asked_pricing_or_quote",
        "requested_callback",
        "urgency_or_timeline",
        mode="before",
    )
    @classmethod
    def validate_signals(cls, value: Any, info) -> bool:
        checked = _validate_bool_signal(value, field_name=info.field_name, allow_none=False)
        assert checked is not None
        return checked


class UpdateLeadArgs(BaseModel):
    """Strict arguments for updating an existing lead with newly gathered details.

    Security guarantees:
    - `extra='forbid'` rejects `lead_id`, `business_id`, `conversation_id`, `score`,
      `classification`, `status`, and any unexpected fields.
    - Target scope is always verified against trusted `context.business_id` and
      `context.conversation_id`.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: Optional[str] = Field(
        default=None,
        max_length=255,
        description="Updated or newly learned customer name.",
    )
    contact: Optional[str] = Field(
        default=None,
        max_length=255,
        description="Updated or newly learned valid phone number or email address.",
    )
    need: Optional[str] = Field(
        default=None,
        max_length=4000,
        description="Updated or enriched customer requirement summary.",
    )
    explicit_buy_intent: Optional[bool] = Field(
        default=None,
        description="Set True when explicit purchase intent is observed.",
    )
    asked_pricing_or_quote: Optional[bool] = Field(
        default=None,
        description="Set True when pricing or quotation inquiry is observed.",
    )
    requested_callback: Optional[bool] = Field(
        default=None,
        description="Set True when a callback or sales follow-up request is observed.",
    )
    urgency_or_timeline: Optional[bool] = Field(
        default=None,
        description="Set True when urgency or a concrete timeline is observed.",
    )

    @field_validator(
        "explicit_buy_intent",
        "asked_pricing_or_quote",
        "requested_callback",
        "urgency_or_timeline",
        mode="before",
    )
    @classmethod
    def validate_optional_signals(cls, value: Any, info) -> Optional[bool]:
        return _validate_bool_signal(value, field_name=info.field_name, allow_none=True)


def _lead_error_result(exc: Exception) -> ToolResult:
    """Maps domain exceptions to concise, non-leaking ToolResult failure responses."""
    if isinstance(exc, LeadAgentDisabledError):
        return ToolResult(
            success=False,
            error="Lead capture is currently disabled for this business.",
            error_code="LEAD_AGENT_DISABLED",
        )
    if isinstance(exc, LeadInsufficientInformationError):
        return ToolResult(
            success=False,
            data={"missing_details": exc.missing_details},
            error=str(exc),
            error_code="INSUFFICIENT_LEAD_DETAILS",
        )
    if isinstance(exc, LeadNotFoundError):
        return ToolResult(
            success=False,
            error="No matching lead exists yet for this conversation.",
            error_code="LEAD_NOT_FOUND",
        )
    if isinstance(exc, CrossTenantConversationError):
        return ToolResult(
            success=False,
            error="The active conversation could not be verified for this business.",
            error_code="CONVERSATION_OWNERSHIP_ERROR",
        )
    if isinstance(exc, DuplicateLeadError):
        return ToolResult(
            success=False,
            error="A lead already exists for this conversation. Use update_lead instead.",
            error_code="DUPLICATE_LEAD",
        )
    if isinstance(exc, LeadValidationError):
        return ToolResult(
            success=False,
            error=str(exc),
            error_code="LEAD_VALIDATION_ERROR",
        )
    logger.error(f"Unexpected lead tool failure: {type(exc).__name__}: {exc}", exc_info=True)
    return ToolResult(
        success=False,
        error="Unable to process lead details right now.",
        error_code="LEAD_TOOL_ERROR",
    )


class CreateLeadTool(BaseTool):
    """Controlled tool to capture or reuse a qualified lead for the active conversation."""

    name = "create_lead"
    description = (
        "Capture a qualified prospective customer lead once valid contact details (phone or email) "
        "and a clear need or strong buying/callback/timeline intent have been gathered. "
        "Do not call for simple pricing questions when contact or need is missing."
    )
    args_schema = CreateLeadArgs

    def __init__(self, service: Optional[LeadService] = None) -> None:
        self.service = service or default_lead_service

    async def execute(
        self,
        args: BaseModel,
        context: ToolExecutionContext,
    ) -> ToolResult:
        if context.agent_type != AgentType.LEAD:
            return ToolResult(
                success=False,
                error="Lead tools are authorized only for the Lead Agent.",
                error_code="TOOL_UNAUTHORIZED",
            )

        validated = args if isinstance(args, CreateLeadArgs) else CreateLeadArgs.model_validate(args)
        signals = LeadQualificationSignals(
            has_name=bool(validated.name),
            has_contact=bool(validated.contact),
            has_need=bool(validated.need),
            explicit_buy_intent=validated.explicit_buy_intent,
            asked_pricing_or_quote=validated.asked_pricing_or_quote,
            requested_callback=validated.requested_callback,
            urgency_or_timeline=validated.urgency_or_timeline,
        )

        try:
            op_result = await self.service.create_lead(
                db=context.db,
                business_id=context.business_id,
                conversation_id=context.conversation_id,
                name=validated.name,
                contact=validated.contact,
                need=validated.need,
                signals=signals,
                source_channel=context.channel.value,
                reuse_existing=True,
                arq_pool=context.arq_pool,
            )
        except (
            LeadAgentDisabledError,
            LeadInsufficientInformationError,
            LeadNotFoundError,
            CrossTenantConversationError,
            DuplicateLeadError,
            LeadValidationError,
        ) as exc:
            return _lead_error_result(exc)

        lead = op_result.lead
        action_label = (
            "reused and updated existing lead"
            if op_result.reused_existing
            else "created new lead"
        )
        return ToolResult(
            success=True,
            data={
                "lead_id": str(lead.id),
                "conversation_id": str(lead.conversation_id) if lead.conversation_id else None,
                "name": lead.name,
                "contact": lead.contact,
                "need": lead.need,
                "score": lead.score,
                "status": lead.status,
                "buying_signals": list(lead.buying_signals or []),
                "created": op_result.created,
                "reused_existing": op_result.reused_existing,
            },
            formatted_text=(
                f"Lead saved ({action_label}): lead_id={lead.id}, "
                f"score={lead.score}, status={lead.status}."
            ),
            metadata={"lead_id": str(lead.id), "created": op_result.created},
        )


class UpdateLeadTool(BaseTool):
    """Controlled tool to enrich or update an existing lead for the active conversation."""

    name = "update_lead"
    description = (
        "Update an existing lead for the current conversation with newly shared customer "
        "details (name, valid phone/email contact, or need) or newly observed buying signals."
    )
    args_schema = UpdateLeadArgs

    def __init__(self, service: Optional[LeadService] = None) -> None:
        self.service = service or default_lead_service

    async def execute(
        self,
        args: BaseModel,
        context: ToolExecutionContext,
    ) -> ToolResult:
        if context.agent_type != AgentType.LEAD:
            return ToolResult(
                success=False,
                error="Lead tools are authorized only for the Lead Agent.",
                error_code="TOOL_UNAUTHORIZED",
            )

        if context.conversation_id is None:
            return ToolResult(
                success=False,
                error="An active conversation is required to update a lead.",
                error_code="LEAD_NOT_FOUND",
            )

        validated = args if isinstance(args, UpdateLeadArgs) else UpdateLeadArgs.model_validate(args)
        signals = LeadQualificationSignals(
            has_name=bool(validated.name),
            has_contact=bool(validated.contact),
            has_need=bool(validated.need),
            explicit_buy_intent=bool(validated.explicit_buy_intent),
            asked_pricing_or_quote=bool(validated.asked_pricing_or_quote),
            requested_callback=bool(validated.requested_callback),
            urgency_or_timeline=bool(validated.urgency_or_timeline),
        )

        try:
            op_result = await self.service.update_lead(
                db=context.db,
                business_id=context.business_id,
                conversation_id=context.conversation_id,
                name=validated.name,
                contact=validated.contact,
                need=validated.need,
                signals=signals,
            )
        except (
            LeadAgentDisabledError,
            LeadInsufficientInformationError,
            LeadNotFoundError,
            CrossTenantConversationError,
            DuplicateLeadError,
            LeadValidationError,
        ) as exc:
            return _lead_error_result(exc)

        lead = op_result.lead
        return ToolResult(
            success=True,
            data={
                "lead_id": str(lead.id),
                "conversation_id": str(lead.conversation_id) if lead.conversation_id else None,
                "name": lead.name,
                "contact": lead.contact,
                "need": lead.need,
                "score": lead.score,
                "status": lead.status,
                "buying_signals": list(lead.buying_signals or []),
                "created": False,
                "reused_existing": False,
            },
            formatted_text=(
                f"Lead updated: lead_id={lead.id}, score={lead.score}, status={lead.status}."
            ),
            metadata={"lead_id": str(lead.id), "created": False},
        )


__all__ = [
    "CreateLeadArgs",
    "CreateLeadTool",
    "UpdateLeadArgs",
    "UpdateLeadTool",
]
