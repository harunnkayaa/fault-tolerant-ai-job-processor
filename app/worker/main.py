"""Worker process (CONTRACT.md §4). Run: python -m app.worker.main

Loops (all in one asyncio process):
  * consumer      XREADGROUP -> bounded-concurrency job tasks
  * retry         due members of jobs:retry -> XADD reason=retry (atomic Lua: ZREM winner XADDs)
  * autoclaim     XAUTOCLAIM idle pending messages of crashed consumers -> normal processing
  * reconciler    queued jobs never XADDed (API crash between INSERT and XADD) -> XADD reason=reconcile

Ordering rule: Postgres state change first, Redis side effect, XACK last. A crash anywhere
before XACK leaves the message in the PEL, so XAUTOCLAIM redelivers it (at-least-once).
"""
from __future__ import annotations

import asyncio
import logging
import random
import signal
import time
import uuid
from datetime import datetime, timezone
from typing import Any

import redis.asyncio as aioredis
from prometheus_client import start_http_server
from psycopg.types.json import Jsonb
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import ResponseError
from redis.exceptions import TimeoutError as RedisTimeoutError

from app.common import db
from app.common.config import Settings, get_settings
from app.common.logging import get_logger
from app.common.streams import (
    CONSUMER_GROUP,
    DLQ_STREAM,
    JOB_STREAM,
    RETRY_ZSET,
    STREAM_MAXLEN,
    DeadLetter,
    JobMessage,
    ensure_group,
)
from app.llm import LLMClient, create_llm_client
from app.worker import metrics as m
from app.worker.policy import (
    OUTCOME_PERMANENT,
    OUTCOME_SUCCEEDED,
    Action,
    AttemptResult,
    backoff_ms,
    budget_exhausted_before_call,
    classify_error,
    decide,
    lost_retry_ids,
    stuck_retry_threshold_ms,
)

log = get_logger("worker")
logging.getLogger("httpx").setLevel(logging.WARNING)  # one INFO line per request is noise

READ_BLOCK_MS = 2000
RETRY_POLL_S = 0.25
RETRY_BATCH = 100
RECONCILE_BATCH = 100
DRAIN_TIMEOUT_S = 30.0

START_ATTEMPT_SQL = """
UPDATE jobs
   SET status = 'processing',
       attempts = attempts + 1,
       worker_id = %(w)s,
       started_at = COALESCE(started_at, now()),
       updated_at = now()
 WHERE id = %(id)s AND status IN ('queued', 'retrying', 'processing')
RETURNING attempts, max_attempts, task_type, document
"""

SUCCEED_SQL = """
UPDATE jobs
   SET status = 'succeeded', result = %(r)s, last_error = NULL, worker_id = %(w)s,
       finished_at = now(), updated_at = now()
 WHERE id = %(id)s AND status <> 'succeeded'
RETURNING EXTRACT(EPOCH FROM (finished_at - created_at))::float8 AS e2e_s
"""

RETRYING_SQL = """
UPDATE jobs
   SET status = 'retrying', last_error = %(e)s, worker_id = %(w)s, updated_at = now()
 WHERE id = %(id)s AND status NOT IN ('succeeded', 'dead_lettered')
RETURNING id
"""

DEAD_LETTER_SQL = """
UPDATE jobs
   SET status = 'dead_lettered', last_error = %(e)s, worker_id = %(w)s,
       finished_at = now(), updated_at = now()
 WHERE id = %(id)s AND status NOT IN ('succeeded', 'dead_lettered')
RETURNING EXTRACT(EPOCH FROM (finished_at - created_at))::float8 AS e2e_s
"""

INSERT_ATTEMPT_SQL = """
INSERT INTO job_attempts (job_id, attempt, worker_id, outcome, error, latency_ms, started_at)
VALUES (%(id)s, %(a)s, %(w)s, %(o)s, %(e)s, %(l)s, %(s)s)
"""

RECONCILE_SELECT_SQL = """
SELECT id FROM jobs
 WHERE status = 'queued' AND enqueued_at IS NULL
   AND created_at < now() - make_interval(secs => %(after)s)
 ORDER BY created_at
 LIMIT %(n)s
 FOR UPDATE SKIP LOCKED
"""

# v1.1: 'retrying' jobs whose jobs:retry member was lost (e.g. Redis data loss).
RECONCILE_RETRYING_SQL = """
SELECT id FROM jobs
 WHERE status = 'retrying'
   AND updated_at < now() - make_interval(secs => %(after_s)s)
 ORDER BY updated_at
 LIMIT %(n)s
 FOR UPDATE SKIP LOCKED
"""

# Atomic "ZRANGEBYSCORE + ZREM race-winner -> XADD": done in one Lua script so a crash can
# never remove a member from jobs:retry without also putting it back on the stream.
PROMOTE_RETRIES_LUA = """
local due = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', ARGV[1], 'LIMIT', 0, tonumber(ARGV[2]))
local moved = 0
for _, id in ipairs(due) do
  if redis.call('ZREM', KEYS[1], id) == 1 then
    redis.call('XADD', KEYS[2], 'MAXLEN', '~', ARGV[3], '*', 'job_id', id, 'reason', 'retry')
    moved = moved + 1
  end
end
return moved
"""


def _now_ms() -> int:
    return int(time.time() * 1000)


class Worker:
    def __init__(self, settings: Settings, redis: aioredis.Redis, pool: Any, llm: LLMClient):
        self.s = settings
        self.redis = redis
        self.pool = pool
        self.llm = llm
        self.wid = settings.worker_id
        self.concurrency = max(1, settings.worker_concurrency)
        self._sem = asyncio.Semaphore(self.concurrency)
        self._stop = asyncio.Event()
        self._inflight: set[asyncio.Task] = set()
        self._inflight_ids: set[str] = set()
        self._rng = random.Random()
        self._promote = redis.register_script(PROMOTE_RETRIES_LUA)

    # ------------------------------------------------------------------ lifecycle
    def request_stop(self) -> None:
        if not self._stop.is_set():
            log.info("shutdown_requested", extra={"worker_id": self.wid, "inflight": len(self._inflight)})
            self._stop.set()

    async def run(self) -> None:
        log.info("worker_started", extra={"worker_id": self.wid, "concurrency": self.concurrency})
        background = [
            asyncio.create_task(self._loop("retry_scheduler", self._promote_due_retries, RETRY_POLL_S)),
            asyncio.create_task(
                self._loop("autoclaim", self._autoclaim_once, max(0.5, min(self.s.claim_idle_ms / 2000, 5.0)))
            ),
            asyncio.create_task(
                self._loop("reconciler", self._reconcile_once, max(1.0, self.s.reconcile_after_s / 2))
            ),
        ]
        try:
            await self._consume_loop()
        finally:
            for t in background:
                t.cancel()
            await asyncio.gather(*background, return_exceptions=True)
            await self._drain()
        log.info("worker_stopped", extra={"worker_id": self.wid})

    async def _drain(self) -> None:
        if not self._inflight:
            return
        log.info("draining", extra={"worker_id": self.wid, "inflight": len(self._inflight)})
        done, pending = await asyncio.wait(set(self._inflight), timeout=DRAIN_TIMEOUT_S)
        for t in pending:  # not acked -> stays in PEL -> reclaimed by another worker
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
            log.warning("drain_timeout", extra={"worker_id": self.wid, "abandoned": len(pending)})

    async def _sleep_or_stop(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    async def _loop(self, name: str, fn, interval_s: float) -> None:
        while not self._stop.is_set():
            try:
                await fn()
            except asyncio.CancelledError:
                raise
            except ResponseError as exc:
                if "NOGROUP" in str(exc):
                    await ensure_group(self.redis)
                else:
                    log.exception("loop_error", extra={"loop": name, "worker_id": self.wid})
            except Exception:
                log.exception("loop_error", extra={"loop": name, "worker_id": self.wid})
            await self._sleep_or_stop(interval_s)

    def _free_slots(self) -> int:
        return self.concurrency - len(self._inflight)

    def _spawn(self, msg_id: str, fields: dict, source: str) -> None:
        task = asyncio.create_task(self._handle(msg_id, fields, source))
        self._inflight.add(task)
        self._inflight_ids.add(msg_id)
        m.INFLIGHT.inc()

        def _done(t: asyncio.Task) -> None:
            self._inflight.discard(t)
            self._inflight_ids.discard(msg_id)
            m.INFLIGHT.dec()

        task.add_done_callback(_done)

    # ------------------------------------------------------------------ consumer
    async def _consume_loop(self) -> None:
        while not self._stop.is_set():
            free = self._free_slots()
            if free <= 0:
                await asyncio.wait(set(self._inflight), return_when=asyncio.FIRST_COMPLETED)
                continue
            try:
                resp = await self.redis.xreadgroup(
                    CONSUMER_GROUP, self.wid, {JOB_STREAM: ">"}, count=free, block=READ_BLOCK_MS
                )
            except ResponseError as exc:
                if "NOGROUP" in str(exc):  # stream/group deleted (e.g. FLUSHALL in tests)
                    await ensure_group(self.redis)
                    continue
                log.exception("xreadgroup_error", extra={"worker_id": self.wid})
                await self._sleep_or_stop(1.0)
                continue
            except (RedisConnectionError, RedisTimeoutError, OSError) as exc:
                log.warning("redis_unavailable", extra={"worker_id": self.wid, "error": str(exc)})
                await self._sleep_or_stop(1.0)
                continue
            # Messages already delivered to us are processed even if stop was requested meanwhile.
            for _stream, entries in resp or []:
                for msg_id, fields in entries:
                    self._spawn(msg_id, fields, "stream")

    # ------------------------------------------------------------------ one message
    async def _ack(self, msg_id: str) -> None:
        await self.redis.xack(JOB_STREAM, CONSUMER_GROUP, msg_id)

    async def _handle(self, msg_id: str, fields: dict | None, source: str) -> None:
        async with self._sem:
            try:
                await self._process(msg_id, fields, source)
            except asyncio.CancelledError:
                raise
            except Exception:
                # Infra failure (Postgres/Redis down...). Do NOT ack: XAUTOCLAIM will redeliver.
                m.JOBS_PROCESSED.labels(outcome="infra_error").inc()
                log.exception("process_error", extra={"worker_id": self.wid, "msg_id": msg_id, "source": source})

    async def _process(self, msg_id: str, fields: dict | None, source: str) -> None:
        try:
            msg = JobMessage.from_fields(fields or {})
            uuid.UUID(msg.job_id)
        except (KeyError, ValueError, AttributeError):
            log.warning("malformed_message", extra={"worker_id": self.wid, "msg_id": msg_id, "fields": fields})
            await self._ack(msg_id)
            return
        job_id = msg.job_id

        async with self.pool.connection() as conn:
            cur = await conn.execute(START_ATTEMPT_SQL, {"w": self.wid, "id": job_id})
            row = await cur.fetchone()
        if row is None:  # unknown or already terminal -> duplicate delivery
            m.JOBS_PROCESSED.labels(outcome="duplicate").inc()
            log.info("duplicate_delivery", extra={"job_id": job_id, "worker_id": self.wid, "msg_id": msg_id,
                                                  "reason": msg.reason, "source": source, "outcome": "duplicate"})
            await self._ack(msg_id)
            return

        attempt, max_attempts = row["attempts"], row["max_attempts"]
        started_at = datetime.now(timezone.utc)
        t0 = time.perf_counter()
        output: dict | None = None

        if budget_exhausted_before_call(attempt, max_attempts):
            result = AttemptResult(
                OUTCOME_PERMANENT,
                Action.DEAD_LETTER,
                error=f"attempt budget exhausted ({attempt - 1}/{max_attempts}); earlier attempts were abandoned",
            )
        else:
            try:
                output = await self.llm.generate(row["task_type"], row["document"], job_id)
                result = AttemptResult(OUTCOME_SUCCEEDED, Action.SUCCEED)
            except Exception as exc:  # noqa: BLE001 - classified below
                outcome = classify_error(exc)
                action = decide(outcome, attempt, max_attempts)
                delay = None
                if action is Action.RETRY:
                    delay = backoff_ms(
                        attempt, self.s.retry_base_delay_ms, self.s.retry_max_delay_ms,
                        retry_after_s=getattr(exc, "retry_after_s", None), rng=self._rng,
                    )
                result = AttemptResult(outcome, action, error=f"{type(exc).__name__}: {exc}"[:2000],
                                       retry_delay_ms=delay)
            finally:
                m.LLM_CALL.observe(time.perf_counter() - t0)

        latency_ms = int((time.perf_counter() - t0) * 1000)
        await self._finish(job_id, attempt, result, output, started_at, latency_ms)
        await self._ack(msg_id)
        log.info(
            "attempt_finished",
            extra={"job_id": job_id, "attempt": attempt, "max_attempts": max_attempts, "worker_id": self.wid,
                   "outcome": result.outcome, "action": result.action.value, "latency_ms": latency_ms,
                   "retry_delay_ms": result.retry_delay_ms, "error": result.error, "reason": msg.reason,
                   "source": source},
        )

    async def _finish(self, job_id: str, attempt: int, res: AttemptResult, output: dict | None,
                      started_at: datetime, latency_ms: int) -> None:
        attempt_row = {"id": job_id, "a": attempt, "w": self.wid, "o": res.outcome, "e": res.error,
                       "l": latency_ms, "s": started_at}
        async with self.pool.connection() as conn:
            async with conn.transaction():
                if res.action is Action.SUCCEED:
                    cur = await conn.execute(SUCCEED_SQL, {"r": Jsonb(output), "w": self.wid, "id": job_id})
                    row = await cur.fetchone()
                    await conn.execute(INSERT_ATTEMPT_SQL, attempt_row)
                elif res.action is Action.RETRY:
                    cur = await conn.execute(RETRYING_SQL, {"e": res.error, "w": self.wid, "id": job_id})
                    row = await cur.fetchone()
                    await conn.execute(INSERT_ATTEMPT_SQL, attempt_row)
                else:
                    cur = await conn.execute(DEAD_LETTER_SQL, {"e": res.error, "w": self.wid, "id": job_id})
                    row = await cur.fetchone()
                    await conn.execute(INSERT_ATTEMPT_SQL, attempt_row)
                    if row is not None:
                        # XADD before COMMIT: a crash in between can only duplicate a DLQ entry, never lose it.
                        await self.redis.xadd(
                            DLQ_STREAM,
                            DeadLetter(job_id, res.error or "", attempt, self.wid).to_fields(),
                            maxlen=STREAM_MAXLEN, approximate=True,
                        )

        if res.action is Action.SUCCEED:
            m.JOBS_PROCESSED.labels(outcome="succeeded").inc()
            if row is not None and row["e2e_s"] is not None:
                m.JOB_LATENCY.observe(row["e2e_s"])
        elif res.action is Action.RETRY:
            if row is not None:
                # After COMMIT: if we crash before this, the unacked message is reclaimed instead.
                await self.redis.zadd(RETRY_ZSET, {job_id: _now_ms() + (res.retry_delay_ms or 0)})
                m.RETRIES_SCHEDULED.inc()
            m.JOBS_PROCESSED.labels(outcome="retry_scheduled").inc()
        else:
            if row is not None:
                m.DEAD_LETTERED.inc()
                if row["e2e_s"] is not None:
                    m.JOB_LATENCY.observe(row["e2e_s"])
            m.JOBS_PROCESSED.labels(outcome="dead_lettered").inc()

    # ------------------------------------------------------------------ background loops
    async def _promote_due_retries(self) -> None:
        moved = await self._promote(keys=[RETRY_ZSET, JOB_STREAM], args=[_now_ms(), RETRY_BATCH, STREAM_MAXLEN])
        if moved:
            m.RETRY_PROMOTED.inc(moved)
            log.debug("retries_promoted", extra={"worker_id": self.wid, "count": moved})

    async def _autoclaim_once(self) -> None:
        free = self._free_slots()
        cursor = "0-0"
        while free > 0 and not self._stop.is_set():
            resp = await self.redis.xautoclaim(
                JOB_STREAM, CONSUMER_GROUP, self.wid, self.s.claim_idle_ms, cursor, count=free
            )
            next_cursor, entries = resp[0], resp[1]
            for msg_id, fields in entries:
                if msg_id in self._inflight_ids:  # our own slow job; claiming just reset its idle time
                    continue
                if not fields:  # entry trimmed from the stream; nothing to process
                    await self._ack(msg_id)
                    continue
                m.RECLAIMED.inc()
                log.info("message_reclaimed", extra={"worker_id": self.wid, "msg_id": msg_id,
                                                     "job_id": fields.get("job_id")})
                self._spawn(msg_id, fields, "reclaim")
                free -= 1
            if next_cursor in ("0-0", b"0-0"):
                break
            cursor = next_cursor

    async def _reconcile_once(self) -> None:
        await self._reconcile_unenqueued()
        await self._reconcile_lost_retries()

    async def _reconcile_unenqueued(self) -> None:
        """Queued jobs whose API-side XADD never happened."""
        async with self.pool.connection() as conn:
            async with conn.transaction():
                cur = await conn.execute(
                    RECONCILE_SELECT_SQL, {"after": self.s.reconcile_after_s, "n": RECONCILE_BATCH}
                )
                ids = [r["id"] for r in await cur.fetchall()]
                if not ids:
                    return
                for jid in ids:
                    await self.redis.xadd(
                        JOB_STREAM, JobMessage(str(jid), "reconcile").to_fields(),
                        maxlen=STREAM_MAXLEN, approximate=True,
                    )
                await conn.execute(
                    "UPDATE jobs SET enqueued_at = now(), updated_at = now() WHERE id = ANY(%(ids)s)", {"ids": ids}
                )
        m.RECONCILED.inc(len(ids))
        log.info("reconciled", extra={"worker_id": self.wid, "count": len(ids), "kind": "unenqueued"})

    async def _reconcile_lost_retries(self) -> None:
        """CONTRACT §4.7 v1.1: 'retrying' jobs that are stale and have no member in jobs:retry."""
        threshold_s = stuck_retry_threshold_ms(self.s.retry_max_delay_ms, self.s.reconcile_after_s) / 1000
        async with self.pool.connection() as conn:
            async with conn.transaction():
                cur = await conn.execute(RECONCILE_RETRYING_SQL, {"after_s": threshold_s, "n": RECONCILE_BATCH})
                candidates = [r["id"] for r in await cur.fetchall()]
                if not candidates:
                    return
                scores = await self.redis.zmscore(RETRY_ZSET, [str(c) for c in candidates])
                lost = lost_retry_ids(candidates, scores)
                if not lost:
                    return
                for jid in lost:
                    await self.redis.xadd(
                        JOB_STREAM, JobMessage(str(jid), "reconcile").to_fields(),
                        maxlen=STREAM_MAXLEN, approximate=True,
                    )
                await conn.execute("UPDATE jobs SET updated_at = now() WHERE id = ANY(%(ids)s)", {"ids": lost})
        m.RECONCILED.inc(len(lost))
        log.info("reconciled", extra={"worker_id": self.wid, "count": len(lost), "kind": "lost_retry",
                                      "job_ids": [str(j) for j in lost]})


async def _connect_with_retry(settings: Settings, attempts: int = 30):
    last: Exception | None = None
    for i in range(attempts):
        try:
            redis = aioredis.from_url(settings.redis_url, decode_responses=True)
            await redis.ping()
            pool = await db.create_pool(settings.database_url, min_size=1,
                                        max_size=settings.worker_concurrency + 4)
            return redis, pool
        except Exception as exc:  # noqa: BLE001
            last = exc
            log.warning("startup_dependency_unavailable", extra={"try": i + 1, "error": str(exc)})
            await asyncio.sleep(2)
    raise RuntimeError(f"could not connect to dependencies: {last}")


async def amain() -> None:
    settings = get_settings()
    start_http_server(settings.metrics_port)
    redis, pool = await _connect_with_retry(settings)
    await db.init_schema(pool)
    await ensure_group(redis)
    llm = create_llm_client(settings)
    worker = Worker(settings, redis, pool, llm)

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, worker.request_stop)
    try:
        await worker.run()
    finally:
        await llm.aclose()
        await pool.close()
        await redis.aclose()


def main() -> None:
    asyncio.run(amain())


if __name__ == "__main__":
    main()
