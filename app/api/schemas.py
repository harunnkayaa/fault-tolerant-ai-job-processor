"""API-only response models and request helpers (shared models live in app.common.models)."""
from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel

from app.common.models import JobOut

IDEMPOTENCY_HEADER = "Idempotency-Key"
IDEMPOTENCY_KEY_MAX_LEN = 200


class InvalidIdempotencyKey(ValueError):
    """Raised when the Idempotency-Key header is missing or malformed (-> HTTP 400)."""


def validate_idempotency_key(raw: str | None) -> str:
    """Return the key if it is 1..200 printable characters, else raise InvalidIdempotencyKey.

    The key is used verbatim (no trimming) so that clients get exactly the key they sent back.
    """
    if raw is None:
        raise InvalidIdempotencyKey(f"missing {IDEMPOTENCY_HEADER} header")
    if not raw or not raw.strip():
        raise InvalidIdempotencyKey(f"{IDEMPOTENCY_HEADER} must not be empty")
    if len(raw) > IDEMPOTENCY_KEY_MAX_LEN:
        raise InvalidIdempotencyKey(
            f"{IDEMPOTENCY_HEADER} must be at most {IDEMPOTENCY_KEY_MAX_LEN} characters"
        )
    if not raw.isprintable():
        raise InvalidIdempotencyKey(f"{IDEMPOTENCY_HEADER} contains control characters")
    return raw


class JobList(BaseModel):
    items: list[JobOut]
    total: int


class AttemptOut(BaseModel):
    id: int
    job_id: UUID
    attempt: int
    worker_id: str
    outcome: str
    error: str | None = None
    latency_ms: int
    started_at: datetime
    finished_at: datetime


class StatsOut(BaseModel):
    jobs_by_status: dict[str, int]
    stream_length: int
    pending: int
    retry_scheduled: int
    dlq_length: int


class ErrorOut(BaseModel):
    detail: str
