"""whatsapp_integrations, webhook_events, and conversation/message WhatsApp columns (Phase 11 Stage 1)

Revision ID: 0016_whatsapp_foundation
Revises: 0015_google_calendar_fields
Create Date: 2026-12-07 13:10:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "0016_whatsapp_foundation"
down_revision: Union[str, None] = "0015_google_calendar_fields"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Create whatsapp_integrations table
    op.create_table(
        "whatsapp_integrations",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column(
            "business_id",
            postgresql.UUID(as_uuid=True),
            nullable=False,
        ),
        sa.Column("phone_number_id", sa.String(length=64), nullable=False),
        sa.Column("waba_id", sa.String(length=64), nullable=True),
        sa.Column("display_phone_number", sa.String(length=32), nullable=True),
        sa.Column("encrypted_access_token", sa.Text(), nullable=True),
        sa.Column(
            "is_enabled",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column("connected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_whatsapp_integrations")),
        sa.ForeignKeyConstraint(
            ["business_id"],
            ["businesses.id"],
            name="fk_whatsapp_integrations_business_id_businesses",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "business_id",
            name="uq_whatsapp_integrations_business_id",
        ),
        sa.CheckConstraint(
            "char_length(btrim(phone_number_id)) > 0",
            name="check_whatsapp_integrations_phone_number_id_not_blank",
        ),
    )
    op.create_index(
        "ix_whatsapp_integrations_phone_number_id",
        "whatsapp_integrations",
        ["phone_number_id"],
        unique=True,
    )

    # 2. Create webhook_events table
    op.create_table(
        "webhook_events",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("external_event_id", sa.String(length=255), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column(
            "business_id",
            postgresql.UUID(as_uuid=True),
            nullable=True,
        ),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default=sa.text("'received'"),
            nullable=False,
        ),
        sa.Column("error_code", sa.String(length=100), nullable=True),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_webhook_events")),
        sa.ForeignKeyConstraint(
            ["business_id"],
            ["businesses.id"],
            name="fk_webhook_events_business_id_businesses",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint(
            "provider",
            "external_event_id",
            name="uq_webhook_events_provider_external_event_id",
        ),
        sa.CheckConstraint(
            "char_length(btrim(provider)) > 0",
            name="check_webhook_events_provider_not_blank",
        ),
        sa.CheckConstraint(
            "char_length(btrim(external_event_id)) > 0",
            name="check_webhook_events_external_event_id_not_blank",
        ),
        sa.CheckConstraint(
            "char_length(btrim(event_type)) > 0",
            name="check_webhook_events_event_type_not_blank",
        ),
        sa.CheckConstraint(
            "status IN ('received', 'processed', 'ignored', 'failed')",
            name="check_webhook_events_status",
        ),
    )
    op.create_index(
        "ix_webhook_events_business_id",
        "webhook_events",
        ["business_id"],
        unique=False,
    )
    op.create_index(
        "ix_webhook_events_status",
        "webhook_events",
        ["status"],
        unique=False,
    )

    # 3. Extend conversations with nullable external_contact_id & active WhatsApp thread uniqueness
    op.add_column(
        "conversations",
        sa.Column("external_contact_id", sa.String(length=64), nullable=True),
    )
    op.create_check_constraint(
        "check_conversations_external_contact_not_blank",
        "conversations",
        sa.text("external_contact_id IS NULL OR char_length(btrim(external_contact_id)) > 0"),
    )
    op.create_index(
        "uq_conversations_active_whatsapp_contact",
        "conversations",
        ["business_id", "external_contact_id"],
        unique=True,
        postgresql_where=sa.text(
            "channel = 'whatsapp' AND status = 'active' AND external_contact_id IS NOT NULL"
        ),
    )

    # 4. Extend messages with nullable external_message_id and delivery status tracking
    op.add_column(
        "messages",
        sa.Column("external_message_id", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "messages",
        sa.Column("delivery_status", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "messages",
        sa.Column("delivery_status_updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        "check_messages_external_message_id_not_blank",
        "messages",
        sa.text("external_message_id IS NULL OR char_length(btrim(external_message_id)) > 0"),
    )
    op.create_check_constraint(
        "check_messages_delivery_status",
        "messages",
        sa.text(
            "delivery_status IS NULL OR delivery_status IN "
            "('pending', 'sent', 'delivered', 'read', 'failed')"
        ),
    )
    op.create_index(
        "uq_messages_business_external_message_id",
        "messages",
        ["business_id", "external_message_id"],
        unique=True,
        postgresql_where=sa.text("external_message_id IS NOT NULL"),
    )


def downgrade() -> None:
    # 1. Revert messages additions
    op.drop_index(
        "uq_messages_business_external_message_id",
        table_name="messages",
        postgresql_where=sa.text("external_message_id IS NOT NULL"),
    )
    op.drop_constraint(
        "check_messages_delivery_status",
        "messages",
        type_="check",
    )
    op.drop_constraint(
        "check_messages_external_message_id_not_blank",
        "messages",
        type_="check",
    )
    op.drop_column("messages", "delivery_status_updated_at")
    op.drop_column("messages", "delivery_status")
    op.drop_column("messages", "external_message_id")

    # 2. Revert conversations additions
    op.drop_index(
        "uq_conversations_active_whatsapp_contact",
        table_name="conversations",
        postgresql_where=sa.text(
            "channel = 'whatsapp' AND status = 'active' AND external_contact_id IS NOT NULL"
        ),
    )
    op.drop_constraint(
        "check_conversations_external_contact_not_blank",
        "conversations",
        type_="check",
    )
    op.drop_column("conversations", "external_contact_id")

    # 3. Drop webhook_events table
    op.drop_index("ix_webhook_events_status", table_name="webhook_events")
    op.drop_index("ix_webhook_events_business_id", table_name="webhook_events")
    op.drop_table("webhook_events")

    # 4. Drop whatsapp_integrations table
    op.drop_index(
        "ix_whatsapp_integrations_phone_number_id",
        table_name="whatsapp_integrations",
    )
    op.drop_table("whatsapp_integrations")
