"""Add notification_email and verification fields to businesses (Phase 17 Stage 1).

Revision ID: 0019_notification_email
Revises: 0018_analytics_snapshots
Create Date: 2026-12-16 12:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0019_notification_email"
down_revision: Union[str, None] = "0018_analytics_snapshots"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "businesses",
        sa.Column("notification_email", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "businesses",
        sa.Column(
            "notification_email_verified",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.add_column(
        "businesses",
        sa.Column(
            "notification_email_verified_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )
    op.add_column(
        "businesses",
        sa.Column(
            "notification_email_verification_token_hash",
            sa.String(length=64),
            nullable=True,
        ),
    )
    op.add_column(
        "businesses",
        sa.Column(
            "notification_email_verification_expires_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("businesses", "notification_email_verification_expires_at")
    op.drop_column("businesses", "notification_email_verification_token_hash")
    op.drop_column("businesses", "notification_email_verified_at")
    op.drop_column("businesses", "notification_email_verified")
    op.drop_column("businesses", "notification_email")
