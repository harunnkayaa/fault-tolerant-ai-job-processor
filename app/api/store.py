"""Postgres access for the API. All SQL used by the API lives here."""
from __future__ import annotations

from typing import Any, Awaitable, Callable
from uuid import UUID, uuid4

from psycopg_pool import AsyncConnectionPool

from app.common.models import JobCreate, JobStatus

Row = dict[str, Any]

_INSERT_JOB = """
INSERT INTO jobs (id, idempotency_key, request_hash, task_type, document, status, max_attempts)
VALUES (%(id)s, %(key)s, %(hash)s, %(task_type)s, %(document)s, 'queued', %(max_attempts)s)
ON CONFLICT (idempotency_key) DO NOTHING
RETURNING *
"""

_REQUEUE = """
UPDATE jobs
   SET status = 'queued', attempts = 0, last_error = NULL, finished_at = NULL,
       enqueued_at = now(), updated_at = now()
 WHERE id = %s AND status = 'dead_lettered'
RETURNING *
"""


class PgJobStore:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def insert_job(self, key: str, req_hash: str, body: JobCreate, max_attempts: int) -> Row | None:
        """Insert a new queued job. Returns the row, or None if the idempotency key already exists."""
        params = {
            "id": uuid4(),
            "key": key,
            "hash": req_hash,
            "task_type": body.task_type.value,
            "document": body.document,
            "max_attempts": max_attempts,
        }
        async with self._pool.connection() as conn:
            cur = await conn.execute(_INSERT_JOB, params)
            return await cur.fetchone()

    async def get_by_key(self, key: str) -> Row | None:
        async with self._pool.connection() as conn:
            cur = await conn.execute("SELECT * FROM jobs WHERE idempotency_key = %s", (key,))
            return await cur.fetchone()

    async def get_job(self, job_id: UUID) -> Row | None:
        async with self._pool.connection() as conn:
            cur = await conn.execute("SELECT * FROM jobs WHERE id = %s", (job_id,))
            return await cur.fetchone()

    async def mark_enqueued(self, job_id: UUID) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                "UPDATE jobs SET enqueued_at = now() WHERE id = %s AND enqueued_at IS NULL", (job_id,)
            )

    async def list_jobs(self, status: JobStatus | None, limit: int, offset: int) -> tuple[list[Row], int]:
        where, args = ("WHERE status = %s", [status.value]) if status else ("", [])
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                f"SELECT * FROM jobs {where} ORDER BY created_at DESC, id LIMIT %s OFFSET %s",
                [*args, limit, offset],
            )
            rows = await cur.fetchall()
            cur = await conn.execute(f"SELECT count(*) AS n FROM jobs {where}", args)
            total = (await cur.fetchone())["n"]
        return rows, total

    async def list_attempts(self, job_id: UUID) -> list[Row]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "SELECT * FROM job_attempts WHERE job_id = %s ORDER BY started_at, id", (job_id,)
            )
            return await cur.fetchall()

    async def counts_by_status(self) -> dict[str, int]:
        async with self._pool.connection() as conn:
            cur = await conn.execute("SELECT status, count(*) AS n FROM jobs GROUP BY status")
            rows = await cur.fetchall()
        counts = {s.value: 0 for s in JobStatus}
        counts.update({r["status"]: r["n"] for r in rows})
        return counts

    async def requeue_dead_lettered(
        self, job_id: UUID, enqueue: Callable[[], Awaitable[None]]
    ) -> Row | None:
        """Atomically move a dead-lettered job back to 'queued' and enqueue it.

        The UPDATE and the XADD (``enqueue``) share one transaction: if XADD fails the UPDATE
        rolls back and the job stays dead-lettered. A worker that reads the message before
        COMMIT blocks on the row lock in its own UPDATE and then sees status='queued'.
        Returns the updated row, or None if the job is not dead-lettered (or does not exist).
        """
        async with self._pool.connection() as conn:
            async with conn.transaction():
                cur = await conn.execute(_REQUEUE, (job_id,))
                row = await cur.fetchone()
                if row is None:
                    return None
                await enqueue()
                return row

    async def ping(self) -> None:
        async with self._pool.connection() as conn:
            await conn.execute("SELECT 1")
