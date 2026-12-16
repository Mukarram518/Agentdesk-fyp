"""Create notifications and notification_delivery_outbox tables plus business notification preferences (Phase 17 Stage 2).

Revision ID: 0020_notifications_system
Revises: 0019_notification_email
Create Date: 2026-12-16 14:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "0020_notifications_system"
down_revision: Union[str, None] = "0019_notification_email"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "businesses",
        sa.Column(
            "notification_in_app_enabled",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
    )
    op.add_column(
        "businesses",
        sa.Column(
            "notification_email_enabled",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
    )
    op.add_column(
        "businesses",
        sa.Column(
            "notification_sms_enabled",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.add_column(
        "businesses",
        sa.Column("notification_sms_phone", sa.String(length=20), nullable=True),
    )
    op.add_column(
        "businesses",
        sa.Column(
            "notification_event_preferences",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text(
                "jsonb_build_object('hot_lead', true, 'booking_created', true, "
                "'booking_cancelled', true, 'booking_rescheduled', true, "
                "'integration_disconnected', true, 'knowledge_file_failed', true)"
            ),
            nullable=False,
        ),
    )

    op.create_table(
        "notifications",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("business_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column(
            "severity",
            sa.String(length=16),
            server_default=sa.text("'info'"),
            nullable=False,
        ),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("message", sa.String(length=600), nullable=False),
        sa.Column("link_url", sa.String(length=255), nullable=True),
        sa.Column("resource_type", sa.String(length=64), nullable=True),
        sa.Column("resource_id", sa.String(length=128), nullable=True),
        sa.Column("idempotency_key", sa.String(length=160), nullable=False),
        sa.Column(
            "is_read",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_notifications")),
        sa.ForeignKeyConstraint(
            ["business_id"],
            ["businesses.id"],
            name="fk_notifications_business_id_businesses",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "business_id",
            "idempotency_key",
            name="uq_notifications_business_idempotency",
        ),
        sa.CheckConstraint(
            "event_type IN ('hot_lead', 'booking_created', 'booking_cancelled', "
            "'booking_rescheduled', 'integration_disconnected', 'knowledge_file_failed')",
            name="check_notifications_valid_event_type",
        ),
        sa.CheckConstraint(
            "severity IN ('info', 'success', 'warning', 'error')",
            name="check_notifications_valid_severity",
        ),
    )
    op.create_index(
        "ix_notifications_business_id",
        "notifications",
        ["business_id"],
        unique=False,
    )
    op.create_index(
        "ix_notifications_business_created",
        "notifications",
        ["business_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_notifications_business_unread",
        "notifications",
        ["business_id", "is_read", "created_at"],
        unique=False,
    )

    op.create_table(
        "notification_delivery_outbox",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("business_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("notification_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("channel", sa.String(length=16), nullable=False),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("message", sa.String(length=600), nullable=False),
        sa.Column("link_url", sa.String(length=255), nullable=True),
        sa.Column("resource_type", sa.String(length=64), nullable=True),
        sa.Column("resource_id", sa.String(length=128), nullable=True),
        sa.Column("idempotency_key", sa.String(length=160), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default=sa.text("'pending'"),
            nullable=False,
        ),
        sa.Column(
            "attempts",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=240), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_notification_delivery_outbox")),
        sa.ForeignKeyConstraint(
            ["business_id"],
            ["businesses.id"],
            name="fk_notif_delivery_outbox_business_id_businesses",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["notification_id"],
            ["notifications.id"],
            name="fk_notif_delivery_outbox_notification_id_notifications",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint(
            "business_id",
            "channel",
            "idempotency_key",
            name="uq_notif_delivery_business_channel_idem",
        ),
        sa.CheckConstraint(
            "event_type IN ('hot_lead', 'booking_created', 'booking_cancelled', "
            "'booking_rescheduled', 'integration_disconnected', 'knowledge_file_failed')",
            name="check_notif_delivery_valid_event_type",
        ),
        sa.CheckConstraint(
            "channel IN ('email', 'sms')",
            name="check_notif_delivery_valid_channel",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'completed', 'permanently_failed')",
            name="check_notif_delivery_valid_status",
        ),
        sa.CheckConstraint(
            "attempts >= 0",
            name="check_notif_delivery_non_negative_attempts",
        ),
    )
    op.create_index(
        "ix_notif_delivery_outbox_business_id",
        "notification_delivery_outbox",
        ["business_id"],
        unique=False,
    )
    op.create_index(
        "ix_notif_delivery_outbox_status_next_attempt",
        "notification_delivery_outbox",
        ["status", "next_attempt_at"],
        unique=False,
    )
    op.create_index(
        "ix_notif_delivery_outbox_status_locked_at",
        "notification_delivery_outbox",
        ["status", "locked_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_notif_delivery_outbox_status_locked_at",
        table_name="notification_delivery_outbox",
    )
    op.drop_index(
        "ix_notif_delivery_outbox_status_next_attempt",
        table_name="notification_delivery_outbox",
    )
    op.drop_index(
        "ix_notif_delivery_outbox_business_id",
        table_name="notification_delivery_outbox",
    )
    op.drop_table("notification_delivery_outbox")

    op.drop_index("ix_notifications_business_unread", table_name="notifications")
    op.drop_index("ix_notifications_business_created", table_name="notifications")
    op.drop_index("ix_notifications_business_id", table_name="notifications")
    op.drop_table("notifications")

    op.drop_column("businesses", "notification_event_preferences")
    op.drop_column("businesses", "notification_sms_phone")
    op.drop_column("businesses", "notification_sms_enabled")
    op.drop_column("businesses", "notification_email_enabled")
    op.drop_column("businesses", "notification_in_app_enabled")
