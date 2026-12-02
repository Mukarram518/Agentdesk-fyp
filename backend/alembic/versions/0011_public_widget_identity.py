"""public widget identity and token version on businesses

Revision ID: 0011_public_widget_identity
Revises: 0010_agent_config_schema
Create Date: 2026-12-01 13:45:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "0011_public_widget_identity"
down_revision: Union[str, None] = "0010_agent_config_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Add public_widget_id as nullable initially for safe backfill of existing rows
    op.add_column(
        "businesses",
        sa.Column(
            "public_widget_id",
            postgresql.UUID(as_uuid=True),
            nullable=True,
        ),
    )

    # 2. Backfill existing businesses with unique server-generated UUIDs
    op.execute(
        sa.text(
            """
            UPDATE businesses
            SET public_widget_id = gen_random_uuid()
            WHERE public_widget_id IS NULL
            """
        )
    )

    # 3. Enforce NOT NULL and server default for new rows
    op.alter_column(
        "businesses",
        "public_widget_id",
        existing_type=postgresql.UUID(as_uuid=True),
        nullable=False,
        server_default=sa.text("gen_random_uuid()"),
    )

    # 4. Enforce database-level uniqueness via unique index
    op.create_index(
        op.f("ix_businesses_public_widget_id"),
        "businesses",
        ["public_widget_id"],
        unique=True,
    )

    # 5. Add widget_token_version with default 1 and positive integer check constraint
    op.add_column(
        "businesses",
        sa.Column(
            "widget_token_version",
            sa.Integer(),
            server_default=sa.text("1"),
            nullable=False,
        ),
    )
    op.create_check_constraint(
        "check_businesses_widget_token_version_positive",
        "businesses",
        sa.text("widget_token_version >= 1"),
    )


def downgrade() -> None:
    op.drop_constraint(
        "check_businesses_widget_token_version_positive",
        "businesses",
        type_="check",
    )
    op.drop_column("businesses", "widget_token_version")
    op.drop_index(op.f("ix_businesses_public_widget_id"), table_name="businesses")
    op.drop_column("businesses", "public_widget_id")
