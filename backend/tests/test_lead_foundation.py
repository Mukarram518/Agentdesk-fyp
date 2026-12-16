"""Tests for AgentDesk Phase 8.1 — Lead Database Foundation.

Covers:
1. Lead ORM model registration, relationships, constraints, and indexes.
2. Approved LeadScore and LeadStatus enums (lowercase only; no 'closed').
3. Pydantic schema validation (extra='forbid', no client business_id/score).
4. PostgreSQL DB-level constraints on agentdesk_test:
   - Check constraints for score, status, and source_channel.
   - FK ON DELETE CASCADE (business) and ON DELETE SET NULL (conversation_id).
   - Partial unique index uq_leads_business_conversation_not_null.
   - Composite FK fk_leads_conversation_business cross-tenant guard.
5. Tenant-scoped LeadRepository CRUD, filtering, pagination, and isolation.
6. Symmetric Alembic 0012_leads_table migration upgrade/downgrade on agentdesk_test.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import uuid

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest
from pydantic import ValidationError
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError

from app.core.config import get_settings
from app.core.database import (
    async_session_factory,
    enforce_test_database_isolation,
    engine,
)
from app.models import (
    Base,
    Business,
    Conversation,
    Lead,
    LeadScore,
    LeadStatus,
    VALID_LEAD_SCORES,
    VALID_LEAD_STATUSES,
)
from app.models.conversation import ConversationChannel
from app.repositories.conversation_repository import conversation_repository
from app.repositories.lead_repository import (
    CrossTenantConversationError,
    DuplicateLeadError,
    lead_repository,
)
from app.schemas.lead import (
    LeadCreate,
    LeadFilterParams,
    LeadListResponse,
    LeadResponse,
    LeadStatusUpdate,
    LeadUpdate,
)


async def _create_business(db, name: str = "Lead Test Biz") -> Business:
    """Create a disposable business tenant for Phase 8.1 DB tests."""
    biz = Business(
        name=name,
        slug=f"lead-biz-{uuid.uuid4().hex[:10]}",
        is_active=True,
    )
    db.add(biz)
    await db.commit()
    await db.refresh(biz)
    return biz


async def _delete_businesses(db, *business_ids: uuid.UUID) -> None:
    """Clean up disposable test businesses (cascades to conversations and leads)."""
    await db.rollback()
    for bid in business_ids:
        biz = await db.get(Business, bid)
        if biz is not None:
            await db.delete(biz)
    await db.commit()


# ---------------------------------------------------------------------------
# 1. Model, Metadata & Enum Contract Tests
# ---------------------------------------------------------------------------


def test_lead_model_registered_and_exported():
    """Lead ORM model and approved enums are exported and registered in metadata."""
    assert "leads" in Base.metadata.tables
    leads_table = Base.metadata.tables["leads"]

    expected_columns = {
        "id",
        "business_id",
        "conversation_id",
        "name",
        "contact",
        "need",
        "score",
        "status",
        "buying_signals",
        "source_channel",
        "notified_at",
        "created_at",
        "updated_at",
    }
    assert expected_columns.issubset(set(leads_table.columns.keys()))

    assert {s.value for s in LeadScore} == {"hot", "warm", "cold"}
    assert VALID_LEAD_SCORES == frozenset({"hot", "warm", "cold"})
    assert {s.value for s in LeadStatus} == {
        "new",
        "contacted",
        "qualified",
        "converted",
        "lost",
    }
    assert VALID_LEAD_STATUSES == frozenset(
        {
            "new",
            "contacted",
            "qualified",
            "converted",
            "lost",
        }
    )
    assert "closed" not in VALID_LEAD_STATUSES

    assert "leads" in Business.__mapper__.relationships
    assert "leads" in Conversation.__mapper__.relationships
    assert "business" in Lead.__mapper__.relationships
    assert "conversation" in Lead.__mapper__.relationships


# ---------------------------------------------------------------------------
# 2. Pydantic Schema Validation Tests
# ---------------------------------------------------------------------------


def test_lead_create_schema_validation_and_forbidden_fields():
    """LeadCreate accepts valid fields and rejects business_id, score, or invalid values."""
    valid = LeadCreate(
        conversation_id=uuid.uuid4(),
        name="Ayesha Khan",
        contact="+923001234567",
        need="Root canal consultation",
        buying_signals=["asked_pricing", "requested_appointment"],
        source_channel=ConversationChannel.WEB,
    )
    assert valid.name == "Ayesha Khan"
    assert valid.source_channel == ConversationChannel.WEB

    # Client-supplied tenant scope must be forbidden
    with pytest.raises(ValidationError):
        LeadCreate(name="Ali", business_id=uuid.uuid4())

    # Client-supplied authoritative score must be forbidden
    with pytest.raises(ValidationError):
        LeadCreate(name="Ali", score="hot")

    # Unknown extra field must be forbidden
    with pytest.raises(ValidationError):
        LeadCreate(name="Ali", unknown_field="x")


def test_lead_update_and_status_schemas_enforce_approved_enums():
    """LeadUpdate, LeadStatusUpdate, and LeadFilterParams enforce lowercase enums and strict extras."""
    for status in ("new", "contacted", "qualified", "converted", "lost"):
        parsed = LeadStatusUpdate(status=status)
        assert parsed.status.value == status

    # 'closed' and uppercase variants must be rejected
    for invalid_status in ("closed", "NEW", "Contacted", "HOT", "archived"):
        with pytest.raises(ValidationError):
            LeadStatusUpdate(status=invalid_status)
        with pytest.raises(ValidationError):
            LeadUpdate(status=invalid_status)

    # LeadUpdate must reject business_id and score
    with pytest.raises(ValidationError):
        LeadUpdate(business_id=uuid.uuid4())
    with pytest.raises(ValidationError):
        LeadUpdate(score="hot")

    # LeadFilterParams enforces valid date range and approved enums
    now = datetime.now(timezone.utc)
    valid_filter = LeadFilterParams(
        status="qualified",
        score="hot",
        date_from=now - timedelta(days=7),
        date_to=now,
        limit=25,
        offset=0,
    )
    assert valid_filter.status == LeadStatus.QUALIFIED
    assert valid_filter.score == LeadScore.HOT

    with pytest.raises(ValidationError):
        LeadFilterParams(status="closed")
    with pytest.raises(ValidationError):
        LeadFilterParams(score="HOT")
    with pytest.raises(ValidationError):
        LeadFilterParams(date_from=now, date_to=now - timedelta(hours=1))

    # Serialization schema check
    resp = LeadResponse(
        id=uuid.uuid4(),
        business_id=uuid.uuid4(),
        conversation_id=None,
        name="Bilal",
        contact="bilal@example.com",
        need="Website quote",
        score=LeadScore.WARM,
        status=LeadStatus.NEW,
        buying_signals=["asked_pricing"],
        source_channel="web",
        notified_at=None,
        created_at=now,
        updated_at=now,
    )
    list_resp = LeadListResponse(items=[resp], total=1, limit=50, offset=0)
    assert list_resp.total == 1
    assert list_resp.items[0].score == LeadScore.WARM


# ---------------------------------------------------------------------------
# 3. PostgreSQL DB-Level Constraint & Cascade Tests (agentdesk_test)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_db_check_constraints_and_partial_unique_index():
    """Verify PostgreSQL check constraints and partial unique index on agentdesk_test."""
    enforce_test_database_isolation(get_settings().async_database_url)

    async with async_session_factory() as db:
        biz = await _create_business(db, "Constraint Biz")
        biz_id = biz.id
        try:
            conv = await conversation_repository.create_conversation(
                db=db, business_id=biz_id
            )
            conv_id = conv.id
            await db.commit()

            # Invalid score rejected at DB level
            bad_score = Lead(business_id=biz_id, score="urgent", status="new")
            db.add(bad_score)
            with pytest.raises(IntegrityError):
                await db.commit()
            await db.rollback()

            # Invalid status 'closed' and uppercase 'NEW' rejected at DB level
            for bad_status_val in ("closed", "NEW"):
                bad_status = Lead(
                    business_id=biz_id, score="hot", status=bad_status_val
                )
                db.add(bad_status)
                with pytest.raises(IntegrityError):
                    await db.commit()
                await db.rollback()

            # Invalid source_channel rejected at DB level
            bad_channel = Lead(
                business_id=biz_id,
                score="cold",
                status="new",
                source_channel="telegram",
            )
            db.add(bad_channel)
            with pytest.raises(IntegrityError):
                await db.commit()
            await db.rollback()

            # Multiple standalone leads (conversation_id IS NULL) allowed for same business
            s1 = Lead(business_id=biz_id, name="Standalone 1", conversation_id=None)
            s2 = Lead(business_id=biz_id, name="Standalone 2", conversation_id=None)
            db.add_all([s1, s2])
            await db.commit()

            # Duplicate non-null (business_id, conversation_id) rejected by partial unique index
            l1 = Lead(business_id=biz_id, conversation_id=conv_id, name="Conv Lead 1")
            db.add(l1)
            await db.commit()

            l2 = Lead(business_id=biz_id, conversation_id=conv_id, name="Conv Lead 2")
            db.add(l2)
            with pytest.raises(IntegrityError):
                await db.commit()
            await db.rollback()
        finally:
            await _delete_businesses(db, biz_id)


@pytest.mark.asyncio
async def test_db_fk_cascade_set_null_and_cross_tenant_fk():
    """Verify business CASCADE delete, conversation SET NULL (conversation_id), and cross-tenant FK."""
    enforce_test_database_isolation(get_settings().async_database_url)

    async with async_session_factory() as db:
        biz_a = await _create_business(db, "FK Biz A")
        biz_a_id = biz_a.id
        biz_b = await _create_business(db, "FK Biz B")
        biz_b_id = biz_b.id
        try:
            conv_a = await conversation_repository.create_conversation(
                db=db, business_id=biz_a_id
            )
            conv_a_id = conv_a.id
            conv_b = await conversation_repository.create_conversation(
                db=db, business_id=biz_b_id
            )
            conv_b_id = conv_b.id
            await db.commit()

            # Direct DB insert linking Business A lead to Business B conversation must fail composite FK
            cross_lead = Lead(
                business_id=biz_a_id,
                conversation_id=conv_b_id,
                name="Cross Tenant Attempt",
            )
            db.add(cross_lead)
            with pytest.raises(IntegrityError):
                await db.commit()
            await db.rollback()

            # Valid lead linked to conv_a
            lead_a = await lead_repository.create_lead(
                db=db,
                business_id=biz_a_id,
                conversation_id=conv_a_id,
                name="Zainab",
                contact="+923219876543",
                score="hot",
            )
            lead_a_id = lead_a.id

            # Deleting conv_a must null ONLY conversation_id, preserving lead_a & business_id
            conv_a_obj = await db.get(Conversation, conv_a_id)
            assert conv_a_obj is not None
            await db.delete(conv_a_obj)
            await db.commit()
            db.expire_all()

            survived = await db.get(Lead, lead_a_id)
            assert survived is not None
            assert survived.business_id == biz_a_id
            assert survived.conversation_id is None
            assert survived.name == "Zainab"

            # Deleting biz_a must CASCADE delete lead_a
            biz_a_obj = await db.get(Business, biz_a_id)
            assert biz_a_obj is not None
            await db.delete(biz_a_obj)
            await db.commit()
            db.expire_all()

            gone = await db.get(Lead, lead_a_id)
            assert gone is None
        finally:
            await _delete_businesses(db, biz_a_id, biz_b_id)


# ---------------------------------------------------------------------------
# 4. Repository CRUD, Filtering, and Tenant Isolation Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_repository_create_get_duplicate_and_cross_tenant_rejection():
    """Verify LeadRepository create, lookup, duplicate rejection, and tenant isolation."""
    enforce_test_database_isolation(get_settings().async_database_url)

    async with async_session_factory() as db:
        biz_a = await _create_business(db, "Repo Biz A")
        biz_b = await _create_business(db, "Repo Biz B")
        try:
            conv_a = await conversation_repository.create_conversation(
                db=db, business_id=biz_a.id, channel="whatsapp"
            )
            conv_b = await conversation_repository.create_conversation(
                db=db, business_id=biz_b.id
            )

            # Create lead in Business A
            lead = await lead_repository.create_lead(
                db=db,
                business_id=biz_a.id,
                conversation_id=conv_a.id,
                name="Hamza",
                contact="hamza@example.com",
                need="Book AC servicing tomorrow",
                score="hot",
                buying_signals=["urgency", "appointment_request"],
                source_channel="whatsapp",
            )
            assert lead.business_id == biz_a.id
            assert lead.conversation_id == conv_a.id
            assert lead.score == "hot"
            assert lead.status == "new"
            assert lead.buying_signals == ["urgency", "appointment_request"]
            assert lead.source_channel == "whatsapp"

            # Duplicate lead for same conversation raises DuplicateLeadError cleanly
            with pytest.raises(DuplicateLeadError):
                await lead_repository.create_lead(
                    db=db,
                    business_id=biz_a.id,
                    conversation_id=conv_a.id,
                    name="Duplicate",
                )

            # Cross-business conversation association raises CrossTenantConversationError
            with pytest.raises(CrossTenantConversationError):
                await lead_repository.create_lead(
                    db=db,
                    business_id=biz_a.id,
                    conversation_id=conv_b.id,
                    name="Cross Tenant",
                )

            # Tenant-scoped retrieval succeeds for owning business and returns None for other tenant
            assert (
                await lead_repository.get_by_id(
                    db=db, business_id=biz_a.id, lead_id=lead.id
                )
                is not None
            )
            assert (
                await lead_repository.get_by_id(
                    db=db, business_id=biz_b.id, lead_id=lead.id
                )
                is None
            )
            assert (
                await lead_repository.get_by_conversation_id(
                    db=db, business_id=biz_a.id, conversation_id=conv_a.id
                )
                is not None
            )
            assert (
                await lead_repository.get_by_conversation_id(
                    db=db, business_id=biz_b.id, conversation_id=conv_a.id
                )
                is None
            )
        finally:
            await _delete_businesses(db, biz_a.id, biz_b.id)


@pytest.mark.asyncio
async def test_repository_list_filters_pagination_and_updates():
    """Verify LeadRepository list_by_business filters/pagination and tenant-scoped updates."""
    enforce_test_database_isolation(get_settings().async_database_url)

    async with async_session_factory() as db:
        biz_a = await _create_business(db, "Filter Biz A")
        biz_b = await _create_business(db, "Filter Biz B")
        try:
            l1 = await lead_repository.create_lead(
                db=db,
                business_id=biz_a.id,
                name="Lead 1",
                score="hot",
                status="new",
            )
            l2 = await lead_repository.create_lead(
                db=db,
                business_id=biz_a.id,
                name="Lead 2",
                score="hot",
                status="qualified",
            )
            l3 = await lead_repository.create_lead(
                db=db,
                business_id=biz_a.id,
                name="Lead 3",
                score="cold",
                status="lost",
            )
            # Business B lead should never leak into Business A lists
            _b1 = await lead_repository.create_lead(
                db=db,
                business_id=biz_b.id,
                name="Other Biz Lead",
                score="hot",
                status="new",
            )

            all_a, total_a = await lead_repository.list_by_business(
                db=db, business_id=biz_a.id
            )
            assert total_a == 3
            assert {item.id for item in all_a} == {l1.id, l2.id, l3.id}

            hot_a, hot_total = await lead_repository.list_by_business(
                db=db, business_id=biz_a.id, score="hot"
            )
            assert hot_total == 2
            assert {item.id for item in hot_a} == {l1.id, l2.id}

            qual_hot, qual_total = await lead_repository.list_by_business(
                db=db, business_id=biz_a.id, score="hot", status="qualified"
            )
            assert qual_total == 1
            assert qual_hot[0].id == l2.id

            # Pagination preserves accurate total count
            page_items, page_total = await lead_repository.list_by_business(
                db=db, business_id=biz_a.id, limit=2, offset=1
            )
            assert page_total == 3
            assert len(page_items) == 2

            # Invalid filter values raise ValueError
            with pytest.raises(ValueError):
                await lead_repository.list_by_business(
                    db=db, business_id=biz_a.id, status="closed"
                )
            with pytest.raises(ValueError):
                await lead_repository.list_by_business(
                    db=db, business_id=biz_a.id, score="HOT"
                )

            now = datetime.now(timezone.utc)
            with pytest.raises(ValueError):
                await lead_repository.list_by_business(
                    db=db,
                    business_id=biz_a.id,
                    date_from=now,
                    date_to=now - timedelta(days=1),
                )

            # Cross-tenant update attempts return None and leave target untouched
            assert (
                await lead_repository.update_status(
                    db=db, business_id=biz_b.id, lead_id=l1.id, status="converted"
                )
                is None
            )
            assert (
                await lead_repository.update_lead(
                    db=db, business_id=biz_b.id, lead_id=l1.id, name="Hijacked"
                )
                is None
            )

            # Same-tenant update_status transitions through approved statuses
            updated_status = await lead_repository.update_status(
                db=db, business_id=biz_a.id, lead_id=l1.id, status="converted"
            )
            assert updated_status is not None
            assert updated_status.status == "converted"

            with pytest.raises(ValueError):
                await lead_repository.update_status(
                    db=db, business_id=biz_a.id, lead_id=l1.id, status="closed"
                )

            # Same-tenant update_lead allows selective updates and explicit clearing
            notified_ts = datetime.now(timezone.utc)
            updated_lead = await lead_repository.update_lead(
                db=db,
                business_id=biz_a.id,
                lead_id=l1.id,
                name="Lead 1 Updated",
                contact=None,
                notified_at=notified_ts,
            )
            assert updated_lead is not None
            assert updated_lead.name == "Lead 1 Updated"
            assert updated_lead.contact is None
            assert updated_lead.notified_at == notified_ts
        finally:
            await _delete_businesses(db, biz_a.id, biz_b.id)


# ---------------------------------------------------------------------------
# 5. Alembic Migration 0012 Consistency & Downgrade/Upgrade Test
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_alembic_0012_leads_migration_upgrade_and_downgrade_on_test_db():
    """Verify migration 0012_leads_table cleanly downgrades to 0011 and upgrades back to head."""
    enforce_test_database_isolation(get_settings().async_database_url)

    backend_dir = Path(__file__).resolve().parents[1]
    alembic_cfg = Config(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))

    script = ScriptDirectory.from_config(alembic_cfg)
    assert script.get_current_head() in (
        "0012_leads_table",
        "0013_lead_notification_outbox",
        "0014_appointments_table",
        "0015_google_calendar_fields",
        "0016_whatsapp_foundation",
        "0017_whatsapp_delivery_states",
        "0018_analytics_snapshots",
        "0019_notification_email",
        "0020_notifications_system",
        "0021_auth_verify_and_reset",
    )
    rev = script.get_revision("0012_leads_table")
    assert rev is not None
    assert rev.down_revision == "0011_public_widget_identity"

    def _inspect_schema(sync_conn):
        inspector = inspect(sync_conn)
        tables = set(inspector.get_table_names())
        indexes = (
            {idx["name"] for idx in inspector.get_indexes("leads")}
            if "leads" in tables
            else set()
        )
        return tables, indexes

    # Dispose async engine connections before running synchronous Alembic downgrade/upgrade
    await engine.dispose()

    try:
        await asyncio.to_thread(
            command.downgrade, alembic_cfg, "0011_public_widget_identity"
        )

        async with engine.connect() as conn:
            tables_after_down, _ = await conn.run_sync(_inspect_schema)
            rev_row = await conn.execute(
                text("SELECT version_num FROM alembic_version LIMIT 1")
            )
            assert rev_row.scalar_one() == "0011_public_widget_identity"
        assert "leads" not in tables_after_down
    finally:
        # Always leave agentdesk_test upgraded to head
        await asyncio.to_thread(command.upgrade, alembic_cfg, "head")
        await engine.dispose()

    async with engine.connect() as conn:
        tables_after_up, indexes_after_up = await conn.run_sync(_inspect_schema)
        rev_row = await conn.execute(
            text("SELECT version_num FROM alembic_version LIMIT 1")
        )
        assert rev_row.scalar_one() == script.get_current_head()

    assert "leads" in tables_after_up
    expected_indexes = {
        "ix_leads_business_id",
        "ix_leads_conversation_id",
        "ix_leads_business_created",
        "ix_leads_business_status",
        "ix_leads_business_score",
        "uq_leads_business_conversation_not_null",
    }
    assert expected_indexes.issubset(indexes_after_up)
