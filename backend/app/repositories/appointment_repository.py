"""Appointment database repository with strict multi-tenant isolation and concurrency guards (Phase 9)."""

from datetime import datetime, timezone
from typing import Any, List, Optional, Tuple
import uuid

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.appointment import (
    ACTIVE_APPOINTMENT_STATUSES,
    Appointment,
    AppointmentStatus,
    VALID_APPOINTMENT_STATUSES,
)
from app.models.conversation import Conversation

_UNSET = object()


class AppointmentOverlapError(Exception):
    """Raised when an active appointment conflicts with an existing active time range."""


class AppointmentCrossTenantConversationError(Exception):
    """Raised when a conversation_id does not exist or belongs to a different business."""


class AppointmentRepository:
    """Repository handling all tenant-scoped database persistence operations for Appointment entities."""

    ALLOWED_SORT_COLUMNS = {
        "scheduled_at": Appointment.scheduled_at,
        "created_at": Appointment.created_at,
    }
    ALLOWED_SORT_ORDERS = frozenset({"asc", "desc"})

    @staticmethod
    def _is_overlap_integrity_error(exc: IntegrityError) -> bool:
        orig = getattr(exc, "orig", exc)
        pgcode = getattr(orig, "pgcode", None) or getattr(orig, "sqlstate", None)
        diag = getattr(orig, "diag", None)
        constraint_name = getattr(diag, "constraint_name", None)
        if constraint_name == "uq_appointments_no_active_overlap" or pgcode == "23P01":
            return True
        return "uq_appointments_no_active_overlap" in str(exc)

    @staticmethod
    def _is_conversation_fk_error(exc: IntegrityError) -> bool:
        orig = getattr(exc, "orig", exc)
        diag = getattr(orig, "diag", None)
        constraint_name = getattr(diag, "constraint_name", None)
        if constraint_name == "fk_appointments_conversation_business":
            return True
        return "fk_appointments_conversation_business" in str(exc)

    async def acquire_business_booking_lock(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
    ) -> None:
        """Acquires a transaction-scoped per-business advisory lock to prevent concurrent GiST exclusion deadlocks."""
        if not isinstance(db, AsyncSession) or hasattr(db, "_mock_name"):
            return
        k1 = int.from_bytes(business_id.bytes[:4], "big", signed=True)
        k2 = int.from_bytes(business_id.bytes[4:8], "big", signed=True)
        await db.execute(
            text("SELECT pg_advisory_xact_lock(:k1, :k2)"),
            {"k1": k1, "k2": k2},
        )

    async def _verify_conversation_belongs_to_business(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        conversation_id: uuid.UUID,
    ) -> None:
        stmt = select(Conversation.id).where(
            Conversation.id == conversation_id,
            Conversation.business_id == business_id,
        )
        matched_id = (await db.execute(stmt)).scalar_one_or_none()
        if matched_id is None:
            raise AppointmentCrossTenantConversationError(
                f"Conversation '{conversation_id}' does not belong to business '{business_id}' or does not exist."
            )

    def _build_filter_conditions(
        self,
        *,
        business_id: uuid.UUID,
        status: Optional[str] = None,
        date_from: Optional[datetime] = None,
        date_to: Optional[datetime] = None,
    ) -> list[Any]:
        conditions: list[Any] = [Appointment.business_id == business_id]
        if status is not None:
            cleaned_status = status.strip()
            if cleaned_status not in VALID_APPOINTMENT_STATUSES:
                raise ValueError(
                    f"Invalid appointment status filter '{status}'. "
                    f"Allowed values: {sorted(VALID_APPOINTMENT_STATUSES)}."
                )
            conditions.append(Appointment.status == cleaned_status)
        if date_from is not None:
            conditions.append(Appointment.scheduled_at >= date_from)
        if date_to is not None:
            conditions.append(Appointment.scheduled_at <= date_to)
        return conditions

    def _resolve_order_clauses(
        self,
        *,
        sort: str = "scheduled_at",
        order: str = "asc",
    ) -> tuple[Any, Any]:
        sort_key = sort.strip() if isinstance(sort, str) else ""
        order_key = order.strip().lower() if isinstance(order, str) else ""
        if sort_key not in self.ALLOWED_SORT_COLUMNS:
            raise ValueError(
                f"Unsupported sort column '{sort}'. "
                f"Allowed values: {sorted(self.ALLOWED_SORT_COLUMNS.keys())}."
            )
        if order_key not in self.ALLOWED_SORT_ORDERS:
            raise ValueError(
                f"Unsupported sort order '{order}'. "
                f"Allowed values: {sorted(self.ALLOWED_SORT_ORDERS)}."
            )
        column = self.ALLOWED_SORT_COLUMNS[sort_key]
        if order_key == "desc":
            return (column.desc(), Appointment.id.desc())
        return (column.asc(), Appointment.id.asc())

    async def create_appointment(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        customer_name: str,
        scheduled_at: datetime,
        duration_minutes: int,
        customer_phone: Optional[str] = None,
        customer_email: Optional[str] = None,
        service: Optional[str] = None,
        conversation_id: Optional[uuid.UUID] = None,
        google_event_id: Optional[str] = None,
        status: str = AppointmentStatus.CONFIRMED.value,
    ) -> Appointment:
        """Creates and flushes a tenant-scoped appointment using a savepoint to trap DB constraint violations."""
        if conversation_id is not None:
            await self._verify_conversation_belongs_to_business(
                db,
                business_id=business_id,
                conversation_id=conversation_id,
            )

        appointment = Appointment(
            business_id=business_id,
            conversation_id=conversation_id,
            customer_name=customer_name,
            customer_phone=customer_phone,
            customer_email=customer_email,
            scheduled_at=scheduled_at,
            duration_minutes=duration_minutes,
            service=service,
            google_event_id=google_event_id,
            status=status,
        )

        try:
            async with db.begin_nested():
                db.add(appointment)
                await db.flush()
                await db.refresh(appointment)
        except IntegrityError as exc:
            if self._is_overlap_integrity_error(exc):
                raise AppointmentOverlapError(
                    "Requested appointment slot overlaps an existing active appointment."
                ) from exc
            if self._is_conversation_fk_error(exc):
                raise AppointmentCrossTenantConversationError(
                    "Target conversation does not belong to the authorized business."
                ) from exc
            raise

        return appointment

    async def get_by_id(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        appointment_id: uuid.UUID,
        for_update: bool = False,
    ) -> Optional[Appointment]:
        """Fetches an appointment strictly within the authorized business scope."""
        stmt = select(Appointment).where(
            Appointment.id == appointment_id,
            Appointment.business_id == business_id,
        )
        if for_update:
            stmt = stmt.with_for_update()
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    async def list_by_conversation(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        conversation_id: uuid.UUID,
    ) -> List[Appointment]:
        """Lists all appointments attached to a specific tenant-owned conversation."""
        stmt = (
            select(Appointment)
            .where(
                Appointment.business_id == business_id,
                Appointment.conversation_id == conversation_id,
            )
            .order_by(Appointment.scheduled_at.asc(), Appointment.id.asc())
        )
        result = await db.execute(stmt)
        return list(result.scalars().all())

    async def list_blocking_in_range(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        start_utc: datetime,
        end_utc: datetime,
        exclude_appointment_id: Optional[uuid.UUID] = None,
    ) -> List[Appointment]:
        """Returns active blocking appointments overlapping [start_utc, end_utc)."""
        start_norm = start_utc.astimezone(timezone.utc)
        end_norm = end_utc.astimezone(timezone.utc)
        appt_end_expr = Appointment.scheduled_at + text(
            "make_interval(mins => appointments.duration_minutes)"
        )
        conditions: list[Any] = [
            Appointment.business_id == business_id,
            Appointment.status.in_(ACTIVE_APPOINTMENT_STATUSES),
            Appointment.scheduled_at < end_norm,
            appt_end_expr > start_norm,
        ]
        if exclude_appointment_id is not None:
            conditions.append(Appointment.id != exclude_appointment_id)

        stmt = (
            select(Appointment)
            .where(*conditions)
            .order_by(Appointment.scheduled_at.asc(), Appointment.id.asc())
        )
        result = await db.execute(stmt)
        return list(result.scalars().all())

    async def list_by_business(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        status: Optional[str] = None,
        date_from: Optional[datetime] = None,
        date_to: Optional[datetime] = None,
        sort: str = "scheduled_at",
        order: str = "asc",
        limit: int = 50,
        offset: int = 0,
    ) -> Tuple[List[Appointment], int]:
        """Returns tenant-scoped appointments matching filters along with total count."""
        conditions = self._build_filter_conditions(
            business_id=business_id,
            status=status,
            date_from=date_from,
            date_to=date_to,
        )
        order_clauses = self._resolve_order_clauses(sort=sort, order=order)

        total_stmt = select(func.count(Appointment.id)).where(*conditions)
        total = int((await db.execute(total_stmt)).scalar_one())

        items_stmt = (
            select(Appointment)
            .where(*conditions)
            .order_by(*order_clauses)
            .limit(limit)
            .offset(offset)
        )
        items = list((await db.execute(items_stmt)).scalars().all())
        return items, total

    async def list_upcoming_for_dashboard(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        now_utc: datetime,
        limit: int = 5,
    ) -> Tuple[List[Appointment], int]:
        """Returns upcoming active appointments (scheduled_at >= now_utc) and upcoming count.

        Excludes cancelled, completed, non-active statuses, and past appointments.
        """
        if limit < 1:
            raise ValueError("limit must be >= 1.")
        now_norm = (
            now_utc.replace(tzinfo=timezone.utc)
            if now_utc.tzinfo is None
            else now_utc.astimezone(timezone.utc)
        )
        conditions = [
            Appointment.business_id == business_id,
            Appointment.status.in_(ACTIVE_APPOINTMENT_STATUSES),
            Appointment.scheduled_at >= now_norm,
        ]
        total = int((await db.execute(select(func.count(Appointment.id)).where(*conditions))).scalar_one() or 0)
        if total == 0:
            return [], 0

        items_stmt = (
            select(Appointment)
            .where(*conditions)
            .order_by(Appointment.scheduled_at.asc(), Appointment.id.asc())
            .limit(limit)
        )
        items = list((await db.execute(items_stmt)).scalars().all())
        return items, total

    async def update_appointment(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        appointment_id: uuid.UUID,
        customer_name: Any = _UNSET,
        customer_phone: Any = _UNSET,
        customer_email: Any = _UNSET,
        scheduled_at: Any = _UNSET,
        duration_minutes: Any = _UNSET,
        service: Any = _UNSET,
        google_event_id: Any = _UNSET,
        status: Any = _UNSET,
    ) -> Optional[Appointment]:
        """Updates mutable fields of a tenant-owned appointment under row lock and overlap protection."""
        appointment = await self.get_by_id(
            db,
            business_id=business_id,
            appointment_id=appointment_id,
            for_update=True,
        )
        if appointment is None:
            return None

        if customer_name is not _UNSET:
            appointment.customer_name = customer_name
        if customer_phone is not _UNSET:
            appointment.customer_phone = customer_phone
        if customer_email is not _UNSET:
            appointment.customer_email = customer_email
        if scheduled_at is not _UNSET:
            appointment.scheduled_at = scheduled_at
        if duration_minutes is not _UNSET:
            appointment.duration_minutes = duration_minutes
        if service is not _UNSET:
            appointment.service = service
        if google_event_id is not _UNSET:
            appointment.google_event_id = google_event_id
        if status is not _UNSET:
            appointment.status = status

        try:
            async with db.begin_nested():
                await db.flush()
                await db.refresh(appointment)
        except IntegrityError as exc:
            if self._is_overlap_integrity_error(exc):
                raise AppointmentOverlapError(
                    "Requested appointment slot overlaps an existing active appointment."
                ) from exc
            raise

        return appointment


appointment_repository = AppointmentRepository()
