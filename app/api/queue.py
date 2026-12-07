"""Redis Streams access for the API (enqueue + queue statistics)."""
from __future__ import annotations

from redis.asyncio import Redis
from redis.exceptions import ResponseError

from app.common.streams import (
    CONSUMER_GROUP,
    DLQ_STREAM,
    JOB_STREAM,
    RETRY_ZSET,
    STREAM_MAXLEN,
    JobMessage,
)


class RedisJobQueue:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def enqueue(self, job_id: str, reason: str = "new") -> str:
        msg_id = await self._redis.xadd(
            JOB_STREAM, JobMessage(job_id, reason).to_fields(), maxlen=STREAM_MAXLEN, approximate=True
        )
        return msg_id.decode() if isinstance(msg_id, bytes) else msg_id

    async def stats(self) -> dict[str, int]:
        async with self._redis.pipeline(transaction=False) as pipe:
            pipe.xlen(JOB_STREAM)
            pipe.zcard(RETRY_ZSET)
            pipe.xlen(DLQ_STREAM)
            stream_length, retry_scheduled, dlq_length = await pipe.execute()
        try:
            summary = await self._redis.xpending(JOB_STREAM, CONSUMER_GROUP)
            pending = int(summary.get("pending", 0) or 0)
        except ResponseError:  # NOGROUP: stream/group not created yet
            pending = 0
        return {
            "stream_length": int(stream_length),
            "pending": pending,
            "retry_scheduled": int(retry_scheduled),
            "dlq_length": int(dlq_length),
        }

    async def ping(self) -> None:
        await self._redis.ping()
