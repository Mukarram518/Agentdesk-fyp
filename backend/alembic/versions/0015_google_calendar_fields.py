"""add nullable Google Calendar integration columns to businesses (Phase 10 Step 2)

Revision ID: 0015_google_calendar_fields
Revises: 0014_appointments_table
Create Date: 2026-12-05 19:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0015_google_calendar_fields"
down_revision: Union[str, None] = "0014_appointments_table"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "businesses",
        sa.Column("google_calendar_id", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "businesses",
        sa.Column("google_calendar_account_email", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "businesses",
        sa.Column("google_refresh_token", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("businesses", "google_refresh_token")
    op.drop_column("businesses", "google_calendar_account_email")
    op.drop_column("businesses", "google_calendar_id")
