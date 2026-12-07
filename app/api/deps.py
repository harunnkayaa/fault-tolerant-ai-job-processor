"""FastAPI dependencies. Resources live on ``app.state`` so tests can swap in fakes."""
from __future__ import annotations

from fastapi import Request

from app.common.config import Settings

from .queue import RedisJobQueue
from .store import PgJobStore


def get_store(request: Request) -> PgJobStore:
    return request.app.state.store


def get_queue(request: Request) -> RedisJobQueue:
    return request.app.state.queue


def get_settings(request: Request) -> Settings:
    return request.app.state.settings
