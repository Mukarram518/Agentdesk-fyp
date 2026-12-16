"""Comprehensive tests for Phase 17 Stage 3: Global Search & Enhanced Conversation History."""

from datetime import datetime, timedelta, timezone
import json
from typing import Optional
import uuid

from httpx import AsyncClient
import pytest
from sqlalchemy import text

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.models.appointment import Appointment, AppointmentStatus
from app.models.business_member import BusinessMember, MemberRole
from app.models.conversation import Conversation, ConversationChannel, ConversationStatus
from app.models.knowledge import KnowledgeBaseEntry, KnowledgeLanguage, KnowledgeSourceType
from app.models.knowledge_file import KnowledgeFile, KnowledgeFileStatus
from app.models.lead import Lead, LeadScore, LeadStatus
from app.models.message import Message, MessageRole
from tests.conftest import verify_test_user_email

settings = get_settings()


async def _register_and_login(
    async_client: AsyncClient,
    *,
    email: Optional[str] = None,
    password: str = "StrongPassword123!",
    full_name: str = "Stage3 Owner",
) -> tuple[dict, str]:
    target_email = email or f"stage3_{uuid.uuid4().hex[:8]}@example.com"
    reg = await async_client.post(
        "/api/v1/auth/register",
        json={"email": target_email, "password": password, "full_name": full_name},
    )
    assert reg.status_code == 201, reg.text
    await verify_test_user_email(target_email)
    login = await async_client.post(
        "/api/v1/auth/login",
        json={"email": target_email, "password": password},
    )
    assert login.status_code == 200, login.text
    token = login.cookies[settings.SESSION_COOKIE_NAME]
    async_client.cookies.clear()
    return reg.json()["user"], token


async def _create_owner_business(
    async_client: AsyncClient,
    *,
    name: str = "Islamabad Dental Hub",
    email: Optional[str] = None,
) -> tuple[dict, str, uuid.UUID]:
    user, token = await _register_and_login(async_client, email=email)
    res = await async_client.post(
        "/api/v1/businesses",
        json={"name": name, "slug": f"s3-{uuid.uuid4().hex[:8]}"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res.status_code == 201, res.text
    return user, token, uuid.UUID(res.json()["id"])


async def _cleanup_businesses(*business_ids: uuid.UUID) -> None:
    if not business_ids:
        return
    async with async_session_factory() as db:
        await db.execute(
            text("DELETE FROM businesses WHERE id = ANY(:bids)"),
            {"bids": list(business_ids)},
        )
        await db.commit()


# ============================================================================
# 1. Global Search Across All 4 Entities & Tenant Isolation
# ============================================================================


@pytest.mark.asyncio
async def test_global_search_across_all_entities_and_tenant_isolation(
    async_client: AsyncClient,
):
    _ua, token_a, biz_a = await _create_owner_business(async_client, name="Tenant A Dental")
    _ub, token_b, biz_b = await _create_owner_business(async_client, name="Tenant B Clinic")
    staff_user, staff_token = await _register_and_login(async_client, full_name="Staff User")

    try:
        async with async_session_factory() as db:
            db.add(
                BusinessMember(
                    business_id=biz_a,
                    user_id=uuid.UUID(staff_user["id"]),
                    role=MemberRole.MEMBER.value,
                )
            )
            # Tenant A records sharing a common searchable keyword ("Whitening")
            conv_a = Conversation(
                business_id=biz_a,
                channel=ConversationChannel.WHATSAPP.value,
                language="en",
                status=ConversationStatus.COMPLETED.value,
                external_contact_id="+923001234567",
                summary="Customer inquired about Whitening package pricing.",
            )
            db.add(conv_a)
            await db.flush()
            db.add(
                Message(
                    business_id=biz_a,
                    conversation_id=conv_a.id,
                    role=MessageRole.USER.value,
                    content="Do you have laser Whitening sessions available this week?",
                )
            )
            lead_a = Lead(
                business_id=biz_a,
                conversation_id=conv_a.id,
                name="Hina Tariq",
                contact="+923001234567",
                need="Teeth Whitening Consultation",
                score=LeadScore.HOT.value,
                status=LeadStatus.NEW.value,
                source_channel=ConversationChannel.WHATSAPP.value,
            )
            db.add(lead_a)
            appt_a = Appointment(
                business_id=biz_a,
                conversation_id=conv_a.id,
                customer_name="Hina Tariq",
                customer_phone="+923001234567",
                service="Teeth Whitening Follow-up",
                scheduled_at=datetime.now(timezone.utc) + timedelta(days=2),
                duration_minutes=45,
                status=AppointmentStatus.CONFIRMED.value,
            )
            db.add(appt_a)

            kb_file_a = KnowledgeFile(
                business_id=biz_a,
                filename="whitening-brochure.pdf",
                mime_type="application/pdf",
                size_bytes=512,
                storage_key=f"s3/{uuid.uuid4().hex}/whitening.pdf",
                processing_status=KnowledgeFileStatus.READY.value,
            )
            db.add(kb_file_a)
            await db.flush()
            db.add(
                KnowledgeBaseEntry(
                    business_id=biz_a,
                    source_type=KnowledgeSourceType.FAQ.value,
                    question="How long does teeth Whitening last?",
                    answer="Results typically last 6 to 12 months.",
                    language=KnowledgeLanguage.EN.value,
                )
            )
            db.add(
                KnowledgeBaseEntry(
                    business_id=biz_a,
                    source_type=KnowledgeSourceType.DOCUMENT_CHUNK.value,
                    source_file_id=kb_file_a.id,
                    chunk_index=0,
                    section_title="Care Guide",
                    answer="Avoid dark coffee for 48 hours after treatment.",
                    language=KnowledgeLanguage.EN.value,
                )
            )

            # Tenant B distraction records using the same keyword ("Whitening")
            conv_b = Conversation(
                business_id=biz_b,
                channel=ConversationChannel.WEB.value,
                language="en",
                status=ConversationStatus.ACTIVE.value,
                summary="Tenant B Secret Whitening Discussion",
            )
            db.add(conv_b)
            await db.flush()
            db.add(
                Message(
                    business_id=biz_b,
                    conversation_id=conv_b.id,
                    role=MessageRole.USER.value,
                    content="Tenant B Whitening secret transcript",
                )
            )
            db.add(
                Lead(
                    business_id=biz_b,
                    conversation_id=conv_b.id,
                    name="Secret Tenant B Customer",
                    contact="+923339998877",
                    need="Whitening VIP",
                    score=LeadScore.WARM.value,
                    status=LeadStatus.NEW.value,
                    source_channel=ConversationChannel.WEB.value,
                )
            )
            db.add(
                Appointment(
                    business_id=biz_b,
                    conversation_id=conv_b.id,
                    customer_name="Secret Tenant B Appt",
                    customer_phone="+923339998877",
                    service="Whitening VIP",
                    scheduled_at=datetime.now(timezone.utc) + timedelta(days=3),
                    duration_minutes=30,
                    status=AppointmentStatus.CONFIRMED.value,
                )
            )
            db.add(
                KnowledgeBaseEntry(
                    business_id=biz_b,
                    source_type=KnowledgeSourceType.FAQ.value,
                    question="Tenant B Whitening Secret FAQ",
                    answer="Confidential",
                    language=KnowledgeLanguage.EN.value,
                )
            )
            await db.commit()

        # Unauthenticated rejected (401), non-owner member rejected (403)
        unauth = await async_client.get("/api/v1/search?q=Whitening")
        assert unauth.status_code == 401
        staff_res = await async_client.get(
            "/api/v1/search?q=Whitening",
            headers={"Authorization": f"Bearer {staff_token}"},
        )
        assert staff_res.status_code == 403

        # Tenant A owner gets matches across all 4 categories and ZERO Tenant B data
        res_a = await async_client.get(
            f"/api/v1/search?q=Whitening&limit=10&business_id={biz_b}",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert res_a.status_code == 200, res_a.text
        data_a = res_a.json()
        assert data_a["query"] == "Whitening"
        assert data_a["limit"] == 10
        assert len(data_a["conversations"]) == 1
        assert len(data_a["leads"]) == 1
        assert len(data_a["appointments"]) == 1
        assert len(data_a["knowledge"]) == 2  # FAQ + brochure document chunk!
        assert data_a["total"] == 5

        assert data_a["conversations"][0]["id"] == str(conv_a.id)
        assert data_a["conversations"][0]["href"] == f"/conversations/{conv_a.id}"
        assert data_a["leads"][0]["href"] == "/leads"
        assert data_a["appointments"][0]["href"] == "/appointments"
        raw_json = json.dumps(data_a)
        assert "Secret Tenant B" not in raw_json
        assert str(biz_b) not in raw_json
        assert str(biz_a) not in raw_json  # No unnecessary internal business_id exposure

        # Bounded limit check (limit=1 returns max 1 KB entry)
        res_limited = await async_client.get(
            "/api/v1/search?q=Whitening&limit=1",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert res_limited.status_code == 200
        assert len(res_limited.json()["knowledge"]) == 1
    finally:
        await _cleanup_businesses(biz_a, biz_b)
        async with async_session_factory() as db:
            await db.execute(
                text("DELETE FROM users WHERE id = :uid"),
                {"uid": uuid.UUID(staff_user["id"])},
            )
            await db.commit()


# ============================================================================
# 2. Query Validation, Wildcard Escaping & Rate Limiting
# ============================================================================


@pytest.mark.asyncio
async def test_global_search_validation_wildcard_escaping_and_rate_limit(
    async_client: AsyncClient,
    monkeypatch,
):
    _u, token, biz_id = await _create_owner_business(async_client)
    try:
        async with async_session_factory() as db:
            db.add(
                Lead(
                    business_id=biz_id,
                    name="Normal Customer",
                    contact="+923001112233",
                    need="Regular Consultation",
                    score=LeadScore.COLD.value,
                    status=LeadStatus.NEW.value,
                    source_channel=ConversationChannel.WEB.value,
                )
            )
            db.add(
                Lead(
                    business_id=biz_id,
                    name="Literal % and _ Lead",
                    contact="+923004445566",
                    need="100% Discount Check_01",
                    score=LeadScore.WARM.value,
                    status=LeadStatus.NEW.value,
                    source_channel=ConversationChannel.WEB.value,
                )
            )
            await db.commit()

        # Invalid queries -> 422
        for bad_url in [
            "/api/v1/search",
            "/api/v1/search?q=",
            "/api/v1/search?q=%20%20%20",
            f"/api/v1/search?q={'a' * 121}",
            "/api/v1/search?q=bad%00query",
            "/api/v1/search?q=hello&limit=0",
            "/api/v1/search?q=hello&limit=21",
        ]:
            bad_res = await async_client.get(
                bad_url,
                headers={"Authorization": f"Bearer {token}"},
            )
            assert bad_res.status_code == 422, f"Expected 422 for {bad_url}, got {bad_res.status_code}"

        # Wildcards `%` and `_` must NOT act as match-all wildcards; only match literal `%` / `_` lead!
        pct_res = await async_client.get(
            "/api/v1/search?q=%25",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert pct_res.status_code == 200
        assert len(pct_res.json()["leads"]) == 1
        assert pct_res.json()["leads"][0]["title"] == "Literal % and _ Lead"

        underscore_res = await async_client.get(
            "/api/v1/search?q=_01",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert underscore_res.status_code == 200
        assert len(underscore_res.json()["leads"]) == 1

        # Rate limit enforcement: 2 prior search requests already consumed -> limit=3 allows 1 more, rejects 4th
        monkeypatch.setattr(settings, "SEARCH_RATE_LIMIT_USER", 3)
        monkeypatch.setattr(settings, "SEARCH_RATE_LIMIT_BUSINESS", 3)
        r3 = await async_client.get(
            "/api/v1/search?q=Regular",
            headers={"Authorization": f"Bearer {token}"},
        )
        r4 = await async_client.get(
            "/api/v1/search?q=Regular",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r3.status_code == 200
        assert r4.status_code == 429
    finally:
        await _cleanup_businesses(biz_id)


# ============================================================================
# 3. Enhanced Conversation History: Search + Linked Customer/Lead/Appointment
# ============================================================================


@pytest.mark.asyncio
async def test_enhanced_conversation_history_search_and_linked_records(
    async_client: AsyncClient,
):
    _ua, token_a, biz_a = await _create_owner_business(async_client, name="Conv Search A")
    _ub, token_b, biz_b = await _create_owner_business(async_client, name="Conv Search B")

    try:
        async with async_session_factory() as db:
            # Conv 1: Linked Lead + Appointment + URDU transcript message
            conv1 = Conversation(
                business_id=biz_a,
                channel=ConversationChannel.WHATSAPP.value,
                language="ur",
                status=ConversationStatus.COMPLETED.value,
                external_contact_id="+923215551122",
                summary="Customer booked implant checkup",
            )
            # Conv 2: Separate web conversation matching a different phrase
            conv2 = Conversation(
                business_id=biz_a,
                channel=ConversationChannel.WEB.value,
                language="en",
                status=ConversationStatus.ACTIVE.value,
                summary="General hours inquiry",
            )
            # Conv B: Cross-tenant distraction with matching keyword
            conv_b = Conversation(
                business_id=biz_b,
                channel=ConversationChannel.WEB.value,
                language="en",
                status=ConversationStatus.ACTIVE.value,
                summary="Secret Tenant B Implant inquiry",
            )
            db.add_all([conv1, conv2, conv_b])
            await db.flush()

            db.add(
                Message(
                    business_id=biz_a,
                    conversation_id=conv1.id,
                    role=MessageRole.USER.value,
                    content="مجھے امپلانٹ کے لیے اپائنٹمنٹ چاہیے",
                )
            )
            db.add(
                Message(
                    business_id=biz_a,
                    conversation_id=conv2.id,
                    role=MessageRole.USER.value,
                    content="What time does the clinic open?",
                )
            )
            db.add(
                Lead(
                    business_id=biz_a,
                    conversation_id=conv1.id,
                    name="Zainab Malik",
                    contact="+923215551122",
                    need="Dental Implant Package",
                    score=LeadScore.HOT.value,
                    status=LeadStatus.QUALIFIED.value,
                    source_channel=ConversationChannel.WHATSAPP.value,
                )
            )
            db.add(
                Appointment(
                    business_id=biz_a,
                    conversation_id=conv1.id,
                    customer_name="Zainab Malik",
                    customer_phone="+923215551122",
                    service="Implant Evaluation",
                    scheduled_at=datetime.now(timezone.utc) + timedelta(days=4),
                    duration_minutes=30,
                    status=AppointmentStatus.CONFIRMED.value,
                )
            )
            await db.commit()

        # Keyword search matches linked lead name ("Zainab")
        list_lead_q = await async_client.get(
            "/api/v1/conversations?q=Zainab",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert list_lead_q.status_code == 200, list_lead_q.text
        lead_items = list_lead_q.json()["items"]
        assert len(lead_items) == 1
        assert lead_items[0]["id"] == str(conv1.id)
        assert lead_items[0]["customer_name"] == "Zainab Malik"
        assert lead_items[0]["customer_contact"] == "+923215551122"
        assert lead_items[0]["linked_lead"]["need"] == "Dental Implant Package"
        assert len(lead_items[0]["linked_appointments"]) == 1
        assert lead_items[0]["linked_appointments"][0]["service"] == "Implant Evaluation"

        # Keyword search matches message transcript content ("clinic open") + preserves channel filter
        list_msg_q = await async_client.get(
            "/api/v1/conversations?q=clinic%20open&channel=web",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert list_msg_q.status_code == 200
        assert [i["id"] for i in list_msg_q.json()["items"]] == [str(conv2.id)]

        # Cross-tenant keyword search returns 0 Tenant A items for Tenant B
        list_b_q = await async_client.get(
            "/api/v1/conversations?q=Zainab",
            headers={"Authorization": f"Bearer {token_b}"},
        )
        assert list_b_q.status_code == 200
        assert list_b_q.json()["total"] == 0

        # Detail endpoint returns full chronological transcript + linked customer, lead, appointment
        detail_a = await async_client.get(
            f"/api/v1/conversations/{conv1.id}",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert detail_a.status_code == 200, detail_a.text
        detail_json = detail_a.json()
        assert detail_json["customer_name"] == "Zainab Malik"
        assert detail_json["linked_lead"]["score"] == "hot"
        assert len(detail_json["linked_appointments"]) == 1
        assert len(detail_json["messages"]) == 1

        # Cross-tenant detail access returns 404 (BOLA protection intact)
        detail_b = await async_client.get(
            f"/api/v1/conversations/{conv1.id}",
            headers={"Authorization": f"Bearer {token_b}"},
        )
        assert detail_b.status_code == 404
    finally:
        await _cleanup_businesses(biz_a, biz_b)
