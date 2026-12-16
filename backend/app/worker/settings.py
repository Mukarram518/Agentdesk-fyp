"""AgentDesk ARQ Worker Settings and Lifecycle Configuration (Phase 5.4E.3)."""

from typing import Any, Dict

from arq import cron

from app.core.arq import get_arq_redis_settings
from app.core.database import async_session_factory, check_database_health, close_database
from app.core.logging import logger
from app.providers.embeddings import get_embedding_provider
from app.providers.email import EmailConfigurationError, get_email_provider
from app.providers.sms import SMSConfigurationError, get_sms_provider
from app.providers.storage import get_storage_provider
from app.worker.tasks import (
    deliver_notification_outbox_event,
    generate_daily_analytics_snapshots,
    notify_owner_new_lead,
    process_knowledge_file,
    process_whatsapp_inbound_event,
    recover_pending_lead_notifications,
    recover_pending_notification_deliveries,
    recover_pending_whatsapp_inbound_events,
    recover_pending_whatsapp_outbound_messages,
    send_whatsapp_outbound_message,
)


async def startup(ctx: Dict[str, Any]) -> None:
    """Worker startup hook initializing long-lived background resources and dependencies.

    Fails explicitly if any critical runtime dependency (Database, Storage, Embedding) is unreachable.
    """
    logger.info("Initializing AgentDesk ARQ worker process...")

    # 1. Verify Database connectivity
    try:
        db_health = await check_database_health()
        if db_health.get("status") != "healthy":
            raise RuntimeError(f"Database health check failed: {db_health.get('error', 'unhealthy')}")
    except Exception as exc:
        logger.critical(f"ARQ worker startup aborted: Database connection unavailable: {exc}")
        raise RuntimeError(f"Database is unavailable for ARQ worker: {exc}") from exc

    ctx["session_factory"] = async_session_factory

    # 2. Verify Storage provider initialization
    try:
        storage = get_storage_provider()
        ctx["storage_provider"] = storage
    except Exception as exc:
        logger.critical(f"ARQ worker startup aborted: Storage provider initialization failed: {exc}")
        raise RuntimeError(f"Storage provider is unavailable for ARQ worker: {exc}") from exc

    # 3. Verify Embedding provider initialization
    try:
        embedding = get_embedding_provider()
        ctx["embedding_provider"] = embedding
    except Exception as exc:
        logger.critical(f"ARQ worker startup aborted: Embedding provider initialization failed: {exc}")
        raise RuntimeError(f"Embedding provider is unavailable for ARQ worker: {exc}") from exc

    # 4. Initialize Email provider (non-fatal if omitted so document tasks remain available)
    try:
        ctx["email_provider"] = get_email_provider()
    except EmailConfigurationError as exc:
        logger.warning(
            f"ARQ worker email provider not pre-initialized: {exc.message}. "
            "Lead email notifications will fail safely until EMAIL_* settings are configured."
        )

    # 5. Initialize SMS provider (non-fatal if disabled/unconfigured)
    try:
        ctx["sms_provider"] = get_sms_provider()
    except SMSConfigurationError as exc:
        logger.warning(
            f"ARQ worker SMS provider not pre-initialized: {exc.message}. "
            "Optional SMS notifications remain inactive until SMS_* settings are configured."
        )

    logger.info("AgentDesk ARQ worker process initialized successfully with all dependencies.")


async def shutdown(ctx: Dict[str, Any]) -> None:
    """Worker shutdown hook releasing shared resources."""
    logger.info("Shutting down AgentDesk ARQ worker process...")
    await close_database()
    ctx.clear()
    logger.info("ARQ worker resources released successfully.")


class WorkerSettings:
    """Configuration class for the ARQ worker process.

    Guarantees:
    - Conservative concurrency: max_jobs = 2 to avoid memory pressure.
    - Safe execution window: job_timeout = 300 seconds (5 minutes).
    - Maximum automatic retry attempts: max_tries = 3.
    - Registered functions: process_knowledge_file.
    - Uses approved application Redis connection settings.
    """

    functions = [
        process_knowledge_file,
        notify_owner_new_lead,
        deliver_notification_outbox_event,
        process_whatsapp_inbound_event,
        send_whatsapp_outbound_message,
    ]
    cron_jobs = [
        cron(
            recover_pending_lead_notifications,
            second={0, 30},
            run_at_startup=True,
            unique=True,
        ),
        cron(
            recover_pending_notification_deliveries,
            second={0, 30},
            run_at_startup=True,
            unique=True,
        ),
        cron(
            recover_pending_whatsapp_inbound_events,
            second={0, 30},
            run_at_startup=True,
            unique=True,
        ),
        cron(
            recover_pending_whatsapp_outbound_messages,
            second={0, 30},
            run_at_startup=True,
            unique=True,
        ),
        cron(
            generate_daily_analytics_snapshots,
            hour=0,
            minute=5,
            run_at_startup=False,
            unique=True,
        ),
    ]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = get_arq_redis_settings()
    max_jobs: int = 2
    job_timeout: int = 300
    max_tries: int = 3
