"""Pydantic models + helpers shared by API and worker."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from enum import Enum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field


class TaskType(str, Enum):
    classify = "classify"
    summarize = "summarize"
    analyze = "analyze"


class JobStatus(str, Enum):
    queued = "queued"
    processing = "processing"
    retrying = "retrying"
    succeeded = "succeeded"
    dead_lettered = "dead_lettered"


TERMINAL_STATUSES = {JobStatus.succeeded, JobStatus.dead_lettered}


class JobCreate(BaseModel):
    """Body of POST /jobs. The Idempotency-Key travels in the HTTP header, not here."""

    task_type: TaskType
    document: str = Field(min_length=1, max_length=50_000)
    max_attempts: int | None = Field(default=None, ge=1, le=10)


class JobOut(BaseModel):
    id: UUID
    idempotency_key: str
    task_type: TaskType
    status: JobStatus
    attempts: int
    max_attempts: int
    result: dict[str, Any] | None = None
    last_error: str | None = None
    worker_id: str | None = None
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


def request_hash(body: JobCreate) -> str:
    """Canonical hash of a request body: same key + different body => 409 Conflict."""
    canonical = json.dumps(body.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()
