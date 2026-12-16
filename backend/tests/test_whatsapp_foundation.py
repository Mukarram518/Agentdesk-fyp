"""Focused tests for Phase 11 Stage 1: WhatsApp Database, Models, Repositories & Config."""

import asyncio
import base64
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import uuid

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from pydantic import SecretStr, ValidationError
import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings, get_settings
from app.core.database import (
    async_session_factory,
    enforce_test_database_isolation,
    engine,
)
from app.core.encryption import CURRENT_KEY_VERSION
from app.models import (
    Conversation,
    ConversationChannel,
    ConversationStatus,
    Message,
    MessageDeliveryStatus,
    MessageRole,
    WebhookEvent,
    WebhookEventStatus,
    WhatsAppIntegration,
)
from app.repositories import (
    business_repository,
    conversation_repository,
    message_repository,
    webhook_event_repository,
    whatsapp_integration_repository,
)
from app.repositories.whatsapp_integration_repository import (
    WhatsAppPhoneNumberConflictError,
)


def _new_test_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")


async def _cleanup_businesses(*business_ids: uuid.UUID) -> None:
    async with async_session_factory() as db:
        for bid in business_ids:
            biz = await db.get(
                await _get_business_model(),
                bid,
            )
            if biz is not None:
                await db.delete(biz)
        await db.commit()


async def _get_business_model():
    from app.models import Business

    return Business


# ---------------------------------------------------------------------------
# 1. Alembic Migration 0016 Upgrade & Downgrade
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_alembic_0016_whatsapp_foundation_upgrade_downgrade_preserves_data():
    """Verify migration 0016 cleanly creates/reverts WhatsApp schema while preserving existing data."""
    enforce_test_database_isolation(get_settings().async_database_url)

    backend_dir = Path(__file__).resolve().parents[1]
    alembic_cfg = Config(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))

    script = ScriptDirectory.from_config(alembic_cfg)
    assert script.get_current_head() in (
        "0017_whatsapp_delivery_states",
        "0018_analytics_snapshots",
        "0019_notification_email",
        "0020_notifications_system",
        "0021_auth_verify_and_reset",
    )
    rev = script.get_revision("0016_whatsapp_foundation")
    assert rev is not None
    assert rev.down_revision == "0015_google_calendar_fields"
    rev_0017 = script.get_revision("0017_whatsapp_delivery_states")
    assert rev_0017 is not None
    assert rev_0017.down_revision == "0016_whatsapp_foundation"

    # Ensure test database starts at head before creating rows and testing downgrade/upgrade
    await engine.dispose()
    await asyncio.to_thread(command.upgrade, alembic_cfg, "head")
    await engine.dispose()

    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db,
            name="Pre-0016 Clinic",
            slug=f"pre-0016-{uuid.uuid4().hex[:8]}",
        )
        conv = await conversation_repository.create_conversation(
            db,
            business_id=biz.id,
            channel=ConversationChannel.WEB.value,
        )
        msg = await message_repository.create_message(
            db,
            conversation_id=conv.id,
            business_id=biz.id,
            role=MessageRole.USER.value,
            content="Existing web message before 0016 downgrade",
        )
        await db.commit()
        biz_id = biz.id
        conv_id = conv.id
        msg_id = msg.id

    def _inspect_schema(sync_conn):
        inspector = inspect(sync_conn)
        return {
            "tables": set(inspector.get_table_names()),
            "conv_cols": {c["name"]: c for c in inspector.get_columns("conversations")},
            "msg_cols": {c["name"]: c for c in inspector.get_columns("messages")},
            "conv_indexes": {i["name"]: i for i in inspector.get_indexes("conversations")},
            "msg_indexes": {i["name"]: i for i in inspector.get_indexes("messages")},
            "wa_cols": (
                {c["name"]: c for c in inspector.get_columns("whatsapp_integrations")}
                if inspector.has_table("whatsapp_integrations")
                else {}
            ),
            "wa_indexes": (
                {i["name"]: i for i in inspector.get_indexes("whatsapp_integrations")}
                if inspector.has_table("whatsapp_integrations")
                else {}
            ),
            "wh_cols": (
                {c["name"]: c for c in inspector.get_columns("webhook_events")}
                if inspector.has_table("webhook_events")
                else {}
            ),
            "wh_uniques": (
                {u["name"]: u for u in inspector.get_unique_constraints("webhook_events")}
                if inspector.has_table("webhook_events")
                else {}
            ),
        }

    await engine.dispose()
    try:
        try:
            await asyncio.to_thread(
                command.downgrade, alembic_cfg, "0015_google_calendar_fields"
            )
            async with engine.connect() as conn:
                down_info = await conn.run_sync(_inspect_schema)
                rev_row = await conn.execute(
                    text("SELECT version_num FROM alembic_version LIMIT 1")
                )
                assert rev_row.scalar_one() == "0015_google_calendar_fields"
                biz_name = (
                    await conn.execute(
                        text("SELECT name FROM businesses WHERE id = :id"),
                        {"id": biz_id},
                    )
                ).scalar_one_or_none()
                msg_content = (
                    await conn.execute(
                        text("SELECT content FROM messages WHERE id = :id"),
                        {"id": msg_id},
                    )
                ).scalar_one_or_none()

            assert "whatsapp_integrations" not in down_info["tables"]
            assert "webhook_events" not in down_info["tables"]
            assert "external_contact_id" not in down_info["conv_cols"]
            assert "external_message_id" not in down_info["msg_cols"]
            assert "delivery_status" not in down_info["msg_cols"]
            assert "delivery_status_updated_at" not in down_info["msg_cols"]
            assert biz_name == "Pre-0016 Clinic"
            assert msg_content == "Existing web message before 0016 downgrade"
        finally:
            await asyncio.to_thread(command.upgrade, alembic_cfg, "head")
            await engine.dispose()

        async with engine.connect() as conn:
            up_info = await conn.run_sync(_inspect_schema)
            rev_row = await conn.execute(
                text("SELECT version_num FROM alembic_version LIMIT 1")
            )
            assert rev_row.scalar_one() == script.get_current_head()
            msg_row = (
                await conn.execute(
                    text(
                        """
                        SELECT content, external_message_id, delivery_status
                        FROM messages
                        WHERE id = :id
                        """
                    ),
                    {"id": msg_id},
                )
            ).one()
            conv_row = (
                await conn.execute(
                    text("SELECT external_contact_id FROM conversations WHERE id = :id"),
                    {"id": conv_id},
                )
            ).one()

        assert "whatsapp_integrations" in up_info["tables"]
        assert "webhook_events" in up_info["tables"]
        assert set(up_info["wa_cols"].keys()) >= {
            "id",
            "business_id",
            "phone_number_id",
            "waba_id",
            "display_phone_number",
            "encrypted_access_token",
            "is_enabled",
            "connected_at",
            "created_at",
            "updated_at",
        }
        assert up_info["wa_indexes"]["ix_whatsapp_integrations_phone_number_id"]["unique"] is True
        assert set(up_info["wh_cols"].keys()) >= {
            "id",
            "provider",
            "external_event_id",
            "event_type",
            "business_id",
            "status",
            "error_code",
            "processed_at",
            "created_at",
        }
        assert "uq_webhook_events_provider_external_event_id" in up_info["wh_uniques"]
        assert up_info["conv_cols"]["external_contact_id"]["nullable"] is True
        assert "uq_conversations_active_whatsapp_contact" in up_info["conv_indexes"]
        assert up_info["msg_cols"]["external_message_id"]["nullable"] is True
        assert up_info["msg_cols"]["delivery_status"]["nullable"] is True
        assert up_info["msg_cols"]["delivery_status_updated_at"]["nullable"] is True
        assert "uq_messages_business_external_message_id" in up_info["msg_indexes"]
        assert msg_row == ("Existing web message before 0016 downgrade", None, None)
        assert conv_row == (None,)
    finally:
        await _cleanup_businesses(biz_id)


@pytest.mark.asyncio
async def test_alembic_0017_downgrade_succeeds_without_sending_or_ambiguous_rows():
    """Verify 0017 downgrades cleanly to 0016 when no 'sending' or 'ambiguous' messages exist."""
    backend_dir = Path(__file__).resolve().parents[1]
    alembic_cfg = Config(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))

    await engine.dispose()
    await asyncio.to_thread(command.upgrade, alembic_cfg, "head")
    await engine.dispose()

    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db,
            name="Clean 0017 Downgrade",
            slug=f"clean-0017-{uuid.uuid4().hex[:8]}",
        )
        conv = await conversation_repository.create_conversation(
            db,
            business_id=biz.id,
            channel=ConversationChannel.WHATSAPP.value,
            external_contact_id="+923001112233",
        )
        pending_msg = await message_repository.create_message(
            db,
            conversation_id=conv.id,
            business_id=biz.id,
            role=MessageRole.ASSISTANT.value,
            content="Pending outbound message",
            delivery_status=MessageDeliveryStatus.PENDING.value,
        )
        sent_msg = await message_repository.create_message(
            db,
            conversation_id=conv.id,
            business_id=biz.id,
            role=MessageRole.ASSISTANT.value,
            content="Sent outbound message",
            external_message_id=f"wamid.0017.{uuid.uuid4().hex}",
            delivery_status=MessageDeliveryStatus.SENT.value,
        )
        await db.commit()
        biz_id = biz.id
        pending_msg_id = pending_msg.id
        sent_msg_id = sent_msg.id

    await engine.dispose()
    try:
        try:
            await asyncio.to_thread(
                command.downgrade, alembic_cfg, "0016_whatsapp_foundation"
            )
            async with engine.connect() as conn:
                rev_row = await conn.execute(
                    text("SELECT version_num FROM alembic_version LIMIT 1")
                )
                assert rev_row.scalar_one() == "0016_whatsapp_foundation"

                # At 0016, 'sending' / 'ambiguous' must be rejected by check constraint
                with pytest.raises(IntegrityError):
                    async with conn.begin_nested():
                        await conn.execute(
                            text(
                                """
                                INSERT INTO messages (conversation_id, business_id, role, content, delivery_status)
                                VALUES (:cid, :bid, 'assistant', 'Bad status for 0016', 'ambiguous')
                                """
                            ),
                            {"cid": conv.id, "bid": biz_id},
                        )

                statuses = (
                    await conn.execute(
                        text(
                            "SELECT id, delivery_status FROM messages WHERE id IN (:p_id, :s_id)"
                        ),
                        {"p_id": pending_msg_id, "s_id": sent_msg_id},
                    )
                ).all()
                status_map = {row[0]: row[1] for row in statuses}
                assert status_map[pending_msg_id] == "pending"
                assert status_map[sent_msg_id] == "sent"
        finally:
            await asyncio.to_thread(command.upgrade, alembic_cfg, "head")
            await engine.dispose()

        async with engine.connect() as conn:
            rev_row = await conn.execute(
                text("SELECT version_num FROM alembic_version LIMIT 1")
            )
            assert rev_row.scalar_one() in (
                "0018_analytics_snapshots",
                "0019_notification_email",
                "0020_notifications_system",
                "0021_auth_verify_and_reset",
            )
    finally:
        await _cleanup_businesses(biz_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("blocking_status", ["sending", "ambiguous"])
async def test_alembic_0017_downgrade_blocks_when_sending_or_ambiguous_rows_exist(
    blocking_status: str,
):
    """Verify 0017 downgrade fails explicitly with actionable error and preserves data intact."""
    backend_dir = Path(__file__).resolve().parents[1]
    alembic_cfg = Config(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))

    await engine.dispose()
    await asyncio.to_thread(command.upgrade, alembic_cfg, "head")
    await engine.dispose()

    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db,
            name=f"Block {blocking_status}",
            slug=f"blk-{blocking_status}-{uuid.uuid4().hex[:8]}",
        )
        conv = await conversation_repository.create_conversation(
            db,
            business_id=biz.id,
            channel=ConversationChannel.WHATSAPP.value,
            external_contact_id="+923001112233",
        )
        blocked_msg = await message_repository.create_message(
            db,
            conversation_id=conv.id,
            business_id=biz.id,
            role=MessageRole.ASSISTANT.value,
            content=f"Row in {blocking_status} state",
            delivery_status=blocking_status,
        )
        await db.commit()
        biz_id = biz.id
        blocked_msg_id = blocked_msg.id

    await engine.dispose()
    try:
        await asyncio.to_thread(
            command.downgrade, alembic_cfg, "0017_whatsapp_delivery_states"
        )
        with pytest.raises(RuntimeError) as exc_info:
            await asyncio.to_thread(
                command.downgrade, alembic_cfg, "0016_whatsapp_foundation"
            )
        err_msg = str(exc_info.value).lower()
        assert "reconciliation" in err_msg
        assert blocking_status in err_msg
        assert "duplicate" in err_msg

        await engine.dispose()
        async with async_session_factory() as db:
            rev_row = await db.execute(
                text("SELECT version_num FROM alembic_version LIMIT 1")
            )
            assert rev_row.scalar_one() == "0017_whatsapp_delivery_states"

            persisted = await message_repository.get_by_id(
                db, blocked_msg_id, business_id=biz_id
            )
            assert persisted is not None
            assert persisted.delivery_status == blocking_status
    finally:
        await asyncio.to_thread(command.upgrade, alembic_cfg, "head")
        await engine.dispose()
        await _cleanup_businesses(biz_id)


# ---------------------------------------------------------------------------
# 2. Model Constraints & Database Check Guards
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_whatsapp_model_check_constraints_reject_invalid_values():
    """Verify check constraints on whatsapp_integrations, webhook_events, conversations, and messages."""
    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db,
            name="Constraint Biz",
            slug=f"wa-constraint-{uuid.uuid4().hex[:8]}",
        )
        conv = await conversation_repository.create_conversation(
            db,
            business_id=biz.id,
            channel=ConversationChannel.WHATSAPP.value,
            external_contact_id="+923001112233",
        )
        await db.commit()
        biz_id = biz.id
        conv_id = conv.id

        try:
            # Blank phone_number_id rejected
            with pytest.raises(IntegrityError):
                async with db.begin_nested():
                    db.add(WhatsAppIntegration(business_id=biz_id, phone_number_id="   "))
                    await db.flush()

            # Invalid webhook_events.status rejected
            with pytest.raises(IntegrityError):
                async with db.begin_nested():
                    db.add(
                        WebhookEvent(
                            provider="whatsapp",
                            external_event_id=f"wamid.{uuid.uuid4().hex}",
                            event_type="inbound_message",
                            business_id=biz_id,
                            status="unknown_state",
                        )
                    )
                    await db.flush()

            # Blank conversations.external_contact_id rejected
            with pytest.raises(IntegrityError):
                async with db.begin_nested():
                    db.add(
                        Conversation(
                            business_id=biz_id,
                            channel=ConversationChannel.WHATSAPP.value,
                            external_contact_id="   ",
                        )
                    )
                    await db.flush()

            # Invalid messages.delivery_status rejected
            with pytest.raises(IntegrityError):
                async with db.begin_nested():
                    db.add(
                        Message(
                            conversation_id=conv_id,
                            business_id=biz_id,
                            role=MessageRole.ASSISTANT.value,
                            content="Test message",
                            external_message_id=f"wamid.out.{uuid.uuid4().hex}",
                            delivery_status="invalid_status",
                        )
                    )
                    await db.flush()
        finally:
            await _cleanup_businesses(biz_id)


# ---------------------------------------------------------------------------
# 3. WhatsAppIntegrationRepository Encryption, Tenant Isolation & Lookup
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_whatsapp_integration_repository_encryption_and_tenant_isolation(monkeypatch):
    """Verify encrypted token storage, tenant AAD isolation, phone conflict guard, and disconnect."""
    test_key = _new_test_key()
    monkeypatch.setattr(get_settings(), "ENCRYPTION_KEY", SecretStr(test_key))

    token_a = "EAAG-secret-whatsapp-token-tenant-a"
    token_b = "EAAG-secret-whatsapp-token-tenant-b"
    phone_a = f"1000{uuid.uuid4().hex[:10]}"
    phone_b = f"2000{uuid.uuid4().hex[:10]}"

    async with async_session_factory() as db:
        biz_a = await business_repository.create_business(
            db,
            name="WA Biz A",
            slug=f"wa-a-{uuid.uuid4().hex[:8]}",
        )
        biz_b = await business_repository.create_business(
            db,
            name="WA Biz B",
            slug=f"wa-b-{uuid.uuid4().hex[:8]}",
        )
        conv_a = await conversation_repository.create_conversation(
            db,
            business_id=biz_a.id,
            channel=ConversationChannel.WHATSAPP.value,
            external_contact_id="+923001234567",
        )
        await db.commit()
        biz_a_id = biz_a.id
        biz_b_id = biz_b.id
        conv_a_id = conv_a.id

        try:
            row_a = await whatsapp_integration_repository.upsert_for_business(
                db,
                business_id=biz_a_id,
                phone_number_id=phone_a,
                waba_id="waba-a-1",
                display_phone_number="+1 555 010 0001",
                access_token=token_a,
            )
            assert row_a is not None
            assert row_a.encrypted_access_token is not None
            assert row_a.encrypted_access_token.startswith(f"{CURRENT_KEY_VERSION}:")
            assert token_a not in row_a.encrypted_access_token
            assert token_a not in repr(row_a)

            await whatsapp_integration_repository.upsert_for_business(
                db,
                business_id=biz_b_id,
                phone_number_id=phone_b,
                access_token=token_b,
            )
            await db.commit()

            # Default lookup hides decrypted token
            view_no_token = await whatsapp_integration_repository.get_by_business_id(
                db,
                business_id=biz_a_id,
            )
            assert view_no_token is not None
            assert view_no_token.has_access_token is True
            assert view_no_token.access_token is None
            assert token_a not in repr(view_no_token)

            # Phone lookup resolves exact tenant server-side and decrypts token
            resolved_a = await whatsapp_integration_repository.get_by_phone_number_id(
                db,
                phone_number_id=phone_a,
                include_access_token=True,
            )
            assert resolved_a is not None
            assert resolved_a.business_id == biz_a_id
            assert resolved_a.access_token == token_a

            # Business B cannot claim Business A's phone_number_id
            with pytest.raises(WhatsAppPhoneNumberConflictError):
                await whatsapp_integration_repository.upsert_for_business(
                    db,
                    business_id=biz_b_id,
                    phone_number_id=phone_a,
                    access_token=token_b,
                )

            # Disabling hides from active webhook resolution while keeping tenant view
            await whatsapp_integration_repository.set_enabled(
                db,
                business_id=biz_a_id,
                is_enabled=False,
            )
            await db.commit()
            assert (
                await whatsapp_integration_repository.get_by_phone_number_id(
                    db,
                    phone_number_id=phone_a,
                )
                is None
            )
            assert (
                await whatsapp_integration_repository.get_by_business_id(
                    db,
                    business_id=biz_a_id,
                )
                is not None
            )

            # Disconnect removes integration without deleting local conversations
            assert (
                await whatsapp_integration_repository.disconnect_for_business(
                    db,
                    business_id=biz_a_id,
                )
                is True
            )
            await db.commit()
            assert (
                await whatsapp_integration_repository.get_by_business_id(
                    db,
                    business_id=biz_a_id,
                )
                is None
            )
            preserved_conv = await conversation_repository.get_by_id(
                db,
                business_id=biz_a_id,
                conversation_id=conv_a_id,
            )
            assert preserved_conv is not None
        finally:
            await _cleanup_businesses(biz_a_id, biz_b_id)


# ---------------------------------------------------------------------------
# 4. Atomic WebhookEvent Deduplication & Status Updates
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_webhook_event_atomic_deduplication_and_status_updates():
    """Verify concurrent duplicate webhook inserts yield exactly 1 created=True and scoped status updates."""
    event_id = f"wamid.concurrent.{uuid.uuid4().hex}"
    created_ids = []

    async with async_session_factory() as db:
        biz = await business_repository.create_business(
            db,
            name="Webhook Dedup Biz",
            slug=f"wh-dedup-{uuid.uuid4().hex[:8]}",
        )
        await db.commit()
        biz_id = biz.id

    async def _attempt_insert():
        async with async_session_factory() as sess:
            row, created = await webhook_event_repository.record_if_new(
                sess,
                provider="whatsapp",
                external_event_id=event_id,
                event_type="inbound_message",
                business_id=biz_id,
            )
            await sess.commit()
            return row.id, created

    try:
        results = await asyncio.gather(*(_attempt_insert() for _ in range(5)))
        returned_ids = {row_id for row_id, _ in results}
        created_flags = [created for _, created in results]

        assert len(returned_ids) == 1
        assert created_flags.count(True) == 1
        assert created_flags.count(False) == 4
        only_id = next(iter(returned_ids))
        created_ids.append(only_id)

        async with async_session_factory() as db:
            # Same external_event_id under another provider is separate
            other_row, other_created = await webhook_event_repository.record_if_new(
                db,
                provider="other_provider",
                external_event_id=event_id,
                event_type="inbound_message",
                business_id=biz_id,
            )
            assert other_created is True
            created_ids.append(other_row.id)

            # Tenant-scoped mark_status rejects wrong business_id
            wrong_tenant = await webhook_event_repository.mark_status(
                db,
                event_id=only_id,
                business_id=uuid.uuid4(),
                status=WebhookEventStatus.PROCESSED.value,
            )
            assert wrong_tenant is None

            updated = await webhook_event_repository.mark_status(
                db,
                event_id=only_id,
                business_id=biz_id,
                status=WebhookEventStatus.FAILED.value,
                error_code="rate_limit_429\nignored",
            )
            await db.commit()
            assert updated is not None
            assert updated.status == WebhookEventStatus.FAILED.value
            assert updated.processed_at is not None
            assert updated.error_code == "rate_limit_429 ignored"
    finally:
        async with async_session_factory() as db:
            for eid in created_ids:
                ev = await db.get(WebhookEvent, eid)
                if ev is not None:
                    await db.delete(ev)
            await db.commit()
        await _cleanup_businesses(biz_id)


# ---------------------------------------------------------------------------
# 5. Active WhatsApp Conversation Lookup & Partial Unique Index
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_whatsapp_conversation_lookup_and_active_uniqueness():
    """Verify atomic active WhatsApp conversation resolution, concurrency safety, and tenant isolation."""
    customer_phone = "+923007654321"

    async with async_session_factory() as db:
        biz_a = await business_repository.create_business(
            db,
            name="Conv Biz A",
            slug=f"conv-a-{uuid.uuid4().hex[:8]}",
        )
        biz_b = await business_repository.create_business(
            db,
            name="Conv Biz B",
            slug=f"conv-b-{uuid.uuid4().hex[:8]}",
        )
        await db.commit()
        biz_a_id = biz_a.id
        biz_b_id = biz_b.id

    async def _get_or_create_for_a():
        async with async_session_factory() as sess:
            conv, created = await conversation_repository.get_or_create_active_whatsapp_conversation(
                sess,
                business_id=biz_a_id,
                external_contact_id=customer_phone,
                language="ur",
            )
            await sess.commit()
            return conv.id, created

    try:
        race_results = await asyncio.gather(*(_get_or_create_for_a() for _ in range(4)))
        conv_ids = {cid for cid, _ in race_results}
        created_flags = [created for _, created in race_results]

        assert len(conv_ids) == 1
        assert created_flags.count(True) == 1
        assert created_flags.count(False) == 3
        first_conv_id = next(iter(conv_ids))

        async with async_session_factory() as db:
            # Same customer phone on Business B gets a distinct isolated conversation
            conv_b, created_b = await conversation_repository.get_or_create_active_whatsapp_conversation(
                db,
                business_id=biz_b_id,
                external_contact_id=customer_phone,
            )
            assert created_b is True
            assert conv_b.id != first_conv_id

            # Closing Business A's active thread allows opening a new active WhatsApp thread
            await conversation_repository.close_conversation(
                db,
                business_id=biz_a_id,
                conversation_id=first_conv_id,
                status=ConversationStatus.COMPLETED.value,
            )
            await db.commit()

            next_conv_a, created_next = await conversation_repository.get_or_create_active_whatsapp_conversation(
                db,
                business_id=biz_a_id,
                external_contact_id=customer_phone,
            )
            assert created_next is True
            assert next_conv_a.id != first_conv_id
    finally:
        await _cleanup_businesses(biz_a_id, biz_b_id)


# ---------------------------------------------------------------------------
# 6. External Message ID Uniqueness & Delivery Status Tracking
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_whatsapp_message_idempotency_and_delivery_status():
    """Verify tenant-scoped external_message_id uniqueness and monotonic delivery_status updates."""
    shared_wamid = f"wamid.HBgM.{uuid.uuid4().hex}"

    async with async_session_factory() as db:
        biz_a = await business_repository.create_business(
            db,
            name="Msg Biz A",
            slug=f"msg-a-{uuid.uuid4().hex[:8]}",
        )
        biz_b = await business_repository.create_business(
            db,
            name="Msg Biz B",
            slug=f"msg-b-{uuid.uuid4().hex[:8]}",
        )
        conv_a = await conversation_repository.create_conversation(
            db,
            business_id=biz_a.id,
            channel=ConversationChannel.WHATSAPP.value,
            external_contact_id="+923001110001",
        )
        conv_b = await conversation_repository.create_conversation(
            db,
            business_id=biz_b.id,
            channel=ConversationChannel.WHATSAPP.value,
            external_contact_id="+923001110002",
        )
        await db.commit()
        biz_a_id = biz_a.id
        biz_b_id = biz_b.id
        conv_a_id = conv_a.id
        conv_b_id = conv_b.id

        try:
            inbound_1, created_1 = await message_repository.create_whatsapp_message_idempotent(
                db,
                conversation_id=conv_a_id,
                business_id=biz_a_id,
                role=MessageRole.USER.value,
                content="Assalam o Alaikum, clinic timing kya hai?",
                external_message_id=shared_wamid,
            )
            inbound_dup, created_dup = await message_repository.create_whatsapp_message_idempotent(
                db,
                conversation_id=conv_a_id,
                business_id=biz_a_id,
                role=MessageRole.USER.value,
                content="Duplicate delivery",
                external_message_id=shared_wamid,
            )
            assert created_1 is True
            assert created_dup is False
            assert inbound_dup.id == inbound_1.id

            # Same external_message_id is isolated per business
            other_biz_msg, other_created = await message_repository.create_whatsapp_message_idempotent(
                db,
                conversation_id=conv_b_id,
                business_id=biz_b_id,
                role=MessageRole.USER.value,
                content="Tenant B message",
                external_message_id=shared_wamid,
            )
            assert other_created is True
            assert other_biz_msg.id != inbound_1.id

            # Outbound assistant reply with initial pending status & delivery status progression
            outbound_wamid = f"wamid.out.{uuid.uuid4().hex}"
            reply_msg, reply_created = await message_repository.create_whatsapp_message_idempotent(
                db,
                conversation_id=conv_a_id,
                business_id=biz_a_id,
                role=MessageRole.ASSISTANT.value,
                content="Walaikum Assalam, clinic subah 9 se shaam 5 tak khula hai.",
                external_message_id=outbound_wamid,
                reply_to_id=inbound_1.id,
                delivery_status=MessageDeliveryStatus.PENDING.value,
            )
            assert reply_created is True
            assert reply_msg.delivery_status == MessageDeliveryStatus.PENDING.value

            # Tenant isolation: Business B cannot mutate Business A's delivery status
            cross_tenant_update = await message_repository.update_delivery_status_by_external_message_id(
                db,
                business_id=biz_b_id,
                external_message_id=outbound_wamid,
                delivery_status=MessageDeliveryStatus.DELIVERED.value,
            )
            assert cross_tenant_update is None

            t1 = datetime.now(timezone.utc)
            t2 = t1 + timedelta(seconds=5)
            sent_msg = await message_repository.update_delivery_status_by_external_message_id(
                db,
                business_id=biz_a_id,
                external_message_id=outbound_wamid,
                delivery_status=MessageDeliveryStatus.SENT.value,
                status_timestamp=t1,
            )
            assert sent_msg is not None and sent_msg.delivery_status == MessageDeliveryStatus.SENT.value

            read_msg = await message_repository.update_delivery_status_by_external_message_id(
                db,
                business_id=biz_a_id,
                external_message_id=outbound_wamid,
                delivery_status=MessageDeliveryStatus.READ.value,
                status_timestamp=t2,
            )
            assert read_msg is not None and read_msg.delivery_status == MessageDeliveryStatus.READ.value

            # Out-of-order older status callback does not overwrite 'read' backwards
            stale_msg = await message_repository.update_delivery_status_by_external_message_id(
                db,
                business_id=biz_a_id,
                external_message_id=outbound_wamid,
                delivery_status=MessageDeliveryStatus.DELIVERED.value,
                status_timestamp=t1,
            )
            assert stale_msg is not None and stale_msg.delivery_status == MessageDeliveryStatus.READ.value
            await db.commit()
        finally:
            await _cleanup_businesses(biz_a_id, biz_b_id)


# ---------------------------------------------------------------------------
# 7. Configuration Defaults & Validation
# ---------------------------------------------------------------------------


def test_whatsapp_configuration_defaults_and_validation():
    """Verify Settings defaults, SecretStr redaction, and validator guards for WHATSAPP_*."""
    cfg = Settings(_env_file=None)
    assert cfg.WHATSAPP_PROVIDER == "mock"
    assert cfg.WHATSAPP_APP_SECRET is None
    assert cfg.WHATSAPP_VERIFY_TOKEN is None
    assert cfg.WHATSAPP_API_VERSION == "v27.0"
    assert cfg.WHATSAPP_TIMEOUT_SECONDS == 10.0

    # Valid Meta configuration wraps secrets in SecretStr and accepts vNN.0 versions
    meta_cfg = Settings(
        _env_file=None,
        WHATSAPP_PROVIDER="META",
        WHATSAPP_APP_SECRET="app-secret-value-not-for-logs",
        WHATSAPP_VERIFY_TOKEN="verify-token-value-not-for-logs",
        WHATSAPP_API_VERSION=" v27.0 ",
        WHATSAPP_TIMEOUT_SECONDS=15.0,
    )
    assert meta_cfg.WHATSAPP_PROVIDER == "meta"
    assert isinstance(meta_cfg.WHATSAPP_APP_SECRET, SecretStr)
    assert isinstance(meta_cfg.WHATSAPP_VERIFY_TOKEN, SecretStr)
    assert meta_cfg.WHATSAPP_API_VERSION == "v27.0"
    assert Settings(_env_file=None, WHATSAPP_API_VERSION="v22.0").WHATSAPP_API_VERSION == "v22.0"
    assert "app-secret-value-not-for-logs" not in repr(meta_cfg)
    assert "verify-token-value-not-for-logs" not in repr(meta_cfg)

    # Blank secrets normalize to None
    blank_secrets_cfg = Settings(
        _env_file=None,
        WHATSAPP_APP_SECRET="   ",
        WHATSAPP_VERIFY_TOKEN="",
    )
    assert blank_secrets_cfg.WHATSAPP_APP_SECRET is None
    assert blank_secrets_cfg.WHATSAPP_VERIFY_TOKEN is None

    # Invalid providers, versions, and timeouts are rejected
    for bad_provider in ("", "twilio", "whatsapp_web"):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, WHATSAPP_PROVIDER=bad_provider)

    for bad_version in ("", "21.0", "v21", "v21.0/../evil"):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, WHATSAPP_API_VERSION=bad_version)

    for bad_timeout in (0, -1.5, 61.0):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, WHATSAPP_TIMEOUT_SECONDS=bad_timeout)
