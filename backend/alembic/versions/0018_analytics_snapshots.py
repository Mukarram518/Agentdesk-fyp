"""Create analytics_snapshots table for Phase 15 daily analytics snapshots.

Revision ID: 0018_analytics_snapshots
Revises: 0017_whatsapp_delivery_states
Create Date: 2026-12-14 18:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "0018_analytics_snapshots"
down_revision: Union[str, None] = "0017_whatsapp_delivery_states"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "analytics_snapshots",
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
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column(
            "calls",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "chats",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "leads",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "bookings",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "top_intents",
            postgresql.JSONB(astext_type=sa.Text()),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_analytics_snapshots")),
        sa.ForeignKeyConstraint(
            ["business_id"],
            ["businesses.id"],
            name="fk_analytics_snapshots_business_id_businesses",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "business_id",
            "date",
            name="uq_analytics_snapshots_business_date",
        ),
        sa.CheckConstraint(
            "calls >= 0 AND chats >= 0 AND leads >= 0 AND bookings >= 0",
            name="check_analytics_snapshots_non_negative",
        ),
    )
    op.create_index(
        "ix_analytics_snapshots_business_date",
        "analytics_snapshots",
        ["business_id", "date"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_analytics_snapshots_business_date",
        table_name="analytics_snapshots",
    )
    op.drop_table("analytics_snapshots")
