"""leads table for Phase 8 Lead Agent capture and qualification

Revision ID: 0012_leads_table
Revises: 0011_public_widget_identity
Create Date: 2026-12-03 13:20:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "0012_leads_table"
down_revision: Union[str, None] = "0011_public_widget_identity"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "leads",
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
        sa.Column(
            "conversation_id",
            postgresql.UUID(as_uuid=True),
            nullable=True,
        ),
        sa.Column("name", sa.String(length=255), nullable=True),
        sa.Column("contact", sa.String(length=255), nullable=True),
        sa.Column("need", sa.Text(), nullable=True),
        sa.Column(
            "score",
            sa.String(length=20),
            server_default=sa.text("'warm'"),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(length=30),
            server_default=sa.text("'new'"),
            nullable=False,
        ),
        sa.Column(
            "buying_signals",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "source_channel",
            sa.String(length=50),
            server_default=sa.text("'web'"),
            nullable=False,
        ),
        sa.Column(
            "notified_at",
            sa.DateTime(timezone=True),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_leads")),
        sa.ForeignKeyConstraint(
            ["business_id"],
            ["businesses.id"],
            name="fk_leads_business_id_businesses",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["conversation_id", "business_id"],
            ["conversations.id", "conversations.business_id"],
            name="fk_leads_conversation_business",
            ondelete="SET NULL (conversation_id)",
        ),
        sa.CheckConstraint(
            "score IN ('hot', 'warm', 'cold')",
            name="check_leads_score",
        ),
        sa.CheckConstraint(
            "status IN ('new', 'contacted', 'qualified', 'converted', 'lost')",
            name="check_leads_status",
        ),
        sa.CheckConstraint(
            "source_channel IN ('web', 'whatsapp', 'voice')",
            name="check_leads_source_channel",
        ),
    )

    op.create_index(op.f("ix_leads_business_id"), "leads", ["business_id"], unique=False)
    op.create_index(op.f("ix_leads_conversation_id"), "leads", ["conversation_id"], unique=False)
    op.create_index("ix_leads_business_created", "leads", ["business_id", "created_at"], unique=False)
    op.create_index("ix_leads_business_status", "leads", ["business_id", "status"], unique=False)
    op.create_index("ix_leads_business_score", "leads", ["business_id", "score"], unique=False)
    op.create_index(
        "uq_leads_business_conversation_not_null",
        "leads",
        ["business_id", "conversation_id"],
        unique=True,
        postgresql_where=sa.text("conversation_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_leads_business_conversation_not_null",
        table_name="leads",
        postgresql_where=sa.text("conversation_id IS NOT NULL"),
    )
    op.drop_index("ix_leads_business_score", table_name="leads")
    op.drop_index("ix_leads_business_status", table_name="leads")
    op.drop_index("ix_leads_business_created", table_name="leads")
    op.drop_index(op.f("ix_leads_conversation_id"), table_name="leads")
    op.drop_index(op.f("ix_leads_business_id"), table_name="leads")
    op.drop_table("leads")
