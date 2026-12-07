"""In-memory fakes of the API's store and queue (no Postgres/Redis needed).

Not a test module itself (no test_ functions); imported by the other test_api_* modules.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from uuid import UUID, uuid4

from app.common.models import JobStatus


def now() -> datetime:
    return datetime.now(timezone.utc)


class FakeStore:
    """Mimics PgJobStore. The asyncio.Lock + yield points emulate a unique index under concurrency."""

    def __init__(self) -> None:
        self.jobs: dict[UUID, dict] = {}
        self.attempts: list[dict] = []
        self._lock = asyncio.Lock()
        self.fail_ping = False

    async def insert_job(self, key, req_hash, body, max_attempts):
        await asyncio.sleep(0)  # let concurrent callers interleave
        async with self._lock:
            if any(j["idempotency_key"] == key for j in self.jobs.values()):
                return None
            ts = now()
            row = {
                "id": uuid4(), "idempotency_key": key, "request_hash": req_hash,
                "task_type": body.task_type.value, "document": body.document, "status": "queued",
                "attempts": 0, "max_attempts": max_attempts, "result": None, "last_error": None,
                "worker_id": None, "created_at": ts, "updated_at": ts, "enqueued_at": None,
                "started_at": None, "finished_at": None,
            }
            self.jobs[row["id"]] = row
            return dict(row)

    async def get_by_key(self, key):
        await asyncio.sleep(0)
        for j in self.jobs.values():
            if j["idempotency_key"] == key:
                return dict(j)
        return None

    async def get_job(self, job_id):
        j = self.jobs.get(job_id)
        return dict(j) if j else None

    async def mark_enqueued(self, job_id):
        if self.jobs[job_id]["enqueued_at"] is None:
            self.jobs[job_id]["enqueued_at"] = now()

    async def list_jobs(self, status, limit, offset):
        rows = [j for j in self.jobs.values() if status is None or j["status"] == status.value]
        rows.sort(key=lambda j: j["created_at"], reverse=True)
        return [dict(r) for r in rows[offset: offset + limit]], len(rows)

    async def list_attempts(self, job_id):
        return [a for a in self.attempts if a["job_id"] == job_id]

    async def counts_by_status(self):
        counts = {s.value: 0 for s in JobStatus}
        for j in self.jobs.values():
            counts[j["status"]] += 1
        return counts

    async def requeue_dead_lettered(self, job_id, enqueue):
        j = self.jobs.get(job_id)
        if j is None or j["status"] != "dead_lettered":
            return None
        snapshot = dict(j)
        j.update(status="queued", attempts=0, last_error=None, finished_at=None, enqueued_at=now())
        try:
            await enqueue()
        except Exception:
            j.clear()
            j.update(snapshot)  # rollback
            raise
        return dict(j)

    async def ping(self):
        if self.fail_ping:
            raise ConnectionError("pg down")


class FakeQueue:
    def __init__(self) -> None:
        self.messages: list[dict[str, str]] = []
        self.fail = False

    async def enqueue(self, job_id, reason="new"):
        if self.fail:
            raise ConnectionError("redis down")
        self.messages.append({"job_id": job_id, "reason": reason})
        return f"{len(self.messages)}-0"

    async def stats(self):
        return {"stream_length": len(self.messages), "pending": 1, "retry_scheduled": 2, "dlq_length": 3}

    async def ping(self):
        if self.fail:
            raise ConnectionError("redis down")
