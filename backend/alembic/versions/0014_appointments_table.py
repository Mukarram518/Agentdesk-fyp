"""appointments table and business booking configuration for Phase 9

Revision ID: 0014_appointments_table
Revises: 0013_lead_notification_outbox
Create Date: 2026-12-04 19:56:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "0014_appointments_table"
down_revision: Union[str, None] = "0013_lead_notification_outbox"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

DEFAULT_OPERATING_HOURS_SERVER_DEFAULT_SQL = (
    "jsonb_build_object("
    + ", ".join(
        f"'{day}', jsonb_build_object('is_open', false, 'intervals', '[]'::jsonb)"
        for day in (
            "monday",
            "tuesday",
            "wednesday",
            "thursday",
            "friday",
            "saturday",
            "sunday",
        )
    )
    + ")"
)


def upgrade() -> None:
    # 1. Enable btree_gist for business_id equality + tsrange overlap GiST exclusion
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist;")

    # 2. Add booking configuration fields to businesses with safe backfill
    op.add_column(
        "businesses",
        sa.Column("timezone", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "businesses",
        sa.Column(
            "operating_hours",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )
    op.add_column(
        "businesses",
        sa.Column("default_appointment_duration_minutes", sa.Integer(), nullable=True),
    )

    op.execute(
        sa.text(
            f"""
            UPDATE businesses
            SET
                timezone = COALESCE(timezone, 'Asia/Karachi'),
                operating_hours = COALESCE(operating_hours, {DEFAULT_OPERATING_HOURS_SERVER_DEFAULT_SQL}),
                default_appointment_duration_minutes = COALESCE(default_appointment_duration_minutes, 30)
            WHERE timezone IS NULL
               OR operating_hours IS NULL
               OR default_appointment_duration_minutes IS NULL
            """
        )
    )

    op.alter_column(
        "businesses",
        "timezone",
        existing_type=sa.String(length=64),
        nullable=False,
        server_default=sa.text("'Asia/Karachi'"),
    )
    op.alter_column(
        "businesses",
        "operating_hours",
        existing_type=postgresql.JSONB(astext_type=sa.Text()),
        nullable=False,
        server_default=sa.text(DEFAULT_OPERATING_HOURS_SERVER_DEFAULT_SQL),
    )
    op.alter_column(
        "businesses",
        "default_appointment_duration_minutes",
        existing_type=sa.Integer(),
        nullable=False,
        server_default=sa.text("30"),
    )

    op.create_check_constraint(
        "check_businesses_timezone_not_blank",
        "businesses",
        sa.text("char_length(btrim(timezone)) > 0"),
    )
    op.create_check_constraint(
        "check_businesses_default_duration_positive",
        "businesses",
        sa.text("default_appointment_duration_minutes > 0"),
    )

    # 3. Create appointments table
    op.create_table(
        "appointments",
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
        sa.Column("customer_name", sa.String(length=255), nullable=False),
        sa.Column("customer_phone", sa.String(length=64), nullable=True),
        sa.Column("customer_email", sa.String(length=255), nullable=True),
        sa.Column(
            "scheduled_at",
            sa.DateTime(timezone=True),
            nullable=False,
        ),
        sa.Column(
            "duration_minutes",
            sa.Integer(),
            server_default=sa.text("30"),
            nullable=False,
        ),
        sa.Column("service", sa.String(length=255), nullable=True),
        sa.Column("google_event_id", sa.String(length=255), nullable=True),
        sa.Column(
            "status",
            sa.String(length=30),
            server_default=sa.text("'confirmed'"),
            nullable=False,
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_appointments")),
        sa.UniqueConstraint("id", "business_id", name="uq_appointments_id_business_id"),
        sa.ForeignKeyConstraint(
            ["business_id"],
            ["businesses.id"],
            name="fk_appointments_business_id_businesses",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["conversation_id", "business_id"],
            ["conversations.id", "conversations.business_id"],
            name="fk_appointments_conversation_business",
            ondelete="SET NULL (conversation_id)",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'confirmed', 'rescheduled', 'cancelled', 'completed')",
            name="check_appointments_status",
        ),
        sa.CheckConstraint(
            "duration_minutes > 0",
            name="check_appointments_duration_positive",
        ),
        sa.CheckConstraint(
            "char_length(btrim(customer_name)) > 0",
            name="check_appointments_customer_name_not_blank",
        ),
        sa.CheckConstraint(
            "(customer_phone IS NOT NULL AND char_length(btrim(customer_phone)) > 0) "
            "OR (customer_email IS NOT NULL AND char_length(btrim(customer_email)) > 0)",
            name="check_appointments_customer_contact_present",
        ),
    )

    op.create_index(
        op.f("ix_appointments_business_id"),
        "appointments",
        ["business_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_appointments_conversation_id"),
        "appointments",
        ["conversation_id"],
        unique=False,
    )
    op.create_index(
        "ix_appointments_business_scheduled",
        "appointments",
        ["business_id", "scheduled_at"],
        unique=False,
    )
    op.create_index(
        "ix_appointments_business_status",
        "appointments",
        ["business_id", "status"],
        unique=False,
    )

    # 4. Enforce single active appointment per business via immutable UTC tsrange GiST exclusion
    op.execute(
        """
        ALTER TABLE appointments
        ADD CONSTRAINT uq_appointments_no_active_overlap
        EXCLUDE USING gist (
            business_id WITH =,
            tsrange(
                (scheduled_at AT TIME ZONE 'UTC'),
                (scheduled_at AT TIME ZONE 'UTC') + make_interval(mins => duration_minutes),
                '[)'
            ) WITH &&
        )
        WHERE (status IN ('pending', 'confirmed', 'rescheduled'));
        """
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE appointments DROP CONSTRAINT IF EXISTS uq_appointments_no_active_overlap;"
    )
    op.drop_index("ix_appointments_business_status", table_name="appointments")
    op.drop_index("ix_appointments_business_scheduled", table_name="appointments")
    op.drop_index(op.f("ix_appointments_conversation_id"), table_name="appointments")
    op.drop_index(op.f("ix_appointments_business_id"), table_name="appointments")
    op.drop_table("appointments")

    op.drop_constraint(
        "check_businesses_default_duration_positive",
        "businesses",
        type_="check",
    )
    op.drop_constraint(
        "check_businesses_timezone_not_blank",
        "businesses",
        type_="check",
    )
    op.drop_column("businesses", "default_appointment_duration_minutes")
    op.drop_column("businesses", "operating_hours")
    op.drop_column("businesses", "timezone")
