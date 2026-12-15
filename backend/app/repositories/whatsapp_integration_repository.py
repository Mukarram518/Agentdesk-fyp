"""Tenant-scoped repository for per-business WhatsApp Cloud API integrations (Phase 11 Stage 1)."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional, Union
import uuid

from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.encryption import decrypt_secret, encrypt_secret
from app.models.business import Business
from app.models.whatsapp_integration import WhatsAppIntegration
from app.providers.messaging.base import WhatsAppCredentials


class WhatsAppPhoneNumberConflictError(ValueError):
    """Raised when a phone_number_id is already bound to a different business."""


@dataclass(frozen=True, repr=False)
class BusinessWhatsAppIntegration:
    """Tenant-scoped view of a business's WhatsApp integration data."""

    id: uuid.UUID
    business_id: uuid.UUID
    phone_number_id: str
    waba_id: Optional[str]
    display_phone_number: Optional[str]
    is_enabled: bool
    connected_at: Optional[datetime]
    created_at: datetime
    updated_at: datetime
    access_token: Optional[str] = field(default=None, repr=False)
    has_access_token: bool = False

    def __repr__(self) -> str:
        return (
            f"BusinessWhatsAppIntegration(id={self.id!r}, business_id={self.business_id!r}, "
            f"phone_number_id={self.phone_number_id!r}, waba_id={self.waba_id!r}, "
            f"display_phone_number={self.display_phone_number!r}, "
            f"is_enabled={self.is_enabled!r}, has_access_token={self.has_access_token!r})"
        )


def _normalize_required_str(value: str, *, field_name: str, max_length: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string.")
    cleaned = value.strip()
    if len(cleaned) > max_length:
        raise ValueError(f"{field_name} must not exceed {max_length} characters.")
    return cleaned


def _normalize_optional_str(
    value: Optional[str], *, field_name: str, max_length: int
) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string or None.")
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > max_length:
        raise ValueError(f"{field_name} must not exceed {max_length} characters.")
    return cleaned


def _to_integration_view(
    row: WhatsAppIntegration,
    *,
    include_access_token: bool,
    encryption_key: Optional[Union[str, SecretStr, bytes]],
) -> BusinessWhatsAppIntegration:
    encrypted_token = row.encrypted_access_token
    has_token = bool(encrypted_token)
    decrypted_token: Optional[str] = None
    if include_access_token and encrypted_token is not None:
        decrypted_token = decrypt_secret(
            encrypted_token,
            business_id=row.business_id,
            encryption_key=encryption_key,
        )
    return BusinessWhatsAppIntegration(
        id=row.id,
        business_id=row.business_id,
        phone_number_id=row.phone_number_id,
        waba_id=row.waba_id,
        display_phone_number=row.display_phone_number,
        is_enabled=bool(row.is_enabled),
        connected_at=row.connected_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
        access_token=decrypted_token,
        has_access_token=has_token,
    )


class WhatsAppIntegrationRepository:
    """Repository managing per-business WhatsApp Cloud API credentials and tenant lookup."""

    async def check_connect_preconditions(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        phone_number_id: str,
        only_active_business: bool = True,
        check_conflict: bool = True,
    ) -> bool:
        """Read-only check verifying active business ownership and optional `phone_number_id` availability."""
        if not business_id or not isinstance(business_id, uuid.UUID):
            raise ValueError("A valid business_id UUID is required.")
        clean_phone_id = _normalize_required_str(
            phone_number_id,
            field_name="phone_number_id",
            max_length=64,
        )

        biz_stmt = select(Business.id).where(Business.id == business_id)
        if only_active_business:
            biz_stmt = biz_stmt.where(Business.is_active == True)  # noqa: E712
        if (await db.execute(biz_stmt)).scalar_one_or_none() is None:
            return False

        if check_conflict:
            conflict_stmt = select(WhatsAppIntegration.id).where(
                WhatsAppIntegration.phone_number_id == clean_phone_id,
                WhatsAppIntegration.business_id != business_id,
            )
            if (await db.execute(conflict_stmt)).scalar_one_or_none() is not None:
                raise WhatsAppPhoneNumberConflictError(
                    "This WhatsApp phone_number_id is already linked to another business."
                )
        return True

    async def upsert_for_business(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        phone_number_id: str,
        access_token: Optional[str],
        waba_id: Optional[str] = None,
        display_phone_number: Optional[str] = None,
        is_enabled: bool = True,
        only_active_business: bool = True,
        encryption_key: Optional[Union[str, SecretStr, bytes]] = None,
    ) -> Optional[WhatsAppIntegration]:
        """Create or update a business's WhatsApp integration with tenant-bound token encryption."""
        if not business_id or not isinstance(business_id, uuid.UUID):
            raise ValueError("A valid business_id UUID is required.")

        clean_phone_id = _normalize_required_str(
            phone_number_id,
            field_name="phone_number_id",
            max_length=64,
        )
        clean_waba_id = _normalize_optional_str(
            waba_id,
            field_name="waba_id",
            max_length=64,
        )
        clean_display_phone = _normalize_optional_str(
            display_phone_number,
            field_name="display_phone_number",
            max_length=32,
        )

        biz_stmt = select(Business).where(Business.id == business_id)
        if only_active_business:
            biz_stmt = biz_stmt.where(Business.is_active == True)  # noqa: E712
        business = (await db.execute(biz_stmt)).scalar_one_or_none()
        if business is None:
            return None

        # Ensure phone_number_id is not claimed by another tenant
        conflict_stmt = select(WhatsAppIntegration.id).where(
            WhatsAppIntegration.phone_number_id == clean_phone_id,
            WhatsAppIntegration.business_id != business_id,
        )
        if (await db.execute(conflict_stmt)).scalar_one_or_none() is not None:
            raise WhatsAppPhoneNumberConflictError(
                "This WhatsApp phone_number_id is already linked to another business."
            )

        existing = (
            await db.execute(
                select(WhatsAppIntegration).where(
                    WhatsAppIntegration.business_id == business_id
                )
            )
        ).scalar_one_or_none()

        encrypted_token: Optional[str] = None
        if access_token is not None:
            if not isinstance(access_token, str) or not access_token.strip():
                raise ValueError("access_token must be a non-empty string when provided.")
            encrypted_token = encrypt_secret(
                access_token.strip(),
                business_id=business_id,
                encryption_key=encryption_key,
            )
        elif existing is None or existing.encrypted_access_token is None:
            raise ValueError("access_token is required when creating a WhatsApp integration.")

        now = datetime.now(timezone.utc)
        try:
            async with db.begin_nested():
                if existing is None:
                    row = WhatsAppIntegration(
                        business_id=business_id,
                        phone_number_id=clean_phone_id,
                        waba_id=clean_waba_id,
                        display_phone_number=clean_display_phone,
                        encrypted_access_token=encrypted_token,
                        is_enabled=bool(is_enabled),
                        connected_at=now,
                    )
                    db.add(row)
                else:
                    row = existing
                    row.phone_number_id = clean_phone_id
                    row.waba_id = clean_waba_id
                    row.display_phone_number = clean_display_phone
                    if encrypted_token is not None:
                        row.encrypted_access_token = encrypted_token
                    row.is_enabled = bool(is_enabled)
                    if row.connected_at is None:
                        row.connected_at = now
                await db.flush()
        except IntegrityError as exc:
            raise WhatsAppPhoneNumberConflictError(
                "WhatsApp phone_number_id conflicts with an existing integration."
            ) from exc

        await db.refresh(row)
        return row

    async def get_by_business_id(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        only_active_business: bool = True,
        include_access_token: bool = False,
        encryption_key: Optional[Union[str, SecretStr, bytes]] = None,
    ) -> Optional[BusinessWhatsAppIntegration]:
        """Fetch WhatsApp integration strictly scoped to `business_id`."""
        stmt = (
            select(WhatsAppIntegration)
            .join(Business, WhatsAppIntegration.business_id == Business.id)
            .where(WhatsAppIntegration.business_id == business_id)
            .execution_options(populate_existing=True)
        )
        if only_active_business:
            stmt = stmt.where(Business.is_active == True)  # noqa: E712

        row = (await db.execute(stmt)).scalar_one_or_none()
        if row is None:
            return None

        return _to_integration_view(
            row,
            include_access_token=include_access_token,
            encryption_key=encryption_key,
        )

    async def get_by_phone_number_id(
        self,
        db: AsyncSession,
        *,
        phone_number_id: str,
        only_enabled: bool = True,
        only_active_business: bool = True,
        include_access_token: bool = False,
        encryption_key: Optional[Union[str, SecretStr, bytes]] = None,
    ) -> Optional[BusinessWhatsAppIntegration]:
        """Resolve an active business tenant server-side from verified webhook `phone_number_id`."""
        if not isinstance(phone_number_id, str) or not phone_number_id.strip():
            return None

        clean_phone_id = phone_number_id.strip()
        stmt = (
            select(WhatsAppIntegration)
            .join(Business, WhatsAppIntegration.business_id == Business.id)
            .where(WhatsAppIntegration.phone_number_id == clean_phone_id)
            .execution_options(populate_existing=True)
        )
        if only_enabled:
            stmt = stmt.where(WhatsAppIntegration.is_enabled == True)  # noqa: E712
        if only_active_business:
            stmt = stmt.where(Business.is_active == True)  # noqa: E712

        row = (await db.execute(stmt)).scalar_one_or_none()
        if row is None:
            return None

        return _to_integration_view(
            row,
            include_access_token=include_access_token,
            encryption_key=encryption_key,
        )

    async def get_credentials_by_business_id(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        only_enabled: bool = True,
        only_active_business: bool = True,
    ) -> Optional[WhatsAppCredentials]:
        """Fetch encrypted tenant-scoped `WhatsAppCredentials` for outbound Meta delivery."""
        stmt = (
            select(WhatsAppIntegration)
            .join(Business, WhatsAppIntegration.business_id == Business.id)
            .where(WhatsAppIntegration.business_id == business_id)
            .execution_options(populate_existing=True)
        )
        if only_enabled:
            stmt = stmt.where(WhatsAppIntegration.is_enabled == True)  # noqa: E712
        if only_active_business:
            stmt = stmt.where(Business.is_active == True)  # noqa: E712

        row = (await db.execute(stmt)).scalar_one_or_none()
        if row is None or not row.encrypted_access_token or not row.encrypted_access_token.strip():
            return None

        return WhatsAppCredentials(
            business_id=row.business_id,
            phone_number_id=row.phone_number_id,
            encrypted_access_token=row.encrypted_access_token,
        )

    async def set_enabled(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        is_enabled: bool,
    ) -> Optional[WhatsAppIntegration]:
        """Enable or disable a business's WhatsApp integration without altering credentials."""
        stmt = select(WhatsAppIntegration).where(
            WhatsAppIntegration.business_id == business_id
        )
        row = (await db.execute(stmt)).scalar_one_or_none()
        if row is None:
            return None

        row.is_enabled = bool(is_enabled)
        await db.flush()
        await db.refresh(row)
        return row

    async def disable_and_clear_credentials(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
    ) -> Optional[WhatsAppIntegration]:
        """Disable a business's WhatsApp integration and clear stored access credentials."""
        stmt = select(WhatsAppIntegration).where(
            WhatsAppIntegration.business_id == business_id
        )
        row = (await db.execute(stmt)).scalar_one_or_none()
        if row is None:
            return None

        row.is_enabled = False
        row.encrypted_access_token = None
        row.connected_at = None
        await db.flush()
        await db.refresh(row)
        return row

    async def disconnect_for_business(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
    ) -> bool:
        """Delete the business's WhatsApp integration record while preserving local data."""
        stmt = select(WhatsAppIntegration).where(
            WhatsAppIntegration.business_id == business_id
        )
        row = (await db.execute(stmt)).scalar_one_or_none()
        if row is None:
            return False

        await db.delete(row)
        await db.flush()
        return True


whatsapp_integration_repository = WhatsAppIntegrationRepository()
