"""Comprehensive API, service, repository, and security tests for Phase 13 Conversation History."""

from datetime import datetime, timedelta, timezone
from typing import Tuple
import uuid

from httpx import AsyncClient
import pytest
from sqlalchemy import select

from app.core.database import async_session_factory
from app.models import (
    Business,
    BusinessMember,
    Conversation,
    ConversationChannel,
    ConversationStatus,
    MemberRole,
    MessageDeliveryStatus,
    MessageRole,
    User,
)
from app.repositories import (
    conversation_repository,
    message_repository,
)
from app.services.conversation_service import (
    ConversationValidationError,
    conversation_service,
)
from tests.conftest import verify_test_user_email


async def _register_and_login(async_client: AsyncClient, *, name: str) -> Tuple[uuid.UUID, str]:
    email = f"conv_{uuid.uuid4().hex[:10]}@example.com"
    password = "StrongPassword123!"
    reg = await async_client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "full_name": name},
    )
    assert reg.status_code == 201, reg.text
    user_id = uuid.UUID(reg.json()["user"]["id"])
    await verify_test_user_email(email)

    login = await async_client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200, login.text
    async_client.cookies.clear()
    token = login.cookies["agentdesk_session"]
    return user_id, token


async def _create_owner_business(
    async_client: AsyncClient,
    *,
    owner_name: str = "Conv Owner",
    business_name: str = "Conv Clinic",
) -> Tuple[uuid.UUID, str, uuid.UUID]:
    user_id, token = await _register_and_login(async_client, name=owner_name)
    res = await async_client.post(
        "/api/v1/businesses",
        headers={"Authorization": f"Bearer {token}"},
        json={"name": business_name},
    )
    assert res.status_code == 201, res.text
    biz_id = uuid.UUID(res.json()["id"])
    return user_id, token, biz_id


async def _cleanup(business_ids: list[uuid.UUID], user_ids: list[uuid.UUID]) -> None:
    async with async_session_factory() as db:
        for bid in business_ids:
            biz = await db.get(Business, bid)
            if biz is not None:
                await db.delete(biz)
        for uid in user_ids:
            user = await db.get(User, uid)
            if user is not None:
                await db.delete(user)
        await db.commit()


@pytest.mark.asyncio
async def test_conversation_endpoints_auth_rbac_and_missing_business(async_client: AsyncClient):
    """Verify 401 unauthenticated, 404 without business, and 403 non-owner RBAC."""
    fake_id = uuid.uuid4()

    for path in (
        "/api/v1/conversations",
        f"/api/v1/conversations/{fake_id}",
        f"/api/v1/conversations/{fake_id}/messages",
    ):
        unauth = await async_client.get(path)
        assert unauth.status_code == 401

    no_biz_uid, no_biz_tok = await _register_and_login(async_client, name="No Biz User")
    owner_uid, _owner_tok, biz_id = await _create_owner_business(async_client)
    staff_uid, staff_tok = await _register_and_login(async_client, name="Staff User")

    try:
        no_biz_res = await async_client.get(
            "/api/v1/conversations",
            headers={"Authorization": f"Bearer {no_biz_tok}"},
        )
        assert no_biz_res.status_code == 404

        async with async_session_factory() as db:
            db.add(
                BusinessMember(
                    business_id=biz_id,
                    user_id=staff_uid,
                    role=MemberRole.MEMBER.value,
                )
            )
            await db.commit()

        for path in (
            "/api/v1/conversations",
            f"/api/v1/conversations/{fake_id}",
            f"/api/v1/conversations/{fake_id}/messages",
        ):
            forbidden = await async_client.get(
                path,
                headers={"Authorization": f"Bearer {staff_tok}"},
            )
            assert forbidden.status_code == 403
    finally:
        await _cleanup([biz_id], [no_biz_uid, owner_uid, staff_uid])


@pytest.mark.asyncio
async def test_conversation_history_filters_pagination_multichannel_and_tenant_isolation(
    async_client: AsyncClient,
):
    """Verify list filters, pagination, multi-channel metadata, message ordering, and BOLA isolation."""
    owner_a, tok_a, biz_a = await _create_owner_business(async_client, business_name="Bookshop A")
    owner_b, tok_b, biz_b = await _create_owner_business(async_client, business_name="Clinic B")

    now = datetime.now(timezone.utc)
    t1 = now - timedelta(days=3)
    t2 = now - timedelta(days=1)
    t3 = now - timedelta(hours=2)

    try:
        async with async_session_factory() as db:
            # 1. Web chat conversation (English, active)
            c_web = await conversation_repository.create_conversation(
                db,
                business_id=biz_a,
                channel=ConversationChannel.WEB.value,
                language="en",
                status=ConversationStatus.ACTIVE.value,
                started_at=t1,
            )
            w_u1 = await message_repository.create_message(
                db,
                conversation_id=c_web.id,
                business_id=biz_a,
                role=MessageRole.USER.value,
                content="What are your opening hours?",
                request_id=uuid.uuid4(),
            )
            await message_repository.create_message(
                db,
                conversation_id=c_web.id,
                business_id=biz_a,
                role=MessageRole.ASSISTANT.value,
                content="We are open from 9 AM to 6 PM daily.",
                reply_to_id=w_u1.id,
            )

            # 2. WhatsApp conversation (Urdu, completed, external contact + delivery statuses)
            c_wa = await conversation_repository.create_conversation(
                db,
                business_id=biz_a,
                channel=ConversationChannel.WHATSAPP.value,
                language="ur",
                status=ConversationStatus.COMPLETED.value,
                started_at=t2,
                external_contact_id="923001234567",
            )
            await conversation_repository.close_conversation(
                db,
                business_id=biz_a,
                conversation_id=c_wa.id,
                status=ConversationStatus.COMPLETED.value,
                outcome="faq_answered",
                summary="Customer asked about 11th class book pricing in Urdu.",
                ended_at=t2 + timedelta(minutes=6),
            )
            wa_u1 = await message_repository.create_message(
                db,
                conversation_id=c_wa.id,
                business_id=biz_a,
                role=MessageRole.USER.value,
                content="مجھے گیارہویں کلاس کی کتاب کی قیمت بتائیں۔",
                external_message_id="wamid.inbound.001",
            )
            await message_repository.create_message(
                db,
                conversation_id=c_wa.id,
                business_id=biz_a,
                role=MessageRole.ASSISTANT.value,
                content="گیارہویں کلاس کی کتاب کی قیمت آٹھ سو پچاس روپے ہے۔",
                reply_to_id=wa_u1.id,
                external_message_id="wamid.outbound.001",
                delivery_status=MessageDeliveryStatus.DELIVERED.value,
            )

            # 3. Voice conversation (Mixed Roman Urdu, completed)
            c_voice = await conversation_repository.create_conversation(
                db,
                business_id=biz_a,
                channel=ConversationChannel.VOICE.value,
                language="mixed",
                status=ConversationStatus.COMPLETED.value,
                started_at=t3,
            )
            await conversation_repository.close_conversation(
                db,
                business_id=biz_a,
                conversation_id=c_voice.id,
                status=ConversationStatus.COMPLETED.value,
                outcome="stopped_by_client",
                ended_at=t3 + timedelta(minutes=3),
            )
            await message_repository.create_message(
                db,
                conversation_id=c_voice.id,
                business_id=biz_a,
                role=MessageRole.ASSISTANT.value,
                content="Assalam-o-Alaikum, how can I help you today?",
            )
            v_u1 = await message_repository.create_message(
                db,
                conversation_id=c_voice.id,
                business_id=biz_a,
                role=MessageRole.USER.value,
                content="Physics ki kitab mil jayegi?",
                request_id=uuid.uuid4(),
            )
            await message_repository.create_message(
                db,
                conversation_id=c_voice.id,
                business_id=biz_a,
                role=MessageRole.ASSISTANT.value,
                content="Ji bilkul, physics ki kitab available hai.",
                reply_to_id=v_u1.id,
            )

            # Tenant B conversation (must remain completely isolated from Tenant A)
            c_b = await conversation_repository.create_conversation(
                db,
                business_id=biz_b,
                channel=ConversationChannel.WHATSAPP.value,
                language="en",
                status=ConversationStatus.ACTIVE.value,
                started_at=now,
                external_contact_id="923119998877",
            )
            await message_repository.create_message(
                db,
                conversation_id=c_b.id,
                business_id=biz_b,
                role=MessageRole.USER.value,
                content="Secret Tenant B message",
            )
            await db.commit()

        # 1. Tenant A list (default sort started_at desc: voice -> whatsapp -> web)
        res_all = await async_client.get(
            "/api/v1/conversations",
            headers={"Authorization": f"Bearer {tok_a}"},
        )
        assert res_all.status_code == 200, res_all.text
        data_all = res_all.json()
        assert data_all["total"] == 3
        assert data_all["limit"] == 20
        assert data_all["offset"] == 0
        assert [item["id"] for item in data_all["items"]] == [
            str(c_voice.id),
            str(c_wa.id),
            str(c_web.id),
        ]
        assert all(item["business_id"] == str(biz_a) for item in data_all["items"])
        assert str(c_b.id) not in res_all.text
        assert "Secret Tenant B message" not in res_all.text

        # Pagination: limit=2, offset=1
        res_page = await async_client.get(
            "/api/v1/conversations?limit=2&offset=1",
            headers={"Authorization": f"Bearer {tok_a}"},
        )
        assert res_page.status_code == 200
        page_data = res_page.json()
        assert page_data["total"] == 3
        assert page_data["limit"] == 2
        assert page_data["offset"] == 1
        assert [item["id"] for item in page_data["items"]] == [str(c_wa.id), str(c_web.id)]

        # Filters: channel=whatsapp, language=ur, status=completed, date range
        res_wa = await async_client.get(
            "/api/v1/conversations?channel=whatsapp&language=ur&status=completed",
            headers={"Authorization": f"Bearer {tok_a}"},
        )
        assert res_wa.status_code == 200
        wa_items = res_wa.json()["items"]
        assert len(wa_items) == 1
        assert wa_items[0]["id"] == str(c_wa.id)
        assert wa_items[0]["external_contact_id"] == "923001234567"
        assert wa_items[0]["message_count"] == 2
        assert wa_items[0]["outcome"] == "faq_answered"
        assert wa_items[0]["summary"] == "Customer asked about 11th class book pricing in Urdu."

        # Language filter regression: English ('en'), Urdu ('ur'), and Roman Urdu / Mixed ('mixed')
        res_mixed = await async_client.get(
            "/api/v1/conversations?language=mixed",
            headers={"Authorization": f"Bearer {tok_a}"},
        )
        assert res_mixed.status_code == 200, res_mixed.text
        mixed_data = res_mixed.json()
        assert mixed_data["total"] == 1
        assert [item["id"] for item in mixed_data["items"]] == [str(c_voice.id)]
        assert mixed_data["items"][0]["language"] == "mixed"

        res_en = await async_client.get(
            "/api/v1/conversations?language=en",
            headers={"Authorization": f"Bearer {tok_a}"},
        )
        assert res_en.status_code == 200, res_en.text
        assert res_en.json()["total"] == 1
        assert [item["id"] for item in res_en.json()["items"]] == [str(c_web.id)]

        res_ur = await async_client.get(
            "/api/v1/conversations?language=ur",
            headers={"Authorization": f"Bearer {tok_a}"},
        )
        assert res_ur.status_code == 200, res_ur.text
        assert res_ur.json()["total"] == 1
        assert [item["id"] for item in res_ur.json()["items"]] == [str(c_wa.id)]

        date_from = (t2 - timedelta(minutes=5)).isoformat()
        date_to = (t2 + timedelta(minutes=5)).isoformat()
        res_dates = await async_client.get(
            "/api/v1/conversations",
            params={"date_from": date_from, "date_to": date_to},
            headers={"Authorization": f"Bearer {tok_a}"},
        )
        assert res_dates.status_code == 200
        assert [item["id"] for item in res_dates.json()["items"]] == [str(c_wa.id)]

        # Detail view: WhatsApp safe contact + delivery_status without raw external_message_id/request_id
        detail_wa = await async_client.get(
            f"/api/v1/conversations/{c_wa.id}",
            headers={"Authorization": f"Bearer {tok_a}"},
        )
        assert detail_wa.status_code == 200, detail_wa.text
        wa_detail_json = detail_wa.json()
        assert wa_detail_json["channel"] == "whatsapp"
        assert wa_detail_json["external_contact_id"] == "923001234567"
        assert wa_detail_json["message_count"] == 2
        assert len(wa_detail_json["messages"]) == 2
        m_user, m_asst = wa_detail_json["messages"]
        assert m_user["role"] == "user"
        assert m_asst["role"] == "assistant"
        assert m_asst["reply_to_id"] == m_user["id"]
        assert m_asst["delivery_status"] == "delivered"
        assert "external_message_id" not in m_asst
        assert "request_id" not in m_user

        # Paginated /messages endpoint preserves chronological ordering on Voice conversation
        msgs_p1 = await async_client.get(
            f"/api/v1/conversations/{c_voice.id}/messages?limit=2&offset=0",
            headers={"Authorization": f"Bearer {tok_a}"},
        )
        assert msgs_p1.status_code == 200
        p1_json = msgs_p1.json()
        assert p1_json["total"] == 3
        assert len(p1_json["items"]) == 2
        assert p1_json["items"][0]["role"] == "assistant"  # greeting
        assert p1_json["items"][1]["role"] == "user"

        msgs_p2 = await async_client.get(
            f"/api/v1/conversations/{c_voice.id}/messages?limit=2&offset=2",
            headers={"Authorization": f"Bearer {tok_a}"},
        )
        assert msgs_p2.status_code == 200
        assert len(msgs_p2.json()["items"]) == 1
        assert msgs_p2.json()["items"][0]["role"] == "assistant"

        # Tenant B isolation: Tenant A cannot read Tenant B's conversation (404 BOLA protection)
        cross_detail = await async_client.get(
            f"/api/v1/conversations/{c_b.id}",
            headers={"Authorization": f"Bearer {tok_a}"},
        )
        assert cross_detail.status_code == 404

        cross_msgs = await async_client.get(
            f"/api/v1/conversations/{c_b.id}/messages",
            headers={"Authorization": f"Bearer {tok_a}"},
        )
        assert cross_msgs.status_code == 404

        # Tenant B lists only its own 1 conversation
        res_b = await async_client.get(
            "/api/v1/conversations",
            headers={"Authorization": f"Bearer {tok_b}"},
        )
        assert res_b.status_code == 200
        assert res_b.json()["total"] == 1
        assert res_b.json()["items"][0]["id"] == str(c_b.id)
    finally:
        await _cleanup([biz_a, biz_b], [owner_a, owner_b])


@pytest.mark.asyncio
async def test_conversation_filter_and_service_validation_rejects_invalid_inputs(
    async_client: AsyncClient,
):
    """Verify strict query validation (422) and service-level business_id enforcement."""
    owner_id, token, biz_id = await _create_owner_business(async_client)
    try:
        for invalid_query in (
            "/api/v1/conversations?channel=sms",
            "/api/v1/conversations?language=fr",
            "/api/v1/conversations?language=roman_urdu",
            "/api/v1/conversations?language=invalid",
            "/api/v1/conversations?status=archived",
            "/api/v1/conversations?limit=101",
            "/api/v1/conversations?limit=0",
            "/api/v1/conversations?offset=-1",
            "/api/v1/conversations?sort=summary",
            "/api/v1/conversations?order=random",
            "/api/v1/conversations?date_from=2026-10-10T00:00:00Z&date_to=2026-10-01T00:00:00Z",
            f"/api/v1/conversations/{uuid.uuid4()}/messages?limit=101",
        ):
            res = await async_client.get(
                invalid_query,
                headers={"Authorization": f"Bearer {token}"},
            )
            assert res.status_code == 422, f"Expected 422 for {invalid_query}, got {res.status_code}"

        async with async_session_factory() as db:
            with pytest.raises(ConversationValidationError):
                await conversation_service.list_conversations(db, business_id=None)  # type: ignore[arg-type]

        # Confirm zero unexpected DB mutations occurred
        async with async_session_factory() as db:
            rows = (
                await db.execute(select(Conversation).where(Conversation.business_id == biz_id))
            ).scalars().all()
            assert rows == []
    finally:
        await _cleanup([biz_id], [owner_id])
