"""Business logic of the API, independent of HTTP and of concrete storage (easy to unit-test)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

from app.common.logging import get_logger
from app.common.models import JobCreate, request_hash

from . import metrics

log = get_logger("api")

Row = dict[str, Any]


class JobStore(Protocol):
    async def insert_job(self, key: str, req_hash: str, body: JobCreate, max_attempts: int) -> Row | None: ...
    async def get_by_key(self, key: str) -> Row | None: ...
    async def mark_enqueued(self, job_id: UUID) -> None: ...
    async def get_job(self, job_id: UUID) -> Row | None: ...
    async def requeue_dead_lettered(self, job_id: UUID, enqueue) -> Row | None: ...


class JobQueue(Protocol):
    async def enqueue(self, job_id: str, reason: str = "new") -> str: ...


class IdempotencyConflict(Exception):
    """Same Idempotency-Key reused with a different request body (-> 409)."""


class JobNotFound(Exception):
    """(-> 404)"""


class QueueUnavailable(Exception):
    """Redis XADD failed while requeueing (-> 503); the DB change was rolled back."""


class InvalidStateTransition(Exception):
    """(-> 409)"""

    def __init__(self, status: str) -> None:
        super().__init__(f"job is '{status}', only 'dead_lettered' jobs can be requeued")
        self.status = status


@dataclass(frozen=True)
class CreateResult:
    row: Row
    created: bool  # True -> 201, False -> 200 (idempotent replay)


async def create_job(
    store: JobStore, queue: JobQueue, key: str, body: JobCreate, default_max_attempts: int
) -> CreateResult:
    """Idempotent job creation.

    Exactly one concurrent caller wins the INSERT (unique index on idempotency_key); only the
    winner XADDs, so N identical concurrent requests produce one row and one stream message.
    """
    req_hash = request_hash(body)
    max_attempts = body.max_attempts or default_max_attempts

    # Loop guards against the (theoretical) case where the conflicting row vanishes between
    # our INSERT and SELECT; in practice this runs once, at most twice.
    for _ in range(3):
        row = await store.insert_job(key, req_hash, body, max_attempts)
        if row is not None:
            await _enqueue_new(store, queue, row)
            metrics.JOBS_CREATED.inc()
            log.info("job_created", extra={"job_id": str(row["id"]), "task_type": body.task_type.value})
            return CreateResult(row=row, created=True)

        existing = await store.get_by_key(key)
        if existing is None:
            continue
        if existing["request_hash"] != req_hash:
            log.info("idempotency_conflict", extra={"job_id": str(existing["id"])})
            raise IdempotencyConflict(
                "Idempotency-Key was already used with a different request body"
            )
        metrics.JOBS_DEDUPLICATED.inc()
        log.info("job_deduplicated", extra={"job_id": str(existing["id"])})
        return CreateResult(row=existing, created=False)
    raise RuntimeError("could not insert or find job for idempotency key")


async def _enqueue_new(store: JobStore, queue: JobQueue, row: Row) -> None:
    job_id = str(row["id"])
    try:
        await queue.enqueue(job_id, "new")
    except Exception as exc:  # Redis down: the worker reconciler re-enqueues enqueued_at IS NULL rows
        log.warning("enqueue_failed", extra={"job_id": job_id, "error": repr(exc)})
        return
    try:
        await store.mark_enqueued(row["id"])
    except Exception as exc:  # message is in the stream; worst case the reconciler sends a duplicate
        log.warning("mark_enqueued_failed", extra={"job_id": job_id, "error": repr(exc)})


async def requeue_dead_letter(store: JobStore, queue: JobQueue, job_id: UUID) -> Row:
    async def enqueue() -> None:
        try:
            await queue.enqueue(str(job_id), "requeue")
        except Exception as exc:
            log.warning("requeue_enqueue_failed", extra={"job_id": str(job_id), "error": repr(exc)})
            raise QueueUnavailable("could not enqueue job; nothing was changed") from exc

    row = await store.requeue_dead_lettered(job_id, enqueue)
    if row is not None:
        log.info("job_requeued", extra={"job_id": str(job_id)})
        return row
    current = await store.get_job(job_id)
    if current is None:
        raise JobNotFound(str(job_id))
    raise InvalidStateTransition(current["status"])
