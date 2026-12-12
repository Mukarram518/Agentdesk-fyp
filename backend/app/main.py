"""AgentDesk FastAPI Application Entrypoint."""

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncGenerator
from fastapi import FastAPI
from app.api.health import router as health_router
from app.api.v1.router import api_v1_router
from app.api.v1.voice import ws_router as voice_ws_router
from app.core.config import get_settings
from app.core.cors import RouteScopedCORSMiddleware
from app.core.database import close_database
from app.core.redis import close_redis
from app.core.arq import close_arq_pool, create_arq_pool
from app.core.logging import logger

settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Lifespan event handler for startup and shutdown procedures."""
    logger.info(f"Starting {settings.APP_NAME} backend in {settings.ENVIRONMENT} mode...")

    # Initialize ARQ Redis connection pool for background job enqueueing
    try:
        app.state.arq_pool = await create_arq_pool()
        logger.info("ARQ Redis connection pool initialized.")
    except Exception as exc:
        logger.warning(f"Could not initialize ARQ Redis pool on startup: {exc}. Background jobs disabled.")
        app.state.arq_pool = None

    # Warm up local embedding model during startup in non-testing environments
    if settings.ENVIRONMENT != "testing":
        try:
            from app.providers.embeddings import get_embedding_provider
            provider = get_embedding_provider()
            if hasattr(provider, "_get_model_async"):
                await provider._get_model_async()
            elif hasattr(provider, "_get_model"):
                await asyncio.to_thread(provider._get_model)
            logger.info("Local embedding model warmed up.")
        except Exception as exc:
            logger.warning(f"Could not warm up embedding model on startup: {exc}")

    yield

    logger.info(f"Shutting down {settings.APP_NAME} backend...")
    # Release ARQ pool
    arq_pool = getattr(app.state, "arq_pool", None)
    if arq_pool:
        await close_arq_pool(arq_pool)
        logger.info("ARQ Redis pool closed.")

    await close_database()
    await close_redis()
    logger.info("Resources released successfully.")


app = FastAPI(
    title=f"{settings.APP_NAME} API",
    description="Multi-Agent AI Platform for Small Businesses — Backend API",
    version="0.1.0",
    docs_url="/docs" if settings.DEBUG else None,
    redoc_url="/redoc" if settings.DEBUG else None,
    openapi_url=f"{settings.API_V1_PREFIX}/openapi.json" if settings.DEBUG else None,
    lifespan=lifespan,
)

# Route-scoped CORS Middleware (strict credentialed dashboard origins vs non-credentialed widget routes)
app.add_middleware(RouteScopedCORSMiddleware)

# Root level health router (/health) for infrastructure & platform probes
app.include_router(health_router)

# Versioned API routes (/api/v1/...)
app.include_router(api_v1_router, prefix=settings.API_V1_PREFIX)

# Voice WebSocket gateway (/ws/v1/voice)
app.include_router(voice_ws_router)



@app.get("/", tags=["Root"])
async def root():
    """Root endpoint providing service metadata."""
    return {
        "app": settings.APP_NAME,
        "description": "Multi-Agent AI Platform for Small Businesses",
        "version": "0.1.0",
        "status": "online",
        "docs_url": "/docs" if settings.DEBUG else None,
        "health_url": "/health",
    }
