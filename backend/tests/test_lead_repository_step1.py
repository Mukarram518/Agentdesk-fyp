"""Tests for AgentDesk Phase 8.5, Step 1 — Lead Repository & Schema Extensions.

Covers:
1. LeadFilterParams allowlisted sort ('created_at', 'updated_at', 'score', 'status')
   and order ('asc', 'desc') validation, defaulting to created_at DESC.
2. Rejection of invalid sort/order/filter/pagination/extra inputs in schemas and repository.
3. Deterministic PostgreSQL sorting across all 4 allowlisted columns (asc & desc) + id tie-breaker.
4. Tenant-scoped filtering (status, score, date_from, date_to, combined) and pagination totals.
5. Strict multi-tenant isolation across list_by_business, iter_for_export, and list_for_export.
6. Export query behavior: independent of dashboard limit=50/offset, batched streaming, max_rows bound.
7. Backward compatibility with existing LeadRepository CRUD methods.
"""

from datetime import datetime, timedelta, timezone
from typing import List, Tuple
import uuid

import pytest
from pydantic import ValidationError
from sqlalchemy import update

from app.core.config import get_settings
from app.core.database import async_session_factory, enforce_test_database_isolation
from app.models import Business, Lead, LeadScore, LeadStatus
from app.repositories.lead_repository import lead_repository
from app.schemas.lead import (
    LeadCreate,
    LeadFilterParams,
    LeadSortField,
    LeadUpdate,
    SortOrder,
    VALID_LEAD_SORT_FIELDS,
    VALID_SORT_ORDERS,
)


async def _create_business(db, name: str = "Step1 Lead Biz") -> Business:
    """Create a disposable business tenant in agentdesk_test."""
    biz = Business(
        name=name,
        slug=f"step1-lead-biz-{uuid.uuid4().hex[:10]}",
        is_active=True,
    )
    db.add(biz)
    await db.commit()
    await db.refresh(biz)
    return biz


async def _delete_businesses(db, *business_ids: uuid.UUID) -> None:
    """Clean up disposable test businesses (cascades to leads)."""
    await db.rollback()
    for bid in business_ids:
        biz = await db.get(Business, bid)
        if biz is not None:
            await db.delete(biz)
    await db.commit()


async def _create_lead_with_timestamps(
    db,
    *,
    business_id: uuid.UUID,
    name: str,
    contact: str,
    score: str,
    status: str,
    created_at: datetime,
    updated_at: datetime,
    need: str = "pricing inquiry",
    source_channel: str = "web",
) -> Lead:
    """Create a lead via LeadRepository and set deterministic timestamps for sort/filter tests."""
    lead = await lead_repository.create_lead(
        db,
        business_id=business_id,
        name=name,
        contact=contact,
        need=need,
        score=score,
        status=status,
        source_channel=source_channel,
    )
    await db.execute(
        update(Lead)
        .where(Lead.id == lead.id)
        .values(created_at=created_at, updated_at=updated_at)
    )
    await db.commit()
    await db.refresh(lead)
    return lead


# ---------------------------------------------------------------------------
# 1. Schema Validation Tests (LeadFilterParams)
# ---------------------------------------------------------------------------


def test_lead_filter_params_defaults_and_valid_sort_order():
    """LeadFilterParams defaults to created_at DESC and accepts all allowlisted sort/order values."""
    default_params = LeadFilterParams()
    assert default_params.sort == LeadSortField.CREATED_AT
    assert default_params.order == SortOrder.DESC
    assert default_params.limit == 50
    assert default_params.offset == 0

    assert VALID_LEAD_SORT_FIELDS == frozenset({"created_at", "updated_at", "score", "status"})
    assert VALID_SORT_ORDERS == frozenset({"asc", "desc"})

    for sort_val in ("created_at", "updated_at", "score", "status"):
        for order_val in ("asc", "desc"):
            parsed = LeadFilterParams(sort=sort_val, order=order_val)
            assert parsed.sort.value == sort_val
            assert parsed.order.value == order_val

    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    t1 = datetime(2026, 1, 10, tzinfo=timezone.utc)
    combined = LeadFilterParams(
        status="qualified",
        score="hot",
        date_from=t0,
        date_to=t1,
        sort="score",
        order="asc",
        limit=25,
        offset=50,
    )
    assert combined.status == LeadStatus.QUALIFIED
    assert combined.score == LeadScore.HOT
    assert combined.sort == LeadSortField.SCORE
    assert combined.order == SortOrder.ASC
    assert combined.limit == 25
    assert combined.offset == 50


def test_lead_filter_params_rejects_invalid_sort_order_and_extra_fields():
    """LeadFilterParams strictly rejects unsupported sort/order, invalid enums, bad dates, and extra fields."""
    invalid_sorts = [
        "name",
        "contact",
        "business_id",
        "CREATED_AT",
        "created_at DESC",
        "created_at; DROP TABLE leads;--",
        "",
        None,
        123,
    ]
    for bad_sort in invalid_sorts:
        with pytest.raises(ValidationError):
            LeadFilterParams(sort=bad_sort)

    invalid_orders = ["up", "down", "ASC", "DESC", "descending", "", None, 1]
    for bad_order in invalid_orders:
        with pytest.raises(ValidationError):
            LeadFilterParams(order=bad_order)

    with pytest.raises(ValidationError):
        LeadFilterParams(status="closed")

    with pytest.raises(ValidationError):
        LeadFilterParams(score="vip")

    with pytest.raises(ValidationError):
        LeadFilterParams(
            date_from=datetime(2026, 2, 10, tzinfo=timezone.utc),
            date_to=datetime(2026, 2, 1, tzinfo=timezone.utc),
        )

    with pytest.raises(ValidationError):
        LeadFilterParams(business_id=str(uuid.uuid4()))

    with pytest.raises(ValidationError):
        LeadFilterParams(unknown_param="value")


# ---------------------------------------------------------------------------
# 2. Repository Sorting, Filtering, Tenant Isolation & Export Tests (PostgreSQL)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_lead_repository_default_sorting_and_tiebreaker():
    """Default list_by_business sorts by created_at DESC with Lead.id DESC tie-breaker."""
    enforce_test_database_isolation(get_settings().async_database_url)
    biz_id = None
    async with async_session_factory() as db:
        try:
            biz = await _create_business(db, name="Default Sort Biz")
            biz_id = biz.id

            base = datetime(2026, 5, 1, 10, 0, tzinfo=timezone.utc)
            oldest = await _create_lead_with_timestamps(
                db,
                business_id=biz_id,
                name="Oldest",
                contact="+923001000001",
                score="cold",
                status="new",
                created_at=base,
                updated_at=base,
            )
            tie_a = await _create_lead_with_timestamps(
                db,
                business_id=biz_id,
                name="Tie A",
                contact="+923001000002",
                score="warm",
                status="contacted",
                created_at=base + timedelta(hours=2),
                updated_at=base + timedelta(hours=2),
            )
            tie_b = await _create_lead_with_timestamps(
                db,
                business_id=biz_id,
                name="Tie B",
                contact="+923001000003",
                score="hot",
                status="qualified",
                created_at=base + timedelta(hours=2),
                updated_at=base + timedelta(hours=2),
            )
            newest = await _create_lead_with_timestamps(
                db,
                business_id=biz_id,
                name="Newest",
                contact="+923001000004",
                score="hot",
                status="converted",
                created_at=base + timedelta(hours=4),
                updated_at=base + timedelta(hours=4),
            )

            expected_tie_order = sorted([tie_a.id, tie_b.id], reverse=True)
            items, total = await lead_repository.list_by_business(db, business_id=biz_id)
            assert total == 4
            assert [item.id for item in items] == [
                newest.id,
                expected_tie_order[0],
                expected_tie_order[1],
                oldest.id,
            ]
        finally:
            if biz_id is not None:
                await _delete_businesses(db, biz_id)


@pytest.mark.asyncio
async def test_lead_repository_all_allowlisted_sort_fields_asc_and_desc():
    """All 4 allowlisted sort columns ('created_at', 'updated_at', 'score', 'status') sort cleanly asc & desc."""
    enforce_test_database_isolation(get_settings().async_database_url)
    biz_id = None
    async with async_session_factory() as db:
        try:
            biz = await _create_business(db, name="All Sort Columns Biz")
            biz_id = biz.id
            base = datetime(2026, 6, 1, 9, 0, tzinfo=timezone.utc)

            leads = [
                await _create_lead_with_timestamps(
                    db,
                    business_id=biz_id,
                    name="Lead 1",
                    contact="+923002000001",
                    score="warm",
                    status="qualified",
                    created_at=base + timedelta(hours=1),
                    updated_at=base + timedelta(hours=40),
                ),
                await _create_lead_with_timestamps(
                    db,
                    business_id=biz_id,
                    name="Lead 2",
                    contact="+923002000002",
                    score="cold",
                    status="new",
                    created_at=base + timedelta(hours=3),
                    updated_at=base + timedelta(hours=10),
                ),
                await _create_lead_with_timestamps(
                    db,
                    business_id=biz_id,
                    name="Lead 3",
                    contact="+923002000003",
                    score="hot",
                    status="converted",
                    created_at=base + timedelta(hours=2),
                    updated_at=base + timedelta(hours=30),
                ),
                await _create_lead_with_timestamps(
                    db,
                    business_id=biz_id,
                    name="Lead 4",
                    contact="+923002000004",
                    score="hot",
                    status="contacted",
                    created_at=base + timedelta(hours=4),
                    updated_at=base + timedelta(hours=20),
                ),
            ]

            for sort_field in ("created_at", "updated_at", "score", "status"):
                asc_items, asc_total = await lead_repository.list_by_business(
                    db, business_id=biz_id, sort=sort_field, order="asc"
                )
                desc_items, desc_total = await lead_repository.list_by_business(
                    db, business_id=biz_id, sort=sort_field, order="desc"
                )
                assert asc_total == 4
                assert desc_total == 4

                expected_asc = [
                    row.id
                    for row in sorted(
                        leads,
                        key=lambda row: (getattr(row, sort_field), row.id),
                    )
                ]
                expected_desc = [
                    row.id
                    for row in sorted(
                        leads,
                        key=lambda row: (getattr(row, sort_field), row.id),
                        reverse=True,
                    )
                ]
                assert [row.id for row in asc_items] == expected_asc
                assert [row.id for row in desc_items] == expected_desc
        finally:
            if biz_id is not None:
                await _delete_businesses(db, biz_id)


@pytest.mark.asyncio
async def test_lead_repository_rejects_invalid_sort_order_and_bounds():
    """Repository rejects invalid sort/order fields, SQL injection strings, and invalid bounds."""
    enforce_test_database_isolation(get_settings().async_database_url)
    biz_id = uuid.uuid4()
    async with async_session_factory() as db:
        for bad_sort in ("name", "CREATED_AT", "created_at DESC", "id; DROP TABLE leads;--", ""):
            with pytest.raises(ValueError, match="Unsupported lead sort field"):
                await lead_repository.list_by_business(db, business_id=biz_id, sort=bad_sort)
            with pytest.raises(ValueError, match="Unsupported lead sort field"):
                await lead_repository.list_for_export(db, business_id=biz_id, sort=bad_sort)

        for bad_order in ("up", "ASC", "DESC", "", "desc; --"):
            with pytest.raises(ValueError, match="Unsupported sort order"):
                await lead_repository.list_by_business(db, business_id=biz_id, order=bad_order)
            with pytest.raises(ValueError, match="Unsupported sort order"):
                await lead_repository.list_for_export(db, business_id=biz_id, order=bad_order)

        with pytest.raises(ValueError):
            await lead_repository.list_by_business(db, business_id=biz_id, limit=-1)
        with pytest.raises(ValueError):
            await lead_repository.list_by_business(db, business_id=biz_id, offset=-1)
        with pytest.raises(ValueError):
            await lead_repository.list_for_export(db, business_id=biz_id, batch_size=0)
        with pytest.raises(ValueError):
            await lead_repository.list_for_export(db, business_id=biz_id, max_rows=0)


@pytest.mark.asyncio
async def test_lead_repository_filters_pagination_and_total_count():
    """Filtering by status, score, date_from/date_to, and pagination returns accurate slices and total."""
    enforce_test_database_isolation(get_settings().async_database_url)
    biz_id = None
    async with async_session_factory() as db:
        try:
            biz = await _create_business(db, name="Filter & Page Biz")
            biz_id = biz.id
            base = datetime(2026, 7, 1, 0, 0, tzinfo=timezone.utc)

            specs: List[Tuple[str, str, str, int]] = [
                ("L1", "hot", "qualified", 1),
                ("L2", "hot", "qualified", 2),
                ("L3", "hot", "qualified", 3),
                ("L4", "hot", "new", 4),
                ("L5", "warm", "qualified", 5),
                ("L6", "hot", "qualified", 10),
            ]
            created: List[Lead] = []
            for idx, (label, score, status, day_offset) in enumerate(specs, start=1):
                ts = base + timedelta(days=day_offset)
                created.append(
                    await _create_lead_with_timestamps(
                        db,
                        business_id=biz_id,
                        name=label,
                        contact=f"+92300300000{idx}",
                        score=score,
                        status=status,
                        created_at=ts,
                        updated_at=ts,
                    )
                )

            # Combined filter: hot + qualified within days 1..5 => L1, L2, L3 (total 3)
            items, total = await lead_repository.list_by_business(
                db,
                business_id=biz_id,
                status="qualified",
                score="hot",
                date_from=base + timedelta(days=1),
                date_to=base + timedelta(days=5),
                sort="created_at",
                order="asc",
                limit=1,
                offset=1,
            )
            assert total == 3
            assert [item.name for item in items] == ["L2"]

            with pytest.raises(ValueError, match="date_from"):
                await lead_repository.list_by_business(
                    db,
                    business_id=biz_id,
                    date_from=base + timedelta(days=5),
                    date_to=base + timedelta(days=1),
                )
        finally:
            if biz_id is not None:
                await _delete_businesses(db, biz_id)


@pytest.mark.asyncio
async def test_lead_repository_tenant_isolation_on_list_and_export():
    """Business A list and export queries never return leads belonging to Business B."""
    enforce_test_database_isolation(get_settings().async_database_url)
    biz_a_id = None
    biz_b_id = None
    async with async_session_factory() as db:
        try:
            biz_a = await _create_business(db, name="Tenant A")
            biz_b = await _create_business(db, name="Tenant B")
            biz_a_id = biz_a.id
            biz_b_id = biz_b.id

            lead_a = await lead_repository.create_lead(
                db,
                business_id=biz_a_id,
                name="Alice",
                contact="+923004000001",
                score="hot",
                status="qualified",
            )
            await lead_repository.create_lead(
                db,
                business_id=biz_b_id,
                name="Bob",
                contact="+923004000002",
                score="hot",
                status="qualified",
            )

            list_items, list_total = await lead_repository.list_by_business(
                db, business_id=biz_a_id, status="qualified", score="hot"
            )
            assert list_total == 1
            assert [row.id for row in list_items] == [lead_a.id]
            assert all(row.business_id == biz_a_id for row in list_items)

            export_items = await lead_repository.list_for_export(
                db, business_id=biz_a_id, status="qualified", score="hot"
            )
            assert [row.id for row in export_items] == [lead_a.id]
            assert all(row.business_id == biz_a_id for row in export_items)

            streamed_batches = []
            async for batch in lead_repository.iter_for_export(db, business_id=biz_a_id):
                streamed_batches.append(batch)
            assert len(streamed_batches) == 1
            assert [row.id for row in streamed_batches[0]] == [lead_a.id]
        finally:
            to_delete = [bid for bid in (biz_a_id, biz_b_id) if bid is not None]
            if to_delete:
                await _delete_businesses(db, *to_delete)


@pytest.mark.asyncio
async def test_lead_repository_export_ignores_dashboard_pagination_and_streams_batches():
    """Export query returns >50 matching leads cleanly across batches and honors max_rows."""
    enforce_test_database_isolation(get_settings().async_database_url)
    biz_a_id = None
    biz_b_id = None
    async with async_session_factory() as db:
        try:
            biz_a = await _create_business(db, name="Large Export Biz")
            biz_b = await _create_business(db, name="Noise Export Biz")
            biz_a_id = biz_a.id
            biz_b_id = biz_b.id

            base = datetime(2026, 8, 1, 0, 0, tzinfo=timezone.utc)
            created_a: List[Lead] = []
            for idx in range(62):
                score = "hot" if idx % 2 == 0 else "cold"
                status = "qualified" if idx % 3 == 0 else "new"
                ts = base + timedelta(minutes=idx)
                lead = Lead(
                    business_id=biz_a_id,
                    name=f"Export Lead {idx:02d}",
                    contact=f"+923005{idx:06d}",
                    score=score,
                    status=status,
                    source_channel="web",
                    created_at=ts,
                    updated_at=ts,
                )
                db.add(lead)
                created_a.append(lead)

            # Noise leads in another tenant to confirm strict scoping across large exports
            for idx in range(5):
                db.add(
                    Lead(
                        business_id=biz_b_id,
                        name=f"Other Tenant {idx}",
                        contact=f"+923009{idx:06d}",
                        score="hot",
                        status="qualified",
                        source_channel="web",
                    )
                )
            await db.commit()

            # Dashboard pagination defaults to 50
            paged_items, paged_total = await lead_repository.list_by_business(
                db, business_id=biz_a_id
            )
            assert paged_total == 62
            assert len(paged_items) == 50

            # Full export ignores dashboard limit=50 and respects sort order
            exported_all = await lead_repository.list_for_export(
                db,
                business_id=biz_a_id,
                sort="created_at",
                order="asc",
                batch_size=15,
            )
            assert len(exported_all) == 62
            assert [row.name for row in exported_all] == [f"Export Lead {i:02d}" for i in range(62)]

            # Streamed batches verify batch boundaries and deterministic ordering
            batch_sizes: List[int] = []
            streamed_ids: List[uuid.UUID] = []
            async for batch in lead_repository.iter_for_export(
                db,
                business_id=biz_a_id,
                sort="created_at",
                order="asc",
                batch_size=20,
            ):
                batch_sizes.append(len(batch))
                streamed_ids.extend(item.id for item in batch)
            assert batch_sizes == [20, 20, 20, 2]
            assert streamed_ids == [row.id for row in exported_all]

            # Filtered export returns only matching tenant rows sorted by score ASC, id ASC
            filtered_export = await lead_repository.list_for_export(
                db,
                business_id=biz_a_id,
                status="qualified",
                score="hot",
                sort="created_at",
                order="desc",
                batch_size=5,
            )
            expected_filtered = [
                f"Export Lead {idx:02d}"
                for idx in reversed(range(62))
                if idx % 2 == 0 and idx % 3 == 0
            ]
            assert [row.name for row in filtered_export] == expected_filtered

            # Bounded max_rows cap works cleanly
            capped_export = await lead_repository.list_for_export(
                db,
                business_id=biz_a_id,
                sort="created_at",
                order="asc",
                batch_size=10,
                max_rows=25,
            )
            assert len(capped_export) == 25
            assert [row.name for row in capped_export] == [f"Export Lead {i:02d}" for i in range(25)]
        finally:
            to_delete = [bid for bid in (biz_a_id, biz_b_id) if bid is not None]
            if to_delete:
                await _delete_businesses(db, *to_delete)


@pytest.mark.asyncio
async def test_lead_repository_backward_compatibility_existing_methods():
    """Existing create_lead, get_by_id, list_by_business (without sort/order), update_lead, update_status remain compatible."""
    enforce_test_database_isolation(get_settings().async_database_url)
    biz_id = None
    async with async_session_factory() as db:
        try:
            biz = await _create_business(db, name="Compat Biz")
            biz_id = biz.id

            payload = LeadCreate(
                name="Sara Khan",
                contact="+923007778899",
                need="demo request",
            )
            lead = await lead_repository.create_lead(
                db,
                business_id=biz_id,
                name=payload.name,
                contact=payload.contact,
                need=payload.need,
            )
            fetched = await lead_repository.get_by_id(
                db, lead_id=lead.id, business_id=biz_id
            )
            assert fetched is not None
            assert fetched.id == lead.id

            items, total = await lead_repository.list_by_business(
                db, business_id=biz_id, limit=50, offset=0
            )
            assert total == 1
            assert items[0].id == lead.id

            upd = LeadUpdate(need="Enterprise annual plan")
            updated = await lead_repository.update_lead(
                db,
                lead_id=lead.id,
                business_id=biz_id,
                need=upd.need,
            )
            assert updated is not None
            assert updated.need == "Enterprise annual plan"

            status_updated = await lead_repository.update_status(
                db,
                lead_id=lead.id,
                business_id=biz_id,
                status="converted",
            )
            assert status_updated is not None
            assert status_updated.status == "converted"
        finally:
            if biz_id is not None:
                await _delete_businesses(db, biz_id)
