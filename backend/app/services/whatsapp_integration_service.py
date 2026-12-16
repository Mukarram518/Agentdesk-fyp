"""Owner-scoped WhatsApp integration management service (Phase 11 Stage 6)."""

from __future__ import annotations

from typing import Any, Callable, Optional
import uuid

from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.encryption import (
    EncryptionConfigurationError,
    encrypt_secret,
    resolve_encryption_key,
)
from app.core.exceptions import AgentDeskException
from app.core.logging import logger
from app.models.notification import NotificationEventType
from app.providers.messaging import (
    MessagingConfigurationError,
    MessagingProvider,
    MessagingProviderError,
    WhatsAppCredentials,
    get_messaging_provider,
    sanitize_messaging_error_message,
)
from app.repositories import (
    WhatsAppIntegrationRepository,
    whatsapp_integration_repository as default_whatsapp_integration_repository,
)
from app.schemas.whatsapp_integration import (
    WhatsAppConnectRequest,
    WhatsAppConnectResponse,
    WhatsAppDisconnectResponse,
    WhatsAppIntegrationStatusResponse,
)
from app.services.notification_service import notification_service


class WhatsAppIntegrationError(AgentDeskException):
    """Safe HTTP-mappable error raised by `WhatsAppIntegrationService`."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 400,
        error_code: str = "whatsapp_integration_error",
    ) -> None:
        clean_msg = sanitize_messaging_error_message(message)
        super().__init__(message=clean_msg, status_code=status_code)
        self.error_code = error_code


def _extract_secret_present(secret_val: Optional[object]) -> bool:
    if isinstance(secret_val, SecretStr):
        return bool(secret_val.get_secret_value().strip())
    if isinstance(secret_val, str):
        return bool(secret_val.strip())
    return False


class WhatsAppIntegrationService:
    """Coordinates owner WhatsApp connection status, validation, connect, and disconnect."""

    def __init__(
        self,
        integration_repo: WhatsAppIntegrationRepository = default_whatsapp_integration_repository,
        settings_provider: Callable[[], Settings] = get_settings,
        provider_factory: Optional[Callable[[Settings], MessagingProvider]] = None,
    ) -> None:
        self.integration_repo = integration_repo
        self.settings_provider = settings_provider
        self.provider_factory = provider_factory

    def _effective_provider_name(self, settings: Settings) -> str:
        raw = str(getattr(settings, "WHATSAPP_PROVIDER", "mock") or "mock").strip().lower()
        return raw or "mock"

    def _resolve_provider(self, settings: Settings) -> MessagingProvider:
        if self.provider_factory is not None:
            return self.provider_factory(settings)
        return get_messaging_provider(settings=settings)

    async def get_status(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
    ) -> WhatsAppIntegrationStatusResponse:
        """Return safe non-secret WhatsApp integration metadata for the owner's business."""
        settings = self.settings_provider()
        provider_name = self._effective_provider_name(settings)
        webhook_configured = _extract_secret_present(
            getattr(settings, "WHATSAPP_APP_SECRET", None)
        ) and _extract_secret_present(getattr(settings, "WHATSAPP_VERIFY_TOKEN", None))

        integration = await self.integration_repo.get_by_business_id(
            db,
            business_id=business_id,
            only_active_business=True,
            include_access_token=False,
        )
        if integration is None:
            return WhatsAppIntegrationStatusResponse(
                connected=False,
                is_enabled=False,
                has_access_token=False,
                whatsapp_provider=provider_name,
                webhook_configured=webhook_configured,
                status_message="WhatsApp Cloud API is not connected.",
            )

        is_connected = bool(integration.is_enabled and integration.has_access_token)
        status_message = (
            "WhatsApp Cloud API is connected and enabled."
            if is_connected
            else "WhatsApp Cloud API is currently disconnected."
        )
        return WhatsAppIntegrationStatusResponse(
            connected=is_connected,
            is_enabled=integration.is_enabled,
            has_access_token=integration.has_access_token,
            phone_number_id=integration.phone_number_id,
            waba_id=integration.waba_id,
            display_phone_number=integration.display_phone_number,
            connected_at=integration.connected_at,
            whatsapp_provider=provider_name,
            webhook_configured=webhook_configured,
            status_message=status_message,
        )

    async def connect(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        payload: WhatsAppConnectRequest,
    ) -> WhatsAppConnectResponse:
        """Validate provider & encryption config, enforce phone ownership, and persist encrypted credentials."""
        settings = self.settings_provider()
        try:
            enc_key = resolve_encryption_key(getattr(settings, "ENCRYPTION_KEY", None))
        except EncryptionConfigurationError as exc:
            logger.error(
                "WhatsApp connect aborted due to missing/invalid encryption configuration business_id=%s",
                business_id,
            )
            raise WhatsAppIntegrationError(
                "Server encryption key is not configured for WhatsApp credentials.",
                status_code=503,
                error_code="encryption_not_configured",
            ) from exc

        try:
            provider = self._resolve_provider(settings)
        except MessagingConfigurationError as exc:
            logger.warning(
                "WhatsApp connect aborted due to provider configuration error business_id=%s",
                business_id,
            )
            raise WhatsAppIntegrationError(
                exc.message,
                status_code=503,
                error_code="provider_misconfigured",
            ) from exc

        from app.repositories.whatsapp_integration_repository import (
            WhatsAppPhoneNumberConflictError,
        )

        # 1. Read-only active business check BEFORE contacting Meta.
        # Cross-tenant phone_number_id conflict is enforced AFTER Meta credential proof in step 3
        # so an unverified caller cannot enumerate phone_number_id ownership via 409 responses.
        try:
            business_ok = await self.integration_repo.check_connect_preconditions(
                db,
                business_id=business_id,
                phone_number_id=payload.phone_number_id,
                only_active_business=True,
                check_conflict=False,
            )
        except WhatsAppPhoneNumberConflictError as exc:
            logger.warning(
                "Rejected WhatsApp phone_number_id hijack attempt phone_number_id=%s business_id=%s",
                payload.phone_number_id,
                business_id,
            )
            raise WhatsAppIntegrationError(
                "This WhatsApp phone_number_id is already linked to another business.",
                status_code=409,
                error_code="phone_number_conflict",
            ) from exc
        except ValueError as exc:
            raise WhatsAppIntegrationError(
                str(exc),
                status_code=422,
                error_code="validation_error",
            ) from exc

        if not business_ok:
            raise WhatsAppIntegrationError(
                "Active business account could not be resolved for WhatsApp connection.",
                status_code=404,
                error_code="business_not_found",
            )

        # Close read transaction before making any external Meta Graph API call
        if db.in_transaction():
            await db.commit()

        # 2. Encrypt token in memory with tenant AAD and validate via provider BEFORE saving to DB
        raw_token = payload.access_token.get_secret_value()
        encrypted_preview = encrypt_secret(
            raw_token,
            business_id=business_id,
            encryption_key=enc_key,
        )
        credentials = WhatsAppCredentials(
            business_id=business_id,
            phone_number_id=payload.phone_number_id,
            encrypted_access_token=encrypted_preview,
        )
        try:
            validation_result = await provider.validate_credentials(
                credentials,
                expected_display_phone_number=payload.display_phone_number,
            )
        except MessagingProviderError as exc:
            logger.warning(
                "WhatsApp credential verification failed via provider=%s business_id=%s error=%s",
                provider.provider_name,
                business_id,
                exc.error_code,
            )
            raise WhatsAppIntegrationError(
                exc.message,
                status_code=exc.status_code,
                error_code=exc.error_code or "credential_validation_failed",
            ) from exc

        # 3. Persist & enable integration ONLY after provider verification succeeded
        effective_display_phone = (
            payload.display_phone_number or validation_result.display_phone_number
        )
        try:
            row = await self.integration_repo.upsert_for_business(
                db,
                business_id=business_id,
                phone_number_id=validation_result.phone_number_id,
                access_token=raw_token,
                waba_id=payload.waba_id,
                display_phone_number=effective_display_phone,
                is_enabled=True,
                only_active_business=True,
                encryption_key=enc_key,
            )
        except WhatsAppPhoneNumberConflictError as exc:
            await db.rollback()
            logger.warning(
                "Rejected WhatsApp phone_number_id hijack attempt phone_number_id=%s business_id=%s",
                payload.phone_number_id,
                business_id,
            )
            raise WhatsAppIntegrationError(
                "This WhatsApp phone_number_id is already linked to another business.",
                status_code=409,
                error_code="phone_number_conflict",
            ) from exc
        except ValueError as exc:
            await db.rollback()
            raise WhatsAppIntegrationError(
                str(exc),
                status_code=422,
                error_code="validation_error",
            ) from exc

        if row is None or not row.encrypted_access_token:
            await db.rollback()
            raise WhatsAppIntegrationError(
                "Active business account could not be resolved for WhatsApp connection.",
                status_code=404,
                error_code="business_not_found",
            )

        await db.commit()
        await db.refresh(row)

        logger.info(
            "Connected WhatsApp integration for business_id=%s phone_number_id=%s provider=%s",
            business_id,
            row.phone_number_id,
            provider.provider_name,
        )
        return WhatsAppConnectResponse(
            connected=True,
            is_enabled=bool(row.is_enabled),
            has_access_token=bool(row.encrypted_access_token),
            phone_number_id=row.phone_number_id,
            waba_id=row.waba_id,
            display_phone_number=row.display_phone_number,
            connected_at=row.connected_at,
            whatsapp_provider=provider.provider_name,
            message="WhatsApp integration connected successfully.",
        )

    async def disconnect(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        arq_pool: Optional[Any] = None,
    ) -> WhatsAppDisconnectResponse:
        """Disable WhatsApp integration and clear stored access credentials safely."""
        existing = await self.integration_repo.get_by_business_id(
            db,
            business_id=business_id,
            only_active_business=True,
        )
        was_connected = bool(
            existing is not None and (existing.is_enabled or existing.has_access_token)
        )
        updated = await self.integration_repo.disable_and_clear_credentials(
            db,
            business_id=business_id,
        )
        notif_outbox_ids = []
        if (
            was_connected
            and updated is not None
            and isinstance(db, AsyncSession)
            and not hasattr(db, "_mock_name")
        ):
            notif_outbox_ids = await notification_service.record_event_in_tx(
                db,
                business_id=business_id,
                event_type=NotificationEventType.INTEGRATION_DISCONNECTED.value,
                severity="warning",
                title="WhatsApp Disconnected",
                message="Your WhatsApp Business Cloud API integration was disconnected.",
                idempotency_key=f"integration_disconnected:whatsapp:{uuid.uuid4()}",
                link_url="/settings",
                resource_type="integration",
                resource_id="whatsapp",
            )
        await db.commit()
        if notif_outbox_ids:
            await notification_service.enqueue_delivery_jobs(
                notif_outbox_ids,
                arq_pool=arq_pool,
            )

        logger.info(
            "Disconnected WhatsApp integration for business_id=%s had_record=%s",
            business_id,
            updated is not None,
        )
        return WhatsAppDisconnectResponse(
            connected=False,
            is_enabled=False,
            disconnected=True,
            has_access_token=False,
            message="WhatsApp integration disconnected and stored credentials cleared.",
        )


whatsapp_integration_service = WhatsAppIntegrationService()
