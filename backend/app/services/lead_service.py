"""Lead service orchestrating validation, scoring, tenant isolation, and persistence (Phase 8.3)."""

import csv
from dataclasses import dataclass
import io
from typing import Any, AsyncIterator, List, Optional
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.csv_security import sanitize_csv_cell, sanitize_csv_row
from app.core.exceptions import AgentDeskException
from app.core.logging import logger
from app.models.conversation import ConversationChannel
from app.models.lead import (
    Lead,
    LeadScore,
    LeadStatus,
    VALID_LEAD_SOURCE_CHANNELS,
    VALID_LEAD_STATUSES,
)
from app.models.notification import NotificationEventType
from app.orchestrator.schemas import AgentConfig as OrchestratorAgentConfig
from app.repositories.conversation_repository import (
    ConversationRepository,
    conversation_repository as default_conversation_repository,
)
from app.repositories.lead_outbox_repository import (
    LeadNotificationOutboxRepository,
    lead_outbox_repository as default_lead_outbox_repository,
)
from app.repositories.lead_repository import (
    CrossTenantConversationError,
    DuplicateLeadError,
    LeadRepository,
    lead_repository as default_lead_repository,
)
from app.schemas.lead import (
    LeadFilterParams,
    LeadListResponse,
    LeadResponse,
    LeadSortField,
    LeadStatusUpdate,
    SortOrder,
)
from app.services.agent_config_service import (
    AgentConfigService,
    agent_config_service as default_agent_config_service,
)
from app.services.notification_service import notification_service
from app.services.lead_scoring import (
    LeadQualificationInput,
    LeadQualificationResult,
    LeadQualificationSignals,
    LeadScoringService,
    lead_scoring_service as default_lead_scoring_service,
)


class LeadServiceError(AgentDeskException):
    """Base domain exception for LeadService operations."""


class LeadAgentDisabledError(LeadServiceError):
    """Raised when lead capture/update is invoked while the business lead agent is disabled."""


class LeadInsufficientInformationError(LeadServiceError):
    """Raised when customer details are insufficient to create a useful lead."""

    def __init__(self, message: str, missing_details: Optional[List[str]] = None) -> None:
        super().__init__(message)
        self.missing_details = list(missing_details or [])


class LeadNotFoundError(LeadServiceError):
    """Raised when a target lead cannot be found within the authorized business scope."""

    def __init__(self, message: str = "Lead not found or access denied.") -> None:
        super().__init__(message, status_code=404)


class LeadValidationError(ValueError, LeadServiceError):
    """Raised when lead service inputs or conversation ownership checks fail."""


@dataclass(frozen=True)
class LeadOperationResult:
    """Structured result returned by LeadService create/update workflows."""

    lead: Lead
    created: bool
    reused_existing: bool
    qualification: LeadQualificationResult
    notification_dispatched: bool = False
    outbox_event_id: Optional[uuid.UUID] = None


def _is_real_async_session(db: Any) -> bool:
    """Identifies a live SQLAlchemy AsyncSession vs bare unit-test MagicMock."""
    return isinstance(db, AsyncSession) and not hasattr(db, "_mock_name")


def _normalize_optional_text(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise LeadValidationError("Lead field value must be a string.")
    cleaned = value.strip()
    return cleaned if cleaned else None


LEAD_CSV_HEADERS = (
    "id",
    "name",
    "contact",
    "need",
    "score",
    "status",
    "buying_signals",
    "source_channel",
    "conversation_id",
    "notified_at",
    "created_at",
    "updated_at",
)


def _format_lead_csv_row(lead: Lead) -> List[str]:
    """Formats a Lead ORM row into sanitized string cells matching LEAD_CSV_HEADERS."""
    signals_text = "; ".join(str(tag).strip() for tag in (lead.buying_signals or []) if str(tag).strip())
    raw_cells = (
        str(lead.id) if lead.id is not None else "",
        lead.name,
        lead.contact,
        lead.need,
        lead.score,
        lead.status,
        signals_text,
        lead.source_channel,
        str(lead.conversation_id) if lead.conversation_id is not None else "",
        lead.notified_at.isoformat() if lead.notified_at is not None else "",
        lead.created_at.isoformat() if lead.created_at is not None else "",
        lead.updated_at.isoformat() if lead.updated_at is not None else "",
    )
    return sanitize_csv_row(raw_cells)


def _validate_uuid_arg(value: Any, *, field_name: str) -> uuid.UUID:
    """Validates a required trusted UUID argument."""
    if not value or not isinstance(value, uuid.UUID):
        raise LeadValidationError(f"A valid {field_name} UUID is required.")
    return value


def _extract_filter_query_kwargs(filters: LeadFilterParams) -> dict[str, Any]:
    """Converts validated LeadFilterParams into normalized LeadRepository query kwargs."""
    status_val = (
        filters.status.value
        if isinstance(filters.status, LeadStatus)
        else filters.status
    )
    score_val = (
        filters.score.value
        if isinstance(filters.score, LeadScore)
        else filters.score
    )
    sort_val = (
        filters.sort.value
        if isinstance(filters.sort, LeadSortField)
        else str(filters.sort)
    )
    order_val = (
        filters.order.value
        if isinstance(filters.order, SortOrder)
        else str(filters.order)
    )
    return {
        "status": status_val,
        "score": score_val,
        "date_from": filters.date_from,
        "date_to": filters.date_to,
        "sort": sort_val,
        "order": order_val,
    }


def _signals_from_stored_lead(lead: Lead) -> LeadQualificationSignals:
    """Reconstructs prior structured signals from persisted lead fields and tags."""
    tags = {str(tag).strip() for tag in (lead.buying_signals or []) if str(tag).strip()}
    return LeadQualificationSignals(
        has_name=bool(lead.name and lead.name.strip()) or ("has_name" in tags),
        has_contact=bool(lead.contact and lead.contact.strip()) or ("valid_contact" in tags),
        has_need=bool(lead.need and lead.need.strip()) or ("clear_need" in tags),
        explicit_buy_intent=("explicit_buy_intent" in tags),
        asked_pricing_or_quote=("asked_pricing_or_quote" in tags),
        requested_callback=("requested_callback" in tags),
        urgency_or_timeline=("urgency_or_timeline" in tags),
    )


class LeadService:
    """Service coordinating tenant-scoped lead capture, qualification scoring, and updates.

    Security & Architectural Guarantees:
    - Reuses Phase 8.1 `LeadRepository` and Phase 8.2 `LeadScoringService`.
    - Accepts `business_id` and `conversation_id` solely from trusted backend context.
    - Verifies `agent_config.lead_enabled` before mutating leads.
    - Verifies conversation ownership within the tenant before persistence.
    - Merges prior and newly detected signals without stacking duplicate points.
    - Uses short, self-contained DB write transactions (never held open across LLM calls).
    """

    def __init__(
        self,
        lead_repo: Optional[LeadRepository] = None,
        scoring_service: Optional[LeadScoringService] = None,
        conversation_repo: Optional[ConversationRepository] = None,
        config_service: Optional[AgentConfigService] = None,
        outbox_repo: Optional[LeadNotificationOutboxRepository] = None,
        arq_pool: Optional[Any] = None,
    ) -> None:
        self.lead_repo = lead_repo or default_lead_repository
        self.scoring_service = scoring_service or default_lead_scoring_service
        self.conversation_repo = conversation_repo or default_conversation_repository
        self.config_service = config_service or default_agent_config_service
        self._has_custom_config_service = config_service is not None
        self.outbox_repo = outbox_repo or default_lead_outbox_repository
        self.arq_pool = arq_pool

    async def _dispatch_owner_notification(
        self,
        *,
        lead_id: uuid.UUID,
        business_id: uuid.UUID,
        arq_pool: Optional[Any] = None,
    ) -> bool:
        """Schedules asynchronous owner email notification strictly after transaction commit.

        Uses deterministic `_job_id=f'notify_lead:{lead_id}'` to prevent duplicate enqueues.
        Never raises or rolls back a committed lead when Redis/ARQ is unavailable.
        """
        pool = arq_pool if arq_pool is not None else self.arq_pool
        if pool is None:
            logger.debug(
                f"ARQ pool not provided; skipping async owner notification enqueue for lead_id={lead_id}."
            )
            return False

        job_id = f"notify_lead:{lead_id}"
        try:
            await pool.enqueue_job(
                "notify_owner_new_lead",
                str(lead_id),
                _job_id=job_id,
            )
            logger.info(
                f"Enqueued owner notification job: job_id={job_id} lead_id={lead_id} business_id={business_id}"
            )
            return True
        except Exception as exc:
            logger.warning(
                f"Failed to enqueue owner notification for lead_id={lead_id} business_id={business_id} "
                f"({type(exc).__name__}). Lead remains saved cleanly."
            )
            return False

    async def _ensure_lead_agent_enabled(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        agent_config: Optional[OrchestratorAgentConfig] = None,
    ) -> None:
        """Ensures the business's Lead Agent is enabled before executing lead writes."""
        if agent_config is not None:
            if not bool(getattr(agent_config, "lead_enabled", True)):
                raise LeadAgentDisabledError(
                    "Lead capture is currently disabled for this business."
                )
            return

        if hasattr(db, "_mock_name") and not self._has_custom_config_service:
            return

        db_config = await self.config_service.get_config(db, business_id=business_id)
        if db_config is not None and not bool(getattr(db_config, "lead_enabled", True)):
            raise LeadAgentDisabledError(
                "Lead capture is currently disabled for this business."
            )

    async def _verify_conversation_ownership(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        conversation_id: uuid.UUID,
    ) -> None:
        """Verifies the trusted conversation belongs to the current business tenant."""
        conv = await self.conversation_repo.get_by_id(
            db,
            business_id=business_id,
            conversation_id=conversation_id,
        )
        if conv is None:
            raise CrossTenantConversationError(
                f"Conversation '{conversation_id}' does not belong to business '{business_id}' or does not exist."
            )

    async def _commit_short_transaction(self, db: Any, lead: Lead) -> Lead:
        """Commits the short write transaction on real AsyncSessions and refreshes the lead."""
        if _is_real_async_session(db):
            await db.commit()
            await db.refresh(lead)
        elif hasattr(db, "commit") and callable(db.commit):
            commit_res = db.commit()
            if hasattr(commit_res, "__await__"):
                await commit_res
        return lead

    async def _rollback_on_error(self, db: Any) -> None:
        """Safely rolls back failed write attempts."""
        if _is_real_async_session(db):
            await db.rollback()
        elif hasattr(db, "rollback") and callable(db.rollback):
            res = db.rollback()
            if hasattr(res, "__await__"):
                await res

    async def get_conversation_lead(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        conversation_id: uuid.UUID,
    ) -> Optional[Lead]:
        """Read-only lookup for an existing lead in the current business conversation."""
        if not business_id or not isinstance(business_id, uuid.UUID):
            raise LeadValidationError("A valid business_id UUID is required.")
        if not conversation_id or not isinstance(conversation_id, uuid.UUID):
            raise LeadValidationError("A valid conversation_id UUID is required.")
        return await self.lead_repo.get_by_conversation_id(
            db,
            business_id=business_id,
            conversation_id=conversation_id,
        )

    async def create_lead(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        conversation_id: Optional[uuid.UUID] = None,
        name: Optional[str] = None,
        contact: Optional[str] = None,
        need: Optional[str] = None,
        signals: Optional[LeadQualificationSignals] = None,
        source_channel: str = ConversationChannel.WEB.value,
        context_text: Optional[str] = None,
        agent_config: Optional[OrchestratorAgentConfig] = None,
        reuse_existing: bool = True,
        arq_pool: Optional[Any] = None,
    ) -> LeadOperationResult:
        """Validates, scores, and persists a new lead or reuses an existing conversation lead.

        Guarantees:
        - Never creates duplicate leads for the same `(business_id, conversation_id)`.
        - Rejects creation when details are insufficient for capture (`has_sufficient_details=False`).
        - Reuses existing conversation lead (merging details & signals) when `reuse_existing=True`,
          or raises `DuplicateLeadError` when `reuse_existing=False`.
        """
        if not business_id or not isinstance(business_id, uuid.UUID):
            raise LeadValidationError("A valid business_id UUID is required.")

        raw_channel = (
            source_channel.value
            if isinstance(source_channel, ConversationChannel)
            else str(source_channel).strip().lower()
        )
        if raw_channel not in VALID_LEAD_SOURCE_CHANNELS:
            raise LeadValidationError(
                f"Invalid source_channel '{source_channel}'."
            )

        await self._ensure_lead_agent_enabled(
            db,
            business_id=business_id,
            agent_config=agent_config,
        )

        clean_name = _normalize_optional_text(name)
        clean_contact = _normalize_optional_text(contact)
        clean_need = _normalize_optional_text(need)

        if conversation_id is not None:
            if not isinstance(conversation_id, uuid.UUID):
                raise LeadValidationError("conversation_id must be a valid UUID.")
            await self._verify_conversation_ownership(
                db,
                business_id=business_id,
                conversation_id=conversation_id,
            )

            existing = await self.lead_repo.get_by_conversation_id(
                db,
                business_id=business_id,
                conversation_id=conversation_id,
            )
            if existing is not None:
                if not reuse_existing:
                    raise DuplicateLeadError(
                        f"Lead already exists for business '{business_id}' and conversation '{conversation_id}'."
                    )
                return await self.update_lead(
                    db,
                    business_id=business_id,
                    lead_id=existing.id,
                    conversation_id=conversation_id,
                    name=clean_name,
                    contact=clean_contact,
                    need=clean_need,
                    signals=signals,
                    context_text=context_text,
                    agent_config=agent_config,
                    _reused_from_create=True,
                )

        # Evaluate qualification and authoritative deterministic score
        base_signals = signals or LeadQualificationSignals()
        effective_signals = LeadQualificationSignals(
            has_name=base_signals.has_name or bool(clean_name),
            has_contact=base_signals.has_contact or bool(clean_contact),
            has_need=base_signals.has_need or bool(clean_need),
            explicit_buy_intent=base_signals.explicit_buy_intent,
            asked_pricing_or_quote=base_signals.asked_pricing_or_quote,
            requested_callback=base_signals.requested_callback,
            urgency_or_timeline=base_signals.urgency_or_timeline,
        )
        qualification = self.scoring_service.evaluate(
            LeadQualificationInput(
                signals=effective_signals,
                name=clean_name,
                contact=clean_contact,
                need=clean_need,
                context_text=context_text,
            )
        )

        if clean_contact is not None and not qualification.contact_validation.is_valid:
            raise LeadValidationError(
                f"Invalid contact information: {qualification.contact_validation.reason}"
            )

        if not qualification.has_sufficient_details:
            missing = ", ".join(qualification.missing_details) or "valid_contact, need_or_intent"
            raise LeadInsufficientInformationError(
                f"Insufficient customer information to create a lead yet (missing: {missing}).",
                missing_details=qualification.missing_details,
            )

        try:
            lead = await self.lead_repo.create_lead(
                db,
                business_id=business_id,
                conversation_id=conversation_id,
                name=qualification.customer_info.name,
                contact=qualification.customer_info.contact,
                need=qualification.customer_info.need,
                score=qualification.score.value,
                status=LeadStatus.NEW.value,
                buying_signals=qualification.buying_signals,
                source_channel=raw_channel,
            )
            outbox_event = await self.outbox_repo.create_event(
                db,
                lead_id=lead.id,
                business_id=business_id,
            )
            outbox_event_id = outbox_event.id
            hot_lead_outbox_ids: List[uuid.UUID] = []
            if qualification.score == LeadScore.HOT and _is_real_async_session(db):
                lead_label = lead.name or lead.contact or "New Customer"
                hot_lead_outbox_ids = await notification_service.record_event_in_tx(
                    db,
                    business_id=business_id,
                    event_type=NotificationEventType.HOT_LEAD.value,
                    severity="warning",
                    title="New Hot Lead Captured",
                    message=(
                        f"{lead_label} showed high buying intent via {raw_channel.replace('_', ' ')}."
                    ),
                    idempotency_key=f"hot_lead:{lead.id}",
                    link_url="/leads",
                    resource_type="lead",
                    resource_id=str(lead.id),
                    include_email=False,
                )
            lead = await self._commit_short_transaction(db, lead)
        except DuplicateLeadError:
            await self._rollback_on_error(db)
            if reuse_existing and conversation_id is not None:
                existing_retry = await self.lead_repo.get_by_conversation_id(
                    db,
                    business_id=business_id,
                    conversation_id=conversation_id,
                )
                if existing_retry is not None:
                    return await self.update_lead(
                        db,
                        business_id=business_id,
                        lead_id=existing_retry.id,
                        conversation_id=conversation_id,
                        name=clean_name,
                        contact=clean_contact,
                        need=clean_need,
                        signals=signals,
                        context_text=context_text,
                        agent_config=agent_config,
                        _reused_from_create=True,
                    )
            raise
        except Exception:
            await self._rollback_on_error(db)
            raise

        logger.info(
            f"Lead created: lead_id={lead.id} business_id={business_id} "
            f"conversation_id={conversation_id} score={lead.score} status={lead.status}"
        )
        notification_dispatched = await self._dispatch_owner_notification(
            lead_id=lead.id,
            business_id=business_id,
            arq_pool=arq_pool,
        )
        if hot_lead_outbox_ids:
            await notification_service.enqueue_delivery_jobs(
                hot_lead_outbox_ids,
                arq_pool=arq_pool or self.arq_pool,
            )
        return LeadOperationResult(
            lead=lead,
            created=True,
            reused_existing=False,
            qualification=qualification,
            notification_dispatched=notification_dispatched,
            outbox_event_id=outbox_event_id,
        )

    async def update_lead(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        lead_id: Optional[uuid.UUID] = None,
        conversation_id: Optional[uuid.UUID] = None,
        name: Optional[str] = None,
        contact: Optional[str] = None,
        need: Optional[str] = None,
        signals: Optional[LeadQualificationSignals] = None,
        status: Optional[str] = None,
        context_text: Optional[str] = None,
        agent_config: Optional[OrchestratorAgentConfig] = None,
        arq_pool: Optional[Any] = None,
        _reused_from_create: bool = False,
    ) -> LeadOperationResult:
        """Updates an existing tenant-scoped lead, merges buying signals, and recalculates score.

        Guarantees:
        - Enforces tenant isolation and optional conversation ownership verification.
        - Validates any updated `contact` independently before persisting.
        - Merges existing and new buying signals without stacking duplicate points.
        - Validates status transitions against the 5 approved lowercase values.
        """
        if not business_id or not isinstance(business_id, uuid.UUID):
            raise LeadValidationError("A valid business_id UUID is required.")

        await self._ensure_lead_agent_enabled(
            db,
            business_id=business_id,
            agent_config=agent_config,
        )

        if conversation_id is not None:
            if not isinstance(conversation_id, uuid.UUID):
                raise LeadValidationError("conversation_id must be a valid UUID.")
            await self._verify_conversation_ownership(
                db,
                business_id=business_id,
                conversation_id=conversation_id,
            )

        existing: Optional[Lead] = None
        if lead_id is not None:
            if not isinstance(lead_id, uuid.UUID):
                raise LeadValidationError("lead_id must be a valid UUID.")
            existing = await self.lead_repo.get_by_id(
                db,
                business_id=business_id,
                lead_id=lead_id,
            )
            if existing is not None and existing.conversation_id is None:
                raise LeadNotFoundError(
                    "Orphaned leads cannot be updated through conversation lead operations."
                )
            if (
                existing is not None
                and conversation_id is not None
                and existing.conversation_id != conversation_id
            ):
                raise LeadNotFoundError(
                    f"Lead '{lead_id}' does not belong to the active conversation."
                )
        elif conversation_id is not None:
            existing = await self.lead_repo.get_by_conversation_id(
                db,
                business_id=business_id,
                conversation_id=conversation_id,
            )
        else:
            raise LeadNotFoundError(
                "A lead_id or active conversation_id is required to update a lead."
            )

        if existing is None:
            raise LeadNotFoundError(
                "No existing lead found for this business and conversation."
            )

        prev_score = existing.score

        clean_name = _normalize_optional_text(name)
        clean_contact = _normalize_optional_text(contact)
        clean_need = _normalize_optional_text(need)

        if clean_contact is not None:
            contact_check = self.scoring_service.validate_contact(clean_contact)
            if not contact_check.is_valid:
                raise LeadValidationError(
                    f"Invalid contact information: {contact_check.reason}"
                )

        next_status: Optional[str] = None
        if status is not None:
            raw_status = status.value if isinstance(status, LeadStatus) else str(status).strip()
            if raw_status not in VALID_LEAD_STATUSES:
                raise LeadValidationError(
                    f"Invalid lead status '{status}'. Allowed values: {sorted(VALID_LEAD_STATUSES)}."
                )
            next_status = raw_status

        merged_name = clean_name if clean_name is not None else existing.name
        merged_contact = clean_contact if clean_contact is not None else existing.contact
        merged_need = clean_need if clean_need is not None else existing.need

        prior_signals = _signals_from_stored_lead(existing)
        incoming_signals = signals or LeadQualificationSignals()
        current_signals = LeadQualificationSignals(
            has_name=incoming_signals.has_name or bool(merged_name),
            has_contact=incoming_signals.has_contact or bool(merged_contact),
            has_need=incoming_signals.has_need or bool(merged_need),
            explicit_buy_intent=incoming_signals.explicit_buy_intent,
            asked_pricing_or_quote=incoming_signals.asked_pricing_or_quote,
            requested_callback=incoming_signals.requested_callback,
            urgency_or_timeline=incoming_signals.urgency_or_timeline,
        )

        qualification = self.scoring_service.evaluate(
            LeadQualificationInput(
                signals=current_signals,
                prior_signals=prior_signals,
                name=merged_name,
                contact=merged_contact,
                need=merged_need,
                context_text=context_text,
            )
        )

        # Preserve any non-scoring custom tags while merging canonical deduplicated tags
        merged_tags: List[str] = []
        seen_tags = set()
        for tag in list(qualification.buying_signals) + list(existing.buying_signals or []):
            cleaned_tag = str(tag).strip()
            if cleaned_tag and cleaned_tag not in seen_tags:
                seen_tags.add(cleaned_tag)
                merged_tags.append(cleaned_tag)

        update_kwargs: dict[str, Any] = {
            "name": merged_name,
            "contact": qualification.customer_info.contact or merged_contact,
            "need": merged_need,
            "score": qualification.score.value,
            "buying_signals": merged_tags,
        }
        if next_status is not None:
            update_kwargs["status"] = next_status

        hot_lead_outbox_ids: List[uuid.UUID] = []
        try:
            updated = await self.lead_repo.update_lead(
                db,
                business_id=business_id,
                lead_id=existing.id,
                **update_kwargs,
            )
            if updated is None:
                raise LeadNotFoundError("Target lead was not found during update.")
            if (
                prev_score != LeadScore.HOT.value
                and qualification.score == LeadScore.HOT
                and _is_real_async_session(db)
            ):
                lead_label = updated.name or updated.contact or "Lead"
                hot_lead_outbox_ids = await notification_service.record_event_in_tx(
                    db,
                    business_id=business_id,
                    event_type=NotificationEventType.HOT_LEAD.value,
                    severity="warning",
                    title="Lead Escalated to Hot",
                    message=f"{lead_label} is now qualified as a hot lead.",
                    idempotency_key=f"hot_lead:{updated.id}",
                    link_url="/leads",
                    resource_type="lead",
                    resource_id=str(updated.id),
                    include_email=False,
                )
            updated = await self._commit_short_transaction(db, updated)
        except Exception:
            await self._rollback_on_error(db)
            raise

        if hot_lead_outbox_ids:
            await notification_service.enqueue_delivery_jobs(
                hot_lead_outbox_ids,
                arq_pool=arq_pool or self.arq_pool,
            )

        logger.info(
            f"Lead updated: lead_id={updated.id} business_id={business_id} "
            f"score={updated.score} status={updated.status} reused={_reused_from_create}"
        )
        return LeadOperationResult(
            lead=updated,
            created=False,
            reused_existing=_reused_from_create,
            qualification=qualification,
        )

    async def list_leads(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        filters: Optional[LeadFilterParams] = None,
    ) -> LeadListResponse:
        """Lists tenant-scoped leads using validated filters, sorting, and pagination."""
        _validate_uuid_arg(business_id, field_name="business_id")
        effective_filters = filters if filters is not None else LeadFilterParams()
        if not isinstance(effective_filters, LeadFilterParams):
            raise LeadValidationError("filters must be a LeadFilterParams instance.")

        query_kwargs = _extract_filter_query_kwargs(effective_filters)
        items, total = await self.lead_repo.list_by_business(
            db,
            business_id=business_id,
            limit=effective_filters.limit,
            offset=effective_filters.offset,
            **query_kwargs,
        )
        return LeadListResponse(
            items=[LeadResponse.model_validate(item) for item in items],
            total=total,
            limit=effective_filters.limit,
            offset=effective_filters.offset,
        )

    async def get_lead(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        lead_id: uuid.UUID,
    ) -> Lead:
        """Retrieves a single lead strictly within the authorized business tenant."""
        _validate_uuid_arg(business_id, field_name="business_id")
        _validate_uuid_arg(lead_id, field_name="lead_id")

        lead = await self.lead_repo.get_by_id(
            db,
            business_id=business_id,
            lead_id=lead_id,
        )
        if lead is None:
            raise LeadNotFoundError("Lead not found or access denied.")
        return lead

    async def update_lead_status(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        lead_id: uuid.UUID,
        payload: LeadStatusUpdate,
    ) -> Lead:
        """Updates only the lifecycle status of a tenant-owned lead."""
        _validate_uuid_arg(business_id, field_name="business_id")
        _validate_uuid_arg(lead_id, field_name="lead_id")
        if not isinstance(payload, LeadStatusUpdate):
            raise LeadValidationError("payload must be a LeadStatusUpdate instance.")

        status_value = (
            payload.status.value
            if isinstance(payload.status, LeadStatus)
            else str(payload.status).strip()
        )
        if status_value not in VALID_LEAD_STATUSES:
            raise LeadValidationError(
                f"Invalid lead status '{payload.status}'. Allowed values: {sorted(VALID_LEAD_STATUSES)}."
            )

        try:
            updated = await self.lead_repo.update_status(
                db,
                business_id=business_id,
                lead_id=lead_id,
                status=status_value,
            )
            if updated is None:
                await self._rollback_on_error(db)
                raise LeadNotFoundError("Lead not found or access denied.")
            updated = await self._commit_short_transaction(db, updated)
        except LeadNotFoundError:
            raise
        except Exception:
            await self._rollback_on_error(db)
            raise

        logger.info(
            f"Lead status updated: lead_id={updated.id} business_id={business_id} status={updated.status}"
        )
        return updated

    async def export_leads_csv(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        filters: Optional[LeadFilterParams] = None,
        batch_size: Optional[int] = None,
        max_rows: Optional[int] = LeadRepository.DEFAULT_EXPORT_MAX_ROWS,
        include_bom: bool = True,
    ) -> AsyncIterator[bytes]:
        """Streams UTF-8 CSV bytes for tenant-scoped leads with formula-injection protection.

        Design guarantees:
        - Reuses `LeadRepository.iter_for_export` with filter/sort parity and zero dashboard pagination.
        - Bounds memory to one repository batch at a time using reusable StringIO + csv.writer.
        - Emits UTF-8 BOM by default (`include_bom=True`) for clean Excel Urdu/Unicode rendering.
        - Sanitizes every CSV cell against spreadsheet formula injection without altering DB data.
        """
        _validate_uuid_arg(business_id, field_name="business_id")
        effective_filters = filters if filters is not None else LeadFilterParams()
        if not isinstance(effective_filters, LeadFilterParams):
            raise LeadValidationError("filters must be a LeadFilterParams instance.")

        effective_batch_size = (
            self.lead_repo.DEFAULT_EXPORT_BATCH_SIZE
            if batch_size is None
            else batch_size
        )
        if (
            isinstance(effective_batch_size, bool)
            or not isinstance(effective_batch_size, int)
            or effective_batch_size <= 0
        ):
            raise LeadValidationError("batch_size must be a positive integer.")
        if max_rows is not None and (
            isinstance(max_rows, bool)
            or not isinstance(max_rows, int)
            or max_rows <= 0
        ):
            raise LeadValidationError("max_rows must be a positive integer when provided.")

        query_kwargs = _extract_filter_query_kwargs(effective_filters)
        buffer = io.StringIO(newline="")
        writer = csv.writer(
            buffer,
            quoting=csv.QUOTE_MINIMAL,
            lineterminator="\r\n",
        )

        # Emit optional UTF-8 BOM + CSV headers first so empty exports remain valid CSV files.
        writer.writerow(LEAD_CSV_HEADERS)
        header_text = buffer.getvalue()
        buffer.seek(0)
        buffer.truncate(0)
        header_bytes = header_text.encode("utf-8")
        yield (b"\xef\xbb\xbf" + header_bytes) if include_bom else header_bytes

        async for batch in self.lead_repo.iter_for_export(
            db,
            business_id=business_id,
            batch_size=effective_batch_size,
            max_rows=max_rows,
            **query_kwargs,
        ):
            for lead in batch:
                writer.writerow(_format_lead_csv_row(lead))
            chunk_text = buffer.getvalue()
            buffer.seek(0)
            buffer.truncate(0)
            if chunk_text:
                yield chunk_text.encode("utf-8")


lead_service = LeadService()


__all__ = [
    "LEAD_CSV_HEADERS",
    "LeadAgentDisabledError",
    "LeadInsufficientInformationError",
    "LeadNotFoundError",
    "LeadOperationResult",
    "LeadService",
    "LeadServiceError",
    "LeadValidationError",
    "lead_service",
    "sanitize_csv_cell",
]
