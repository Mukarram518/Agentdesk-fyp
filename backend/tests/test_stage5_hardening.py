"""Tests for Phase 16 Stage 5 — Dependency Pinning, Hardening & Audit Closure."""

from pathlib import Path
import re
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

from httpx import AsyncClient
from pydantic import SecretStr
import pytest

from app.core.config import get_settings
from app.core.database import async_session_factory, enforce_test_database_isolation
from app.models.business import Business
from app.models.message import MessageRole
from app.models.user import User
from app.models.business_member import BusinessMember, MemberRole
from app.providers.messaging.base import MessagingProviderError
from app.repositories.conversation_repository import conversation_repository
from app.repositories.message_repository import message_repository
from app.repositories.whatsapp_integration_repository import whatsapp_integration_repository
from app.schemas.whatsapp_integration import WhatsAppConnectRequest
from app.services.whatsapp_integration_service import (
    WhatsAppIntegrationError,
    whatsapp_integration_service,
)


REPO_ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# 1. Dependency Manifests & Docker Configuration Hardening
# ---------------------------------------------------------------------------


def test_backend_requirements_pinned_and_dev_separated():
    """Verify requirements.txt pins exact versions, includes python-multipart, and excludes dev tools."""
    req_lines = [
        line.strip()
        for line in (REPO_ROOT / "backend" / "requirements.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    dev_lines = [
        line.strip()
        for line in (REPO_ROOT / "backend" / "requirements-dev.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]

    pkg_names = set()
    for line in req_lines:
        assert "==" in line, f"Expected exact == pin in requirements.txt: {line}"
        assert ">=" not in line and "~=" not in line and "<" not in line
        pkg_name = line.split("==", 1)[0].split("[", 1)[0].lower()
        pkg_names.add(pkg_name)

    assert "python-multipart" in pkg_names
    assert "pyjwt" in pkg_names
    assert "pytest" not in pkg_names
    assert "pytest-asyncio" not in pkg_names
    assert "ruff" not in pkg_names

    assert "-r requirements.txt" in dev_lines
    dev_pkgs = {line.split("==", 1)[0].lower() for line in dev_lines if "==" in line}
    assert {"pytest", "pytest-asyncio", "ruff"}.issubset(dev_pkgs)


def test_docker_compose_binds_loopback_and_disables_privilege_escalation():
    """Verify docker-compose.yml binds DB/Redis ports to 127.0.0.1 with no-new-privileges."""
    compose_text = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert '"127.0.0.1:${POSTGRES_PORT:-5434}:5432"' in compose_text
    assert '"127.0.0.1:${REDIS_PORT:-6379}:6379"' in compose_text
    assert re.search(r"-\s+no-new-privileges:true", compose_text) is not None


# ---------------------------------------------------------------------------
# 2. Health Probe Minimization & MessageRepository Tenant Scoping
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_health_defaults_to_lightweight_non_full_mode(async_client: AsyncClient):
    """Default GET /health omits database/redis details unless ?full=true is explicitly passed."""
    basic_res = await async_client.get("/health")
    assert basic_res.status_code == 200
    basic_data = basic_res.json()
    assert basic_data["status"] == "healthy"
    assert basic_data["database"] is None
    assert basic_data["redis"] is None

    full_res = await async_client.get("/health?full=true")
    assert full_res.status_code == 200
    full_data = full_res.json()
    assert full_data["database"] is not None
    assert full_data["redis"] is not None


@pytest.mark.asyncio
async def test_message_repository_get_reply_enforces_business_scope():
    """MessageRepository.get_reply_by_user_message_id rejects cross-tenant business_id lookups."""
    enforce_test_database_isolation(get_settings().async_database_url)

    async with async_session_factory() as db:
        biz_a = Business(name="MsgRepo A", slug=f"msga-{uuid.uuid4().hex[:8]}", is_active=True)
        biz_b = Business(name="MsgRepo B", slug=f"msgb-{uuid.uuid4().hex[:8]}", is_active=True)
        db.add_all([biz_a, biz_b])
        await db.commit()
        await db.refresh(biz_a)
        await db.refresh(biz_b)
        biz_a_id = biz_a.id
        biz_b_id = biz_b.id

        try:
            conv_a = await conversation_repository.create_conversation(
                db=db, business_id=biz_a_id, channel="web"
            )
            user_msg = await message_repository.create_message(
                db=db,
                conversation_id=conv_a.id,
                business_id=biz_a_id,
                role=MessageRole.USER.value,
                content="Hello",
            )
            reply_msg = await message_repository.create_message(
                db=db,
                conversation_id=conv_a.id,
                business_id=biz_a_id,
                role=MessageRole.ASSISTANT.value,
                content="Hi there!",
                reply_to_id=user_msg.id,
            )
            await db.commit()

            same_tenant = await message_repository.get_reply_by_user_message_id(
                db, user_message_id=user_msg.id, business_id=biz_a_id
            )
            assert same_tenant is not None
            assert same_tenant.id == reply_msg.id

            cross_tenant = await message_repository.get_reply_by_user_message_id(
                db, user_message_id=user_msg.id, business_id=biz_b_id
            )
            assert cross_tenant is None
        finally:
            await db.rollback()
            for bid in (biz_a_id, biz_b_id):
                row = await db.get(Business, bid)
                if row is not None:
                    await db.delete(row)
            await db.commit()


# ---------------------------------------------------------------------------
# 3. WhatsApp phone_number_id Cross-Tenant Oracle Prevention
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_whatsapp_connect_validates_credentials_before_cross_tenant_conflict_oracle(monkeypatch):
    """Invalid Meta credentials fail with validation error (not 409 conflict) when targeting another tenant's ID."""
    enforce_test_database_isolation(get_settings().async_database_url)
    settings = get_settings()
    if not settings.ENCRYPTION_KEY:
        monkeypatch.setattr(settings, "ENCRYPTION_KEY", SecretStr("a" * 64))

    async with async_session_factory() as db:
        user_a = User(email=f"wa_ora_a_{uuid.uuid4().hex[:8]}@example.com", password_hash="x", is_active=True)
        user_b = User(email=f"wa_ora_b_{uuid.uuid4().hex[:8]}@example.com", password_hash="x", is_active=True)
        biz_a = Business(name="WA Oracle A", slug=f"waoa-{uuid.uuid4().hex[:8]}", is_active=True)
        biz_b = Business(name="WA Oracle B", slug=f"waob-{uuid.uuid4().hex[:8]}", is_active=True)
        db.add_all([user_a, user_b, biz_a, biz_b])
        await db.commit()
        await db.refresh(user_a)
        await db.refresh(user_b)
        await db.refresh(biz_a)
        await db.refresh(biz_b)
        user_a_id = user_a.id
        user_b_id = user_b.id
        biz_a_id = biz_a.id
        biz_b_id = biz_b.id

        db.add_all([
            BusinessMember(business_id=biz_a_id, user_id=user_a_id, role=MemberRole.OWNER.value),
            BusinessMember(business_id=biz_b_id, user_id=user_b_id, role=MemberRole.OWNER.value),
        ])
        await db.commit()

        try:
            shared_phone = f"pn_oracle_{uuid.uuid4().hex[:10]}"
            await whatsapp_integration_repository.upsert_for_business(
                db,
                business_id=biz_a_id,
                phone_number_id=shared_phone,
                access_token="EAAG_valid_owner_token_123456",
                is_enabled=True,
            )
            await db.commit()

            mock_provider = MagicMock()
            mock_provider.provider_name = "meta"
            mock_provider.validate_credentials = AsyncMock(
                side_effect=MessagingProviderError(
                    "WhatsApp access token is invalid or expired.",
                    status_code=400,
                    error_code="invalid_credentials",
                )
            )
            payload = WhatsAppConnectRequest(
                phone_number_id=shared_phone,
                access_token="bogus_attacker_token_12345",
            )
            with patch.object(
                whatsapp_integration_service,
                "_resolve_provider",
                return_value=mock_provider,
            ):
                with pytest.raises(WhatsAppIntegrationError) as exc_info:
                    await whatsapp_integration_service.connect(
                        db,
                        business_id=biz_b_id,
                        payload=payload,
                    )
            assert exc_info.value.status_code == 400
            assert exc_info.value.error_code == "invalid_credentials"
            mock_provider.validate_credentials.assert_awaited_once()
        finally:
            await db.rollback()
            for obj_cls, oid in ((Business, biz_a_id), (Business, biz_b_id), (User, user_a_id), (User, user_b_id)):
                obj = await db.get(obj_cls, oid)
                if obj is not None:
                    await db.delete(obj)
            await db.commit()
