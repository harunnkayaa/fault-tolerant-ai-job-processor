"""HTTP routes (CONTRACT.md §3)."""
from __future__ import annotations

import asyncio
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app.common.config import Settings
from app.common.logging import get_logger
from app.common.models import JobCreate, JobOut, JobStatus

from . import service
from .deps import get_queue, get_settings, get_store
from .queue import RedisJobQueue
from .schemas import (
    IDEMPOTENCY_HEADER,
    AttemptOut,
    ErrorOut,
    InvalidIdempotencyKey,
    JobList,
    StatsOut,
    validate_idempotency_key,
)
from .store import PgJobStore

log = get_logger("api")
router = APIRouter()

Store = Annotated[PgJobStore, Depends(get_store)]
Queue = Annotated[RedisJobQueue, Depends(get_queue)]
Config = Annotated[Settings, Depends(get_settings)]


@router.post(
    "/jobs",
    response_model=JobOut,
    status_code=status.HTTP_201_CREATED,
    responses={
        200: {"model": JobOut, "description": "Idempotent replay: existing job, not re-enqueued"},
        400: {"model": ErrorOut, "description": "Missing/invalid Idempotency-Key header"},
        409: {"model": ErrorOut, "description": "Idempotency-Key reused with a different body"},
    },
)
async def create_job(
    body: JobCreate,
    response: Response,
    store: Store,
    queue: Queue,
    settings: Config,
    idempotency_key: Annotated[str | None, Header(alias=IDEMPOTENCY_HEADER)] = None,
) -> JobOut:
    try:
        key = validate_idempotency_key(idempotency_key)
    except InvalidIdempotencyKey as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    try:
        result = await service.create_job(store, queue, key, body, settings.default_max_attempts)
    except service.IdempotencyConflict as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    if not result.created:
        response.status_code = status.HTTP_200_OK
    return JobOut.model_validate(result.row)


@router.get("/jobs", response_model=JobList)
async def list_jobs(
    store: Store,
    status_filter: Annotated[JobStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> JobList:
    rows, total = await store.list_jobs(status_filter, limit, offset)
    return JobList(items=[JobOut.model_validate(r) for r in rows], total=total)


@router.get("/jobs/{job_id}", response_model=JobOut, responses={404: {"model": ErrorOut}})
async def get_job(job_id: UUID, store: Store) -> JobOut:
    row = await store.get_job(job_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "job not found")
    return JobOut.model_validate(row)


@router.get(
    "/jobs/{job_id}/attempts", response_model=list[AttemptOut], responses={404: {"model": ErrorOut}}
)
async def list_attempts(job_id: UUID, store: Store) -> list[AttemptOut]:
    if await store.get_job(job_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "job not found")
    return [AttemptOut.model_validate(r) for r in await store.list_attempts(job_id)]


@router.get("/stats", response_model=StatsOut)
async def stats(store: Store, queue: Queue) -> StatsOut:
    counts, qstats = await asyncio.gather(store.counts_by_status(), queue.stats())
    return StatsOut(jobs_by_status=counts, **qstats)


@router.post(
    "/dlq/{job_id}/requeue",
    response_model=JobOut,
    responses={
        404: {"model": ErrorOut},
        409: {"model": ErrorOut, "description": "Job is not dead_lettered"},
        503: {"model": ErrorOut, "description": "Redis unavailable; nothing changed"},
    },
)
async def requeue(job_id: UUID, store: Store, queue: Queue) -> JobOut:
    try:
        row = await service.requeue_dead_letter(store, queue, job_id)
    except service.JobNotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "job not found") from exc
    except service.InvalidStateTransition as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except service.QueueUnavailable as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    return JobOut.model_validate(row)


@router.get("/healthz")
async def healthz(store: Store, queue: Queue) -> JSONResponse:
    async def check(coro) -> str:
        try:
            await asyncio.wait_for(coro, timeout=2.0)
            return "ok"
        except Exception as exc:
            log.warning("healthcheck_failed", extra={"error": repr(exc)})
            return f"error: {type(exc).__name__}"

    pg, rd = await asyncio.gather(check(store.ping()), check(queue.ping()))
    healthy = pg == "ok" and rd == "ok"
    return JSONResponse(
        {"status": "ok" if healthy else "degraded", "postgres": pg, "redis": rd},
        status_code=200 if healthy else 503,
    )


@router.get("/metrics", include_in_schema=False)
async def metrics_endpoint() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
