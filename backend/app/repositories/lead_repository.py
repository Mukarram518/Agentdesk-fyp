"""Tenant-scoped Lead database repository for Phase 8.1."""

from datetime import datetime
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple
import uuid

from sqlalchemy import case, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation import Conversation, ConversationChannel
from app.models.lead import (
    Lead,
    LeadScore,
    LeadStatus,
    VALID_LEAD_SCORES,
    VALID_LEAD_SOURCE_CHANNELS,
    VALID_LEAD_STATUSES,
)

_UNSET: Any = object()


class DuplicateLeadError(ValueError):
    """Raised when attempting to create a duplicate lead for the same business and conversation."""


class CrossTenantConversationError(ValueError):
    """Raised when a conversation does not exist or belongs to another business tenant."""


def _validate_business_id(business_id: uuid.UUID) -> uuid.UUID:
    if not business_id or not isinstance(business_id, uuid.UUID):
        raise ValueError("A valid business_id UUID is required.")
    return business_id


def _validate_score(score: object) -> str:
    raw = score.value if isinstance(score, LeadScore) else score
    if not isinstance(raw, str) or raw not in VALID_LEAD_SCORES:
        raise ValueError(
            f"Invalid lead score '{score}'. Allowed values: {sorted(VALID_LEAD_SCORES)}."
        )
    return raw


def _validate_status(status: object) -> str:
    raw = status.value if isinstance(status, LeadStatus) else status
    if not isinstance(raw, str) or raw not in VALID_LEAD_STATUSES:
        raise ValueError(
            f"Invalid lead status '{status}'. Allowed values: {sorted(VALID_LEAD_STATUSES)}."
        )
    return raw


def _validate_source_channel(channel: object) -> str:
    raw = channel.value if isinstance(channel, ConversationChannel) else channel
    if not isinstance(raw, str) or raw not in VALID_LEAD_SOURCE_CHANNELS:
        raise ValueError(
            f"Invalid source_channel '{channel}'. Allowed values: {sorted(VALID_LEAD_SOURCE_CHANNELS)}."
        )
    return raw


def _normalize_optional_str(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned if cleaned else None


def _normalize_signals(buying_signals: Optional[List[str]]) -> List[str]:
    if buying_signals is None:
        return []
    result: List[str] = []
    seen = set()
    for item in buying_signals:
        cleaned = str(item).strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return result


class LeadRepository:
    """Repository handling strictly tenant-scoped persistence for Lead entities."""

    async def _verify_conversation_belongs_to_business(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        conversation_id: uuid.UUID,
    ) -> None:
        """Verifies the target conversation exists and belongs to the authorized business."""
        stmt = select(Conversation.id).where(
            Conversation.id == conversation_id,
            Conversation.business_id == business_id,
        )
        matched = (await db.execute(stmt)).scalar_one_or_none()
        if matched is None:
            raise CrossTenantConversationError(
                f"Conversation '{conversation_id}' does not belong to business '{business_id}' or does not exist."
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
        score: str = LeadScore.WARM.value,
        status: str = LeadStatus.NEW.value,
        buying_signals: Optional[List[str]] = None,
        source_channel: str = ConversationChannel.WEB.value,
        notified_at: Optional[datetime] = None,
    ) -> Lead:
        """Creates and flushes a new tenant-scoped lead without committing.

        Security & Integrity Guarantees:
        - Enforces valid lowercase `score`, `status`, and `source_channel`.
        - When `conversation_id` is supplied, verifies it belongs to `business_id`
          and rejects duplicate leads for the same `(business_id, conversation_id)`.
        """
        _validate_business_id(business_id)
        validated_score = _validate_score(score)
        validated_status = _validate_status(status)
        validated_channel = _validate_source_channel(source_channel)

        if conversation_id is not None:
            await self._verify_conversation_belongs_to_business(
                db,
                business_id=business_id,
                conversation_id=conversation_id,
            )
            existing = await self.get_by_conversation_id(
                db,
                business_id=business_id,
                conversation_id=conversation_id,
            )
            if existing is not None:
                raise DuplicateLeadError(
                    f"Lead already exists for business '{business_id}' and conversation '{conversation_id}'."
                )

        lead = Lead(
            business_id=business_id,
            conversation_id=conversation_id,
            name=_normalize_optional_str(name),
            contact=_normalize_optional_str(contact),
            need=_normalize_optional_str(need),
            score=validated_score,
            status=validated_status,
            buying_signals=_normalize_signals(buying_signals),
            source_channel=validated_channel,
            notified_at=notified_at,
        )

        try:
            async with db.begin_nested():
                db.add(lead)
                await db.flush()
        except IntegrityError as exc:
            err_msg = str(exc.orig or exc).lower()
            if "uq_leads_business_conversation_not_null" in err_msg or "unique" in err_msg:
                raise DuplicateLeadError(
                    f"Duplicate lead prevented for business '{business_id}' and conversation '{conversation_id}'."
                ) from exc
            if "fk_leads_conversation_business" in err_msg:
                raise CrossTenantConversationError(
                    f"Conversation '{conversation_id}' does not belong to business '{business_id}'."
                ) from exc
            raise

        await db.refresh(lead)
        return lead

    async def get_by_id(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        lead_id: uuid.UUID,
    ) -> Optional[Lead]:
        """Fetches a lead by ID strictly scoped to the authorized business."""
        _validate_business_id(business_id)
        stmt = select(Lead).where(
            Lead.id == lead_id,
            Lead.business_id == business_id,
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    async def get_by_conversation_id(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        conversation_id: Optional[uuid.UUID],
    ) -> Optional[Lead]:
        """Fetches the lead associated with a conversation within the authorized business."""
        _validate_business_id(business_id)
        if conversation_id is None:
            return None
        stmt = select(Lead).where(
            Lead.business_id == business_id,
            Lead.conversation_id == conversation_id,
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    ALLOWED_SORT_COLUMNS: Dict[str, Any] = {
        "created_at": Lead.created_at,
        "updated_at": Lead.updated_at,
        "score": Lead.score,
        "status": Lead.status,
    }
    VALID_SORT_ORDERS = frozenset({"asc", "desc"})
    DEFAULT_EXPORT_BATCH_SIZE = 500
    DEFAULT_EXPORT_MAX_ROWS = 10_000

    @classmethod
    def _validate_sort(cls, sort: str) -> Any:
        if not isinstance(sort, str) or sort not in cls.ALLOWED_SORT_COLUMNS:
            allowed = ", ".join(sorted(cls.ALLOWED_SORT_COLUMNS.keys()))
            raise ValueError(f"Unsupported lead sort field. Allowed values: {allowed}.")
        return cls.ALLOWED_SORT_COLUMNS[sort]

    @classmethod
    def _validate_order(cls, order: str) -> str:
        if not isinstance(order, str) or order not in cls.VALID_SORT_ORDERS:
            raise ValueError("Unsupported sort order. Allowed values: asc, desc.")
        return order

    @classmethod
    def _build_filter_conditions(
        cls,
        *,
        business_id: uuid.UUID,
        status: Optional[str] = None,
        score: Optional[str] = None,
        date_from: Optional[datetime] = None,
        date_to: Optional[datetime] = None,
    ) -> List[Any]:
        _validate_business_id(business_id)
        if date_from is not None and date_to is not None and date_from > date_to:
            raise ValueError("date_from must be less than or equal to date_to.")

        conditions: List[Any] = [Lead.business_id == business_id]
        if status is not None:
            conditions.append(Lead.status == _validate_status(status))
        if score is not None:
            conditions.append(Lead.score == _validate_score(score))
        if date_from is not None:
            conditions.append(Lead.created_at >= date_from)
        if date_to is not None:
            conditions.append(Lead.created_at <= date_to)
        return conditions

    @classmethod
    def _resolve_order_clauses(
        cls,
        *,
        sort: str = "created_at",
        order: str = "desc",
    ) -> Tuple[Any, Any]:
        sort_column = cls._validate_sort(sort)
        validated_order = cls._validate_order(order)
        if validated_order == "asc":
            return sort_column.asc(), Lead.id.asc()
        return sort_column.desc(), Lead.id.desc()

    async def list_by_business(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        status: Optional[str] = None,
        score: Optional[str] = None,
        date_from: Optional[datetime] = None,
        date_to: Optional[datetime] = None,
        sort: str = "created_at",
        order: str = "desc",
        limit: int = 50,
        offset: int = 0,
    ) -> Tuple[List[Lead], int]:
        """Lists tenant-scoped leads with optional filters, allowlisted sorting, and pagination, returning `(items, total)`."""
        if limit < 0 or offset < 0:
            raise ValueError("limit and offset must be greater than or equal to 0.")

        conditions = self._build_filter_conditions(
            business_id=business_id,
            status=status,
            score=score,
            date_from=date_from,
            date_to=date_to,
        )
        order_clauses = self._resolve_order_clauses(sort=sort, order=order)

        count_stmt = select(func.count(Lead.id)).where(*conditions)
        total = int((await db.scalar(count_stmt)) or 0)

        stmt = select(Lead).where(*conditions).order_by(*order_clauses)
        if limit > 0:
            stmt = stmt.limit(limit)
        if offset > 0:
            stmt = stmt.offset(offset)

        items = list((await db.execute(stmt)).scalars().all())
        return items, total

    async def get_dashboard_counts(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
    ) -> Dict[str, int]:
        """Returns tenant-scoped aggregate lead counts by status and score."""
        _validate_business_id(business_id)
        stmt = select(
            func.count(Lead.id).label("total"),
            func.coalesce(
                func.sum(case((Lead.status == LeadStatus.NEW.value, 1), else_=0)),
                0,
            ).label("new"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            Lead.status.in_(
                                [LeadStatus.QUALIFIED.value, LeadStatus.CONVERTED.value]
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("qualified"),
            func.coalesce(
                func.sum(case((Lead.score == LeadScore.HOT.value, 1), else_=0)),
                0,
            ).label("hot"),
            func.coalesce(
                func.sum(case((Lead.score == LeadScore.WARM.value, 1), else_=0)),
                0,
            ).label("warm"),
            func.coalesce(
                func.sum(case((Lead.score == LeadScore.COLD.value, 1), else_=0)),
                0,
            ).label("cold"),
        ).where(Lead.business_id == business_id)
        row = (await db.execute(stmt)).one()
        return {
            "total": int(row.total or 0),
            "new": int(row.new or 0),
            "qualified": int(row.qualified or 0),
            "hot": int(row.hot or 0),
            "warm": int(row.warm or 0),
            "cold": int(row.cold or 0),
        }

    async def iter_for_export(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        status: Optional[str] = None,
        score: Optional[str] = None,
        date_from: Optional[datetime] = None,
        date_to: Optional[datetime] = None,
        sort: str = "created_at",
        order: str = "desc",
        batch_size: int = DEFAULT_EXPORT_BATCH_SIZE,
        max_rows: Optional[int] = DEFAULT_EXPORT_MAX_ROWS,
    ) -> AsyncIterator[List[Lead]]:
        """Yields bounded batches of tenant-scoped leads for export, ignoring dashboard pagination."""
        if batch_size <= 0:
            raise ValueError("batch_size must be greater than 0.")
        if max_rows is not None and max_rows <= 0:
            raise ValueError("max_rows must be greater than 0 when provided.")

        conditions = self._build_filter_conditions(
            business_id=business_id,
            status=status,
            score=score,
            date_from=date_from,
            date_to=date_to,
        )
        order_clauses = self._resolve_order_clauses(sort=sort, order=order)

        fetched = 0
        current_offset = 0
        while True:
            chunk_limit = batch_size
            if max_rows is not None:
                remaining = max_rows - fetched
                if remaining <= 0:
                    break
                chunk_limit = min(batch_size, remaining)

            stmt = (
                select(Lead)
                .where(*conditions)
                .order_by(*order_clauses)
                .limit(chunk_limit)
                .offset(current_offset)
            )
            batch = list((await db.execute(stmt)).scalars().all())
            if not batch:
                break

            yield batch
            fetched += len(batch)
            current_offset += len(batch)
            if len(batch) < chunk_limit:
                break

    async def list_for_export(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        status: Optional[str] = None,
        score: Optional[str] = None,
        date_from: Optional[datetime] = None,
        date_to: Optional[datetime] = None,
        sort: str = "created_at",
        order: str = "desc",
        batch_size: int = DEFAULT_EXPORT_BATCH_SIZE,
        max_rows: Optional[int] = DEFAULT_EXPORT_MAX_ROWS,
    ) -> List[Lead]:
        """Returns tenant-scoped filtered and sorted leads for export, ignoring dashboard pagination."""
        results: List[Lead] = []
        async for batch in self.iter_for_export(
            db,
            business_id=business_id,
            status=status,
            score=score,
            date_from=date_from,
            date_to=date_to,
            sort=sort,
            order=order,
            batch_size=batch_size,
            max_rows=max_rows,
        ):
            results.extend(batch)
        return results

    async def update_lead(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        lead_id: uuid.UUID,
        name: Any = _UNSET,
        contact: Any = _UNSET,
        need: Any = _UNSET,
        score: Any = _UNSET,
        status: Any = _UNSET,
        buying_signals: Any = _UNSET,
        notified_at: Any = _UNSET,
    ) -> Optional[Lead]:
        """Updates mutable fields of a tenant-owned lead without touching immutable tenant/conversation IDs."""
        lead = await self.get_by_id(db, business_id=business_id, lead_id=lead_id)
        if lead is None:
            return None

        if name is not _UNSET:
            lead.name = _normalize_optional_str(name)
        if contact is not _UNSET:
            lead.contact = _normalize_optional_str(contact)
        if need is not _UNSET:
            lead.need = _normalize_optional_str(need)
        if score is not _UNSET:
            lead.score = _validate_score(score)
        if status is not _UNSET:
            lead.status = _validate_status(status)
        if buying_signals is not _UNSET:
            lead.buying_signals = _normalize_signals(buying_signals)
        if notified_at is not _UNSET:
            lead.notified_at = notified_at

        await db.flush()
        await db.refresh(lead)
        return lead

    async def update_status(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        lead_id: uuid.UUID,
        status: str,
    ) -> Optional[Lead]:
        """Updates the lifecycle status of a tenant-owned lead."""
        validated_status = _validate_status(status)
        return await self.update_lead(
            db,
            business_id=business_id,
            lead_id=lead_id,
            status=validated_status,
        )


lead_repository = LeadRepository()
