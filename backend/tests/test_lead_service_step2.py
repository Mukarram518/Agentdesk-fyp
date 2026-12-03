"""Tests for AgentDesk Phase 8.5, Step 2 — LeadService & Secure CSV Export.

Covers all Step 2 requirements against isolated agentdesk_test:
1. list_leads with filters, sorting, pagination, and accurate total count.
2. get_lead within authorized business vs cross-tenant/nonexistent 404 rejection.
3. update_lead_status across all 5 approved statuses, rejecting invalid statuses
   and preserving protected fields and updated_at progression.
4. sanitize_csv_cell neutralization for '=', '+', '-', '@', '\\t', '\\r', and
   leading whitespace followed by formula characters, while preserving safe text,
   None values, and Urdu/Unicode text.
5. export_leads_csv headers, UTF-8 / BOM output, RFC-4180 CSV quoting (commas,
   quotes, newlines), repository filter/sort parity ignoring dashboard pagination,
   database immutability, tenant isolation, batch streaming, and max_rows bounds.
"""

import csv
from datetime import datetime, timedelta, timezone
import io
from typing import List
from unittest.mock import MagicMock
import uuid

import pytest
from pydantic import ValidationError
from sqlalchemy import update

from app.core.config import get_settings
from app.core.csv_security import sanitize_csv_cell
from app.core.database import async_session_factory, enforce_test_database_isolation
from app.models import Business, Conversation, Lead
from app.models.conversation import ConversationChannel
from app.repositories.conversation_repository import conversation_repository
from app.repositories.lead_repository import LeadRepository, lead_repository
from app.schemas.lead import (
    LeadFilterParams,
    LeadListResponse,
    LeadStatusUpdate,
)
from app.services.lead_service import (
    LEAD_CSV_HEADERS,
    LeadNotFoundError,
    LeadService,
    LeadValidationError,
    lead_service,
)


async def _create_business(db, name: str = "Step2 Lead Biz") -> Business:
    """Create a disposable business tenant in agentdesk_test."""
    biz = Business(
        name=name,
        slug=f"step2-lead-biz-{uuid.uuid4().hex[:10]}",
        is_active=True,
    )
    db.add(biz)
    await db.commit()
    await db.refresh(biz)
    return biz


async def _delete_businesses(db, *business_ids: uuid.UUID) -> None:
    """Clean up disposable test businesses (cascades to leads & conversations)."""
    await db.rollback()
    for bid in business_ids:
        biz = await db.get(Business, bid)
        if biz is not None:
            await db.delete(biz)
    await db.commit()


async def _create_lead_row(
    db,
    *,
    business_id: uuid.UUID,
    name: str | None,
    contact: str | None,
    need: str | None,
    score: str = "warm",
    status: str = "new",
    buying_signals: List[str] | None = None,
    source_channel: str = "web",
    conversation_id: uuid.UUID | None = None,
    created_at: datetime | None = None,
    updated_at: datetime | None = None,
) -> Lead:
    """Create a Lead row directly via LeadRepository and optionally assign deterministic timestamps."""
    lead = await lead_repository.create_lead(
        db,
        business_id=business_id,
        conversation_id=conversation_id,
        name=name,
        contact=contact,
        need=need,
        score=score,
        status=status,
        buying_signals=buying_signals or [],
        source_channel=source_channel,
    )
    if created_at is not None or updated_at is not None:
        values = {}
        if created_at is not None:
            values["created_at"] = created_at
        if updated_at is not None:
            values["updated_at"] = updated_at
        await db.execute(update(Lead).where(Lead.id == lead.id).values(**values))
    await db.commit()
    await db.refresh(lead)
    return lead


async def _collect_csv_chunks(async_iter) -> List[bytes]:
    chunks: List[bytes] = []
    async for chunk in async_iter:
        chunks.append(chunk)
    return chunks


# ---------------------------------------------------------------------------
# 1. LeadService Inbox Reads & Status Updates (PostgreSQL)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_lead_service_list_leads_with_filters_pagination_and_total_count():
    """list_leads passes validated filters, sorting, and pagination and returns accurate total count."""
    enforce_test_database_isolation(get_settings().async_database_url)
    biz_a_id = None
    biz_b_id = None
    async with async_session_factory() as db:
        try:
            biz_a = await _create_business(db, name="Inbox Biz A")
            biz_b = await _create_business(db, name="Inbox Biz B")
            biz_a_id = biz_a.id
            biz_b_id = biz_b.id
            base = datetime(2026, 9, 1, 8, 0, tzinfo=timezone.utc)

            await _create_lead_row(
                db,
                business_id=biz_a_id,
                name="First Hot Qualified",
                contact="+923001110001",
                need="Enterprise setup",
                score="hot",
                status="qualified",
                created_at=base + timedelta(hours=1),
                updated_at=base + timedelta(hours=1),
            )
            second = await _create_lead_row(
                db,
                business_id=biz_a_id,
                name="Second Hot Qualified",
                contact="+923001110002",
                need="API access",
                score="hot",
                status="qualified",
                created_at=base + timedelta(hours=2),
                updated_at=base + timedelta(hours=2),
            )
            await _create_lead_row(
                db,
                business_id=biz_a_id,
                name="Third Hot Qualified",
                contact="+923001110003",
                need="Custom domain",
                score="hot",
                status="qualified",
                created_at=base + timedelta(hours=3),
                updated_at=base + timedelta(hours=3),
            )
            await _create_lead_row(
                db,
                business_id=biz_a_id,
                name="Warm New Lead",
                contact="+923001110004",
                need="Basic plan",
                score="warm",
                status="new",
                created_at=base + timedelta(hours=4),
                updated_at=base + timedelta(hours=4),
            )
            # Cross-tenant noise
            await _create_lead_row(
                db,
                business_id=biz_b_id,
                name="Other Biz Qualified",
                contact="+923009990001",
                need="Other tenant lead",
                score="hot",
                status="qualified",
                created_at=base + timedelta(hours=2),
                updated_at=base + timedelta(hours=2),
            )

            filters = LeadFilterParams(
                status="qualified",
                score="hot",
                date_from=base,
                date_to=base + timedelta(hours=3),
                sort="created_at",
                order="asc",
                limit=1,
                offset=1,
            )
            result = await lead_service.list_leads(
                db,
                business_id=biz_a_id,
                filters=filters,
            )
            assert isinstance(result, LeadListResponse)
            assert result.total == 3
            assert result.limit == 1
            assert result.offset == 1
            assert len(result.items) == 1
            assert result.items[0].id == second.id
            assert result.items[0].business_id == biz_a_id
        finally:
            to_del = [bid for bid in (biz_a_id, biz_b_id) if bid is not None]
            if to_del:
                await _delete_businesses(db, *to_del)


@pytest.mark.asyncio
async def test_lead_service_get_lead_tenant_scoped_and_cross_tenant_rejection():
    """get_lead returns own-business lead and raises LeadNotFoundError (404) for cross-tenant or missing UUID."""
    enforce_test_database_isolation(get_settings().async_database_url)
    biz_a_id = None
    biz_b_id = None
    async with async_session_factory() as db:
        try:
            biz_a = await _create_business(db, name="Get Biz A")
            biz_b = await _create_business(db, name="Get Biz B")
            biz_a_id = biz_a.id
            biz_b_id = biz_b.id

            lead_a = await _create_lead_row(
                db,
                business_id=biz_a_id,
                name="Amina Tariq",
                contact="amina@example.com",
                need="Annual plan quote",
                score="hot",
                status="new",
            )
            lead_b = await _create_lead_row(
                db,
                business_id=biz_b_id,
                name="Other Tenant",
                contact="other@example.com",
                need="Hidden",
                score="warm",
                status="new",
            )

            found = await lead_service.get_lead(
                db,
                business_id=biz_a_id,
                lead_id=lead_a.id,
            )
            assert found.id == lead_a.id
            assert found.business_id == biz_a_id

            with pytest.raises(LeadNotFoundError) as exc_cross:
                await lead_service.get_lead(
                    db,
                    business_id=biz_a_id,
                    lead_id=lead_b.id,
                )
            assert exc_cross.value.status_code == 404

            with pytest.raises(LeadNotFoundError) as exc_missing:
                await lead_service.get_lead(
                    db,
                    business_id=biz_a_id,
                    lead_id=uuid.uuid4(),
                )
            assert exc_missing.value.status_code == 404
        finally:
            to_del = [bid for bid in (biz_a_id, biz_b_id) if bid is not None]
            if to_del:
                await _delete_businesses(db, *to_del)


@pytest.mark.asyncio
async def test_lead_service_update_lead_status_validation_immutability_and_timestamps():
    """update_lead_status accepts only LeadStatusUpdate, validates 5 statuses, protects immutable fields, and updates updated_at."""
    enforce_test_database_isolation(get_settings().async_database_url)
    biz_a_id = None
    biz_b_id = None
    async with async_session_factory() as db:
        try:
            biz_a = await _create_business(db, name="Status Biz A")
            biz_b = await _create_business(db, name="Status Biz B")
            biz_a_id = biz_a.id
            biz_b_id = biz_b.id

            conv = await conversation_repository.create_conversation(
                db,
                business_id=biz_a_id,
                channel=ConversationChannel.WEB,
            )
            await db.commit()
            await db.refresh(conv)

            past = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
            lead = await _create_lead_row(
                db,
                business_id=biz_a_id,
                conversation_id=conv.id,
                name="Bilal Siddiqui",
                contact="+923215550100",
                need="Clinic appointment integration",
                score="hot",
                status="new",
                buying_signals=["has_name", "valid_contact", "clear_need", "explicit_buy_intent"],
                source_channel="web",
                created_at=past,
                updated_at=past,
            )
            lead_id = lead.id
            original_score = lead.score
            original_business_id = lead.business_id
            original_conversation_id = lead.conversation_id
            original_name = lead.name
            original_contact = lead.contact
            original_need = lead.need
            original_signals = list(lead.buying_signals)
            original_channel = lead.source_channel
            original_updated_at = lead.updated_at

            # Test all 5 approved statuses
            for target_status in ("contacted", "qualified", "converted", "lost", "new"):
                updated = await lead_service.update_lead_status(
                    db,
                    business_id=biz_a_id,
                    lead_id=lead.id,
                    payload=LeadStatusUpdate(status=target_status),
                )
                assert updated.status == target_status
                # Protected fields must never change
                assert updated.score == original_score
                assert updated.business_id == original_business_id
                assert updated.conversation_id == original_conversation_id
                assert updated.name == original_name
                assert updated.contact == original_contact
                assert updated.need == original_need
                assert updated.buying_signals == original_signals
                assert updated.source_channel == original_channel
                assert updated.updated_at > original_updated_at

            # Invalid statuses and protected field injection rejected at schema and service layer
            for invalid_status in ("closed", "QUALIFIED", "archived", ""):
                with pytest.raises(ValidationError):
                    LeadStatusUpdate(status=invalid_status)

            with pytest.raises(ValidationError):
                LeadStatusUpdate(status="qualified", score="cold")
            with pytest.raises(ValidationError):
                LeadStatusUpdate(status="qualified", business_id=str(biz_b_id))
            with pytest.raises(ValidationError):
                LeadStatusUpdate(status="qualified", conversation_id=str(uuid.uuid4()))

            with pytest.raises(LeadValidationError):
                await lead_service.update_lead_status(
                    db,
                    business_id=biz_a_id,
                    lead_id=lead_id,
                    payload={"status": "qualified"},  # type: ignore[arg-type]
                )

            # Cross-tenant status update rejected with 404 LeadNotFoundError
            with pytest.raises(LeadNotFoundError) as exc_cross:
                await lead_service.update_lead_status(
                    db,
                    business_id=biz_b_id,
                    lead_id=lead_id,
                    payload=LeadStatusUpdate(status="converted"),
                )
            assert exc_cross.value.status_code == 404

            # Lead in Business A remained untouched by failed cross-tenant update
            refreshed = await lead_service.get_lead(
                db,
                business_id=biz_a_id,
                lead_id=lead_id,
            )
            assert refreshed.status == "new"
        finally:
            to_del = [bid for bid in (biz_a_id, biz_b_id) if bid is not None]
            if to_del:
                await _delete_businesses(db, *to_del)


# ---------------------------------------------------------------------------
# 2. CSV Cell Sanitization Unit Tests
# ---------------------------------------------------------------------------


def test_sanitize_csv_cell_neutralizes_formula_injection_and_preserves_safe_text():
    """CSV sanitization protects against formula triggers while keeping safe/Urdu text and None intact."""
    # Direct dangerous prefix characters: =, +, -, @, \t, \r
    assert sanitize_csv_cell("=SUM(A1:A2)") == "'=SUM(A1:A2)"
    assert sanitize_csv_cell("+cmd|'/C calc'!A0") == "'+cmd|'/C calc'!A0"
    assert sanitize_csv_cell("-2+3+cmd|'/C calc'!A0") == "'-2+3+cmd|'/C calc'!A0"
    assert sanitize_csv_cell("@SUM(1+1)*cmd|'/C calc'!A0") == "'@SUM(1+1)*cmd|'/C calc'!A0"
    assert sanitize_csv_cell("\t=1+1") == "'\t=1+1"
    assert sanitize_csv_cell("\tPlain after tab") == "'\tPlain after tab"
    assert sanitize_csv_cell("\r=1+1") == "'\r=1+1"
    assert sanitize_csv_cell("\rPlain after cr") == "'\rPlain after cr"

    # Leading whitespace followed by dangerous characters
    assert sanitize_csv_cell("   =1+1") == "'   =1+1"
    assert sanitize_csv_cell(" +923001234567") == "' +923001234567"
    assert sanitize_csv_cell("\n-100") == "'\n-100"
    assert sanitize_csv_cell("  \n  @SUM(A1)") == "'  \n  @SUM(A1)"
    assert sanitize_csv_cell("  \tHello") == "'  \tHello"
    assert sanitize_csv_cell("  \rHello") == "'  \rHello"

    # Safe ordinary values and None remain unchanged
    assert sanitize_csv_cell(None) == ""
    assert sanitize_csv_cell("") == ""
    assert sanitize_csv_cell("Ali Raza") == "Ali Raza"
    assert sanitize_csv_cell("  Ordinary leading space") == "  Ordinary leading space"
    assert sanitize_csv_cell("Price is $50 - $100 @ office") == "Price is $50 - $100 @ office"
    assert sanitize_csv_cell("user@example.com") == "user@example.com"
    assert sanitize_csv_cell("'=already neutralized") == "'=already neutralized"

    # Urdu & Unicode preservation (and Urdu formula neutralization when prefixed)
    assert sanitize_csv_cell("احمد خان") == "احمد خان"
    assert sanitize_csv_cell("مجھے پرائسنگ اور ڈیمو کی تفصیلات چاہئیں") == "مجھے پرائسنگ اور ڈیمو کی تفصیلات چاہئیں"
    assert sanitize_csv_cell("=احمد") == "'=احمد"


# ---------------------------------------------------------------------------
# 3. LeadService CSV Export Streaming, Encoding, Quoting & DB Parity Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_lead_service_export_csv_headers_sanitization_quoting_unicode_and_db_immutability():
    """CSV export emits headers, neutralizes formulas in all text columns, preserves Unicode/quoting, and leaves DB untouched."""
    enforce_test_database_isolation(get_settings().async_database_url)
    biz_a_id = None
    biz_b_id = None
    async with async_session_factory() as db:
        try:
            biz_a = await _create_business(db, name="CSV Biz A")
            biz_b = await _create_business(db, name="CSV Biz B")
            biz_a_id = biz_a.id
            biz_b_id = biz_b.id
            base = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)

            l_formula = await _create_lead_row(
                db,
                business_id=biz_a_id,
                name="=IMPORTXML(\"http://evil.example\",\"//a\")",
                contact="+923001234567",
                need="-1+cmd|'/C calc'!A0",
                score="hot",
                status="qualified",
                buying_signals=["@SUM(1+1)", "explicit_buy_intent"],
                created_at=base + timedelta(minutes=1),
                updated_at=base + timedelta(minutes=1),
            )
            # Simulate raw/untrimmed values already present in PostgreSQL (leading spaces, \t, \r)
            l_formula_id = l_formula.id
            await db.execute(
                update(Lead)
                .where(Lead.id == l_formula_id)
                .values(contact="  +923001234567", need="\t-1+cmd|'/C calc'!A0")
            )
            l_urdu_quotes = await _create_lead_row(
                db,
                business_id=biz_a_id,
                name="احمد خان",
                contact="ahmad@example.com",
                need='Quote for "AgentDesk, Pro"\nNeed demo in اردو & English',
                score="warm",
                status="new",
                buying_signals=["clear_need"],
                created_at=base + timedelta(minutes=2),
                updated_at=base + timedelta(minutes=2),
            )
            l_urdu_quotes_id = l_urdu_quotes.id
            l_none_fields = await _create_lead_row(
                db,
                business_id=biz_a_id,
                name=None,
                contact=None,
                need="@HYPERLINK(\"http://evil.example\",\"click\")",
                score="cold",
                status="contacted",
                buying_signals=[],
                created_at=base + timedelta(minutes=3),
                updated_at=base + timedelta(minutes=3),
            )
            l_none_fields_id = l_none_fields.id
            await db.execute(
                update(Lead)
                .where(Lead.id == l_none_fields_id)
                .values(need='\r@HYPERLINK("http://evil.example","click")')
            )
            await db.commit()
            # Cross-tenant row must never appear
            await _create_lead_row(
                db,
                business_id=biz_b_id,
                name="Cross Tenant Secret",
                contact="+923999999999",
                need="Confidential",
                score="hot",
                status="converted",
            )

            chunks = await _collect_csv_chunks(
                lead_service.export_leads_csv(
                    db,
                    business_id=biz_a_id,
                    filters=LeadFilterParams(sort="created_at", order="asc"),
                )
            )
            raw_bytes = b"".join(chunks)
            assert raw_bytes.startswith(b"\xef\xbb\xbf")

            decoded = raw_bytes.decode("utf-8-sig")
            rows = list(csv.reader(io.StringIO(decoded, newline="")))
            assert rows[0] == list(LEAD_CSV_HEADERS)
            assert len(rows) == 4  # 1 header + 3 Business A rows

            row_by_id = {row[0]: row for row in rows[1:]}
            assert set(row_by_id.keys()) == {
                str(l_formula_id),
                str(l_urdu_quotes_id),
                str(l_none_fields_id),
            }

            # Row 1: Formula triggers neutralized across name, contact, need, and buying_signals
            r1 = row_by_id[str(l_formula_id)]
            assert r1[1] == '\'=IMPORTXML("http://evil.example","//a")'
            assert r1[2] == "'  +923001234567"
            assert r1[3] == "'\t-1+cmd|'/C calc'!A0"
            assert r1[6] == "'@SUM(1+1); explicit_buy_intent"

            # Row 2: Urdu & commas/quotes/newlines preserved cleanly via RFC 4180 csv.writer
            r2 = row_by_id[str(l_urdu_quotes_id)]
            assert r2[1] == "احمد خان"
            assert r2[2] == "ahmad@example.com"
            assert r2[3] == 'Quote for "AgentDesk, Pro"\nNeed demo in اردو & English'

            # Row 3: None becomes "" and \r@ gets apostrophe prefix
            r3 = row_by_id[str(l_none_fields_id)]
            assert r3[1] == ""
            assert r3[2] == ""
            assert r3[3] == '\'\r@HYPERLINK("http://evil.example","click")'

            # Original DB values must NOT be mutated by CSV export sanitization
            db_lead = await lead_service.get_lead(
                db, business_id=biz_a_id, lead_id=l_formula_id
            )
            assert db_lead.name == '=IMPORTXML("http://evil.example","//a")'
            assert db_lead.contact == "  +923001234567"
            assert db_lead.need == "\t-1+cmd|'/C calc'!A0"

            # Un-BOMed UTF-8 option and empty export header check
            empty_bytes = b"".join(
                await _collect_csv_chunks(
                    lead_service.export_leads_csv(
                        db,
                        business_id=biz_a_id,
                        filters=LeadFilterParams(status="lost"),
                        include_bom=False,
                    )
                )
            )
            assert not empty_bytes.startswith(b"\xef\xbb\xbf")
            empty_rows = list(csv.reader(io.StringIO(empty_bytes.decode("utf-8"), newline="")))
            assert empty_rows == [list(LEAD_CSV_HEADERS)]
        finally:
            to_del = [bid for bid in (biz_a_id, biz_b_id) if bid is not None]
            if to_del:
                await _delete_businesses(db, *to_del)


@pytest.mark.asyncio
async def test_lead_service_export_csv_ignores_dashboard_pagination_and_streams_batches():
    """CSV export applies filters/sorting without dashboard limit/offset pagination and streams via iter_for_export."""
    enforce_test_database_isolation(get_settings().async_database_url)
    biz_a_id = None
    biz_b_id = None
    async with async_session_factory() as db:
        try:
            biz_a = await _create_business(db, name="Stream Export Biz A")
            biz_b = await _create_business(db, name="Stream Export Biz B")
            biz_a_id = biz_a.id
            biz_b_id = biz_b.id

            base = datetime(2026, 9, 20, 0, 0, tzinfo=timezone.utc)
            for idx in range(55):
                ts = base + timedelta(minutes=idx)
                db.add(
                    Lead(
                        business_id=biz_a_id,
                        name=f"Stream Lead {idx:02d}",
                        contact=f"+923008{idx:06d}",
                        need="Product pricing",
                        score="hot" if idx % 2 == 0 else "warm",
                        status="qualified" if idx < 50 else "new",
                        source_channel="web",
                        created_at=ts,
                        updated_at=ts,
                    )
                )
            # Noise in Business B
            db.add(
                Lead(
                    business_id=biz_b_id,
                    name="Noise B",
                    contact="+923009999999",
                    need="Hidden",
                    score="hot",
                    status="qualified",
                    source_channel="web",
                )
            )
            await db.commit()

            # Spy repo ensuring iter_for_export is used and list_for_export / list_by_business are NOT called
            spy_repo = LeadRepository()
            spy_repo.list_for_export = MagicMock(side_effect=AssertionError("Must stream via iter_for_export"))
            spy_repo.list_by_business = MagicMock(side_effect=AssertionError("Must not use paginated list_by_business"))
            streaming_service = LeadService(lead_repo=spy_repo)

            # Even when filters carries dashboard limit=2, offset=3, export yields all 55 rows
            filters = LeadFilterParams(
                sort="created_at",
                order="asc",
                limit=2,
                offset=3,
            )
            chunks = await _collect_csv_chunks(
                streaming_service.export_leads_csv(
                    db,
                    business_id=biz_a_id,
                    filters=filters,
                    batch_size=20,
                    include_bom=False,
                )
            )
            # 1 header chunk + 3 batch chunks (20, 20, 15)
            assert len(chunks) == 4

            parsed_rows = list(
                csv.reader(io.StringIO(b"".join(chunks).decode("utf-8"), newline=""))
            )
            assert parsed_rows[0] == list(LEAD_CSV_HEADERS)
            assert [row[1] for row in parsed_rows[1:]] == [
                f"Stream Lead {idx:02d}" for idx in range(55)
            ]

            # Filtered export returns matching rows across >20 items while honoring max_rows cap
            filtered_chunks = await _collect_csv_chunks(
                streaming_service.export_leads_csv(
                    db,
                    business_id=biz_a_id,
                    filters=LeadFilterParams(
                        status="qualified",
                        score="hot",
                        sort="created_at",
                        order="asc",
                        limit=5,
                        offset=10,
                    ),
                    batch_size=7,
                    max_rows=12,
                    include_bom=False,
                )
            )
            filtered_rows = list(
                csv.reader(io.StringIO(b"".join(filtered_chunks).decode("utf-8"), newline=""))
            )
            expected_names = [f"Stream Lead {idx:02d}" for idx in range(0, 50, 2)][:12]
            assert [row[1] for row in filtered_rows[1:]] == expected_names
        finally:
            to_del = [bid for bid in (biz_a_id, biz_b_id) if bid is not None]
            if to_del:
                await _delete_businesses(db, *to_del)
