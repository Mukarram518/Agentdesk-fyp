"""lead_notification_outbox table for reliable owner email alerts (Phase 8.4 Hardening)

Revision ID: 0013_lead_notification_outbox
Revises: 0012_leads_table
Create Date: 2026-12-03 14:46:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "0013_lead_notification_outbox"
down_revision: Union[str, None] = "0012_leads_table"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_leads_id_business_id",
        "leads",
        ["id", "business_id"],
    )

    op.create_table(
        "lead_notification_outbox",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column(
            "lead_id",
            postgresql.UUID(as_uuid=True),
            nullable=False,
        ),
        sa.Column(
            "business_id",
            postgresql.UUID(as_uuid=True),
            nullable=False,
        ),
        sa.Column(
            "event_type",
            sa.String(length=64),
            server_default=sa.text("'lead_created'"),
            nullable=False,
        ),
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
        sa.Column(
            "locked_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column(
            "processed_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column(
            "last_error",
            sa.Text(),
            nullable=True,
        ),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lead_notification_outbox")),
        sa.ForeignKeyConstraint(
            ["business_id"],
            ["businesses.id"],
            name="fk_outbox_business_id_businesses",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["lead_id", "business_id"],
            ["leads.id", "leads.business_id"],
            name="fk_outbox_lead_business",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "lead_id",
            "event_type",
            name="uq_outbox_lead_event_type",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'completed', 'permanently_failed')",
            name="check_outbox_status",
        ),
        sa.CheckConstraint(
            "event_type IN ('lead_created')",
            name="check_outbox_event_type",
        ),
        sa.CheckConstraint(
            "attempts >= 0",
            name="check_outbox_attempts_non_negative",
        ),
    )

    op.create_index(
        "ix_lead_notification_outbox_lead_id",
        "lead_notification_outbox",
        ["lead_id"],
        unique=False,
    )
    op.create_index(
        "ix_lead_notification_outbox_business_id",
        "lead_notification_outbox",
        ["business_id"],
        unique=False,
    )
    op.create_index(
        "ix_outbox_status_next_attempt",
        "lead_notification_outbox",
        ["status", "next_attempt_at"],
        unique=False,
    )
    op.create_index(
        "ix_outbox_status_locked_at",
        "lead_notification_outbox",
        ["status", "locked_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_outbox_status_locked_at", table_name="lead_notification_outbox")
    op.drop_index("ix_outbox_status_next_attempt", table_name="lead_notification_outbox")
    op.drop_index("ix_lead_notification_outbox_business_id", table_name="lead_notification_outbox")
    op.drop_index("ix_lead_notification_outbox_lead_id", table_name="lead_notification_outbox")
    op.drop_table("lead_notification_outbox")
    op.drop_constraint("uq_leads_id_business_id", "leads", type_="unique")
