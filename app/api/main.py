"""FastAPI application: ``uvicorn app.api.main:app``."""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator

import redis.asyncio as aioredis
from fastapi import FastAPI

from app.common import streams
from app.common.config import Settings, get_settings
from app.common.db import create_pool, init_schema
from app.common.logging import get_logger

from .metrics import LatencyMiddleware
from .queue import RedisJobQueue
from .routes import router
from .store import PgJobStore

log = get_logger("api")

DB_POOL_MIN = 2
DB_POOL_MAX = 20


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    pool = await create_pool(settings.database_url, min_size=DB_POOL_MIN, max_size=DB_POOL_MAX)
    redis = aioredis.from_url(settings.redis_url, decode_responses=True)
    try:
        await init_schema(pool)
        await streams.ensure_group(redis)
        app.state.store = PgJobStore(pool)
        app.state.queue = RedisJobQueue(redis)
        log.info("api_started")
        yield
    finally:
        await redis.aclose()
        await pool.close()
        log.info("api_stopped")


def create_app(settings: Settings | None = None, *, manage_resources: bool = True) -> FastAPI:
    """Build the app. With ``manage_resources=False`` no DB/Redis connections are opened and the
    caller must set ``app.state.store`` / ``app.state.queue`` (used by unit tests)."""
    application = FastAPI(
        title="Fault-Tolerant AI Job Processor",
        version="1.0.0",
        lifespan=lifespan if manage_resources else None,
    )
    application.state.settings = settings or get_settings()
    application.add_middleware(LatencyMiddleware)
    application.include_router(router)
    return application


app = create_app()
