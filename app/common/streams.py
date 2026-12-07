"""Redis Streams names and the wire format of a queue message.

A stream message carries ONLY the job id (+ the reason it was enqueued).
Postgres is the source of truth for job state; Redis is the delivery mechanism.
"""
from __future__ import annotations

from dataclasses import dataclass

JOB_STREAM = "jobs:stream"          # main work queue (consumer group below)
CONSUMER_GROUP = "workers"
DLQ_STREAM = "jobs:dlq"             # dead letter stream (no consumer group needed)
RETRY_ZSET = "jobs:retry"           # delayed retries: member=job_id, score=due epoch ms
STREAM_MAXLEN = 100_000             # approximate trimming for XADD


@dataclass(frozen=True)
class JobMessage:
    job_id: str
    reason: str = "new"  # one of: new | retry | reconcile | requeue

    def to_fields(self) -> dict[str, str]:
        return {"job_id": self.job_id, "reason": self.reason}

    @classmethod
    def from_fields(cls, fields: dict) -> "JobMessage":
        def s(v):  # redis-py returns bytes unless decode_responses=True
            return v.decode() if isinstance(v, bytes) else v

        f = {s(k): s(v) for k, v in fields.items()}
        return cls(job_id=f["job_id"], reason=f.get("reason", "new"))


@dataclass(frozen=True)
class DeadLetter:
    job_id: str
    error: str
    attempts: int
    worker_id: str

    def to_fields(self) -> dict[str, str]:
        return {
            "job_id": self.job_id,
            "error": self.error[:2000],
            "attempts": str(self.attempts),
            "worker_id": self.worker_id,
        }


async def ensure_group(redis) -> None:
    """Create the consumer group (and the stream) if missing. Safe to call concurrently."""
    try:
        await redis.xgroup_create(JOB_STREAM, CONSUMER_GROUP, id="0", mkstream=True)
    except Exception as exc:  # redis.exceptions.ResponseError: BUSYGROUP
        if "BUSYGROUP" not in str(exc):
            raise
