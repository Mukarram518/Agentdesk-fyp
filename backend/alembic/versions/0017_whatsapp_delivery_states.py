"""Add 'sending' and 'ambiguous' states to messages.delivery_status (Phase 11 Stage 5)

Revision ID: 0017_whatsapp_delivery_states
Revises: 0016_whatsapp_foundation
Create Date: 2026-12-07 15:05:00.000000

"""
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0017_whatsapp_delivery_states"
down_revision: Union[str, None] = "0016_whatsapp_foundation"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_constraint(
        "check_messages_delivery_status",
        "messages",
        type_="check",
    )
    op.create_check_constraint(
        "check_messages_delivery_status",
        "messages",
        sa.text(
            "delivery_status IS NULL OR delivery_status IN "
            "('pending', 'sending', 'sent', 'delivered', 'read', 'failed', 'ambiguous')"
        ),
    )


def downgrade() -> None:
    if not context.is_offline_mode():
        conn = op.get_bind()
        counts_row = conn.execute(
            sa.text(
                """
                SELECT
                    COUNT(*) FILTER (WHERE delivery_status = 'sending') AS sending_count,
                    COUNT(*) FILTER (WHERE delivery_status = 'ambiguous') AS ambiguous_count
                FROM messages
                """
            )
        ).one()
        sending_count = int(counts_row.sending_count or 0)
        ambiguous_count = int(counts_row.ambiguous_count or 0)
        if sending_count > 0 or ambiguous_count > 0:
            raise RuntimeError(
                "Cannot downgrade 0017_whatsapp_delivery_states while messages remain in "
                f"'sending' (count={sending_count}) or 'ambiguous' (count={ambiguous_count}) "
                "delivery_status. Operator reconciliation is required first; never convert "
                "'sending' or 'ambiguous' rows back to 'pending' to avoid duplicate WhatsApp sends."
            )

    op.drop_constraint(
        "check_messages_delivery_status",
        "messages",
        type_="check",
    )
    op.create_check_constraint(
        "check_messages_delivery_status",
        "messages",
        sa.text(
            "delivery_status IS NULL OR delivery_status IN "
            "('pending', 'sent', 'delivered', 'read', 'failed')"
        ),
    )
