"""Tests for FastAPI Health Check and Root Endpoints."""

import pytest
from httpx import AsyncClient
from app.core.config import get_settings


@pytest.mark.asyncio
async def test_health_endpoint_basic(async_client: AsyncClient):
    """Verifies that GET /health returns 200 OK and expected structure."""
    response = await async_client.get("/health?full=false")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "healthy"
    assert data["app"] == "AgentDesk"
    assert data["version"] == "0.1.0"
    assert "environment" in data
    assert "timestamp" in data


@pytest.mark.asyncio
async def test_health_endpoint_api_prefix(async_client: AsyncClient):
    """Verifies that GET /api/v1/health is also reachable and returns 200."""
    response = await async_client.get("/api/v1/health?full=false")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "healthy"
    assert data["app"] == "AgentDesk"


@pytest.mark.asyncio
async def test_root_endpoint(async_client: AsyncClient):
    """Verifies that GET / returns service information."""
    response = await async_client.get("/")
    assert response.status_code == 200
    data = response.json()
    assert data["app"] == "AgentDesk"
    assert data["status"] == "online"
    assert data["health_url"] == "/health"


def test_settings_load():
    """Verifies settings object loads with expected defaults."""
    settings = get_settings()
    assert settings.APP_NAME == "AgentDesk"
    assert settings.API_V1_PREFIX == "/api/v1"
    assert isinstance(settings.CORS_ORIGINS, list)


@pytest.mark.asyncio
async def test_health_endpoint_full(async_client: AsyncClient):
    """Verifies that GET /health returns full database and redis status."""
    response = await async_client.get("/health?full=true")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "healthy"
    assert data["database"] is not None
    assert data["database"]["status"] == "healthy"
    assert "pgvector" in data["database"]
    assert data["redis"] is not None
    assert data["redis"]["status"] == "healthy"


@pytest.mark.asyncio
async def test_health_endpoint_full_sanitizes_infrastructure_errors(
    async_client: AsyncClient,
    monkeypatch,
):
    """Verify /health?full=true never leaks internal connection strings or raw errors."""
    import app.api.health as health_module
    import app.core.database as db_core
    import app.core.redis as redis_core

    class _FailingEngine:
        def connect(self):
            raise RuntimeError("postgresql://secret:pass@db.internal:5434/agentdesk failed")

    class _FailingRedisClient:
        async def ping(self):
            raise ConnectionError("redis://:secret@redis.internal:6379/0 refused")

    monkeypatch.setattr(db_core, "engine", _FailingEngine())
    monkeypatch.setattr(redis_core, "get_redis_client", lambda: _FailingRedisClient())

    response = await async_client.get("/health?full=true")
    assert response.status_code == 200
    data = response.json()
    assert data["database"] == {
        "status": "unhealthy",
        "error": "Database service unavailable.",
    }
    assert data["redis"] == {
        "status": "unhealthy",
        "error": "Redis service unavailable.",
    }
    raw_body = response.text.lower()
    assert "secret" not in raw_body
    assert "5434" not in raw_body
    assert "6379" not in raw_body
    assert "internal" not in raw_body
    assert health_module is not None

