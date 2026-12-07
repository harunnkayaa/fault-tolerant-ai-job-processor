"""Shared helpers for scripts/ and scripts/experiments/ (host-side tooling).

Talks to the compose stack via its published host ports:
API http://localhost:18000, mock LLM http://localhost:18100, Postgres localhost:15432, Redis localhost:16379.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Iterable

import httpx
import psycopg
import redis as redis_lib

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.common.streams import CONSUMER_GROUP, DLQ_STREAM, JOB_STREAM, RETRY_ZSET  # noqa: E402

API_URL = os.environ.get("API_URL", "http://localhost:18000")
MOCK_URL = os.environ.get("MOCK_ADMIN_URL", "http://localhost:18100")
DB_URL = os.environ.get("HOST_DATABASE_URL", "postgresql://jobs:jobs@localhost:15432/jobs")
REDIS_URL = os.environ.get("HOST_REDIS_URL", "redis://localhost:16379/0")
RESULTS = ROOT / "results"
DATA = ROOT / "data"
COMPOSE = ["docker", "compose", "-p", "ftjobs", "-f", str(ROOT / "docker-compose.yml")]

MOCK_BASELINE = {"failure_rate": 0.0, "rate_limit_rate": 0.0, "timeout_rate": 0.0,
                 "latency_ms_min": 50, "latency_ms_max": 200}


# ---------------------------------------------------------------- clients
def db() -> psycopg.Connection:
    return psycopg.connect(DB_URL, autocommit=True)


def rds() -> redis_lib.Redis:
    return redis_lib.Redis.from_url(REDIS_URL, decode_responses=True)


def load_documents(path: Path | None = None, n: int | None = None) -> list[dict]:
    path = path or DATA / "documents.jsonl"
    docs = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    return docs[:n] if n else docs


# ---------------------------------------------------------------- mock LLM
def mock_config(**cfg: Any) -> dict:
    r = httpx.post(f"{MOCK_URL}/admin/config", json=cfg, timeout=5)
    r.raise_for_status()
    return r.json()


def mock_stats_reset() -> None:
    try:
        httpx.post(f"{MOCK_URL}/admin/stats/reset", timeout=5)
    except httpx.HTTPError:
        pass


def mock_stats() -> dict:
    try:
        return httpx.get(f"{MOCK_URL}/admin/stats", timeout=5).json()
    except Exception:  # noqa: BLE001
        return {}


# ---------------------------------------------------------------- reset
def reset_state(mock: bool = True) -> dict:
    """Truncate tables and clear the job streams WITHOUT FLUSHALL.

    The consumer group is kept (blocked XREADGROUP calls of live workers stay valid):
    the stream is trimmed to 0, every pending entry is acked, the group's last-delivered id
    is moved to '$', and consumers with no pending messages are removed.
    """
    with db() as conn:
        conn.execute("TRUNCATE job_attempts, jobs")
    r = rds()
    r.delete(DLQ_STREAM, RETRY_ZSET)
    if r.exists(JOB_STREAM):
        r.xtrim(JOB_STREAM, maxlen=0, approximate=False)
        try:
            groups = {g["name"] for g in r.xinfo_groups(JOB_STREAM)}
        except redis_lib.ResponseError:
            groups = set()
        if CONSUMER_GROUP in groups:
            while True:
                pend = r.xpending_range(JOB_STREAM, CONSUMER_GROUP, min="-", max="+", count=1000)
                if not pend:
                    break
                r.xack(JOB_STREAM, CONSUMER_GROUP, *[p["message_id"] for p in pend])
            r.xgroup_setid(JOB_STREAM, CONSUMER_GROUP, id="$")
            for c in r.xinfo_consumers(JOB_STREAM, CONSUMER_GROUP):
                if int(c.get("pending", 0)) == 0:
                    r.xgroup_delconsumer(JOB_STREAM, CONSUMER_GROUP, c["name"])
    else:
        r.xgroup_create(JOB_STREAM, CONSUMER_GROUP, id="0", mkstream=True)
    if mock:
        try:
            mock_config(**MOCK_BASELINE)
            mock_stats_reset()
        except httpx.HTTPError as exc:
            print(f"[reset] mock-llm admin not reachable: {exc}")
    return {"ok": True}


# ---------------------------------------------------------------- API
async def submit_many(items: Iterable[dict], concurrency: int = 50, key_prefix: str | None = None,
                      max_attempts: int | None = None) -> list[dict]:
    """POST /jobs for each item ({task_type, document}); returns [{key, status_code, id, t}]."""
    prefix = key_prefix or f"exp-{uuid.uuid4().hex[:8]}"
    sem = asyncio.Semaphore(concurrency)
    limits = httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency)
    async with httpx.AsyncClient(base_url=API_URL, timeout=30, limits=limits) as client:
        async def one(i: int, item: dict) -> dict:
            body = {"task_type": item["task_type"], "document": item["document"]}
            if max_attempts is not None:
                body["max_attempts"] = max_attempts
            key = f"{prefix}-{i}"
            async with sem:
                for attempt in range(5):
                    try:
                        resp = await client.post("/jobs", json=body, headers={"Idempotency-Key": key})
                        break
                    except httpx.TransportError:
                        if attempt == 4:
                            raise
                        await asyncio.sleep(0.2 * (attempt + 1))  # same key => safe retry
            data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
            return {"key": key, "status_code": resp.status_code, "id": data.get("id")}
        return await asyncio.gather(*(one(i, it) for i, it in enumerate(items)))


def wait_terminal(expected: int, timeout_s: float = 300, poll_s: float = 0.5,
                  ids: list[str] | None = None, progress: bool = True) -> dict:
    """Wait until `expected` jobs (optionally only `ids`) are succeeded/dead_lettered."""
    where, params = "", []
    if ids is not None:
        where, params = "WHERE id = ANY(%s::uuid[])", [ids]
    deadline = time.monotonic() + timeout_s
    last_print = 0.0
    with db() as conn:
        while True:
            row = conn.execute(
                f"SELECT count(*) FILTER (WHERE status IN ('succeeded','dead_lettered')), count(*) FROM jobs {where}",
                params).fetchone()
            done, total = row
            now = time.monotonic()
            if done >= expected:
                return {"terminal": done, "total": total, "timed_out": False}
            if now > deadline:
                return {"terminal": done, "total": total, "timed_out": True}
            if progress and now - last_print > 5:
                print(f"  ... {done}/{expected} terminal")
                last_print = now
            time.sleep(poll_s)


def status_counts(ids: list[str] | None = None) -> dict:
    where, params = ("WHERE id = ANY(%s::uuid[])", [ids]) if ids is not None else ("", [])
    with db() as conn:
        rows = conn.execute(f"SELECT status, count(*) FROM jobs {where} GROUP BY status", params).fetchall()
    return {s: n for s, n in rows}


def attempts_distribution(ids: list[str] | None = None) -> dict:
    where, params = ("WHERE id = ANY(%s::uuid[])", [ids]) if ids is not None else ("", [])
    with db() as conn:
        rows = conn.execute(f"SELECT attempts, count(*) FROM jobs {where} GROUP BY attempts ORDER BY 1",
                            params).fetchall()
    return {str(a): n for a, n in rows}


def latency_stats(ids: list[str] | None = None) -> dict:
    """End-to-end latency created_at -> finished_at and throughput over the batch."""
    where = "WHERE finished_at IS NOT NULL"
    params: list = []
    if ids is not None:
        where += " AND id = ANY(%s::uuid[])"
        params = [ids]
    with db() as conn:
        row = conn.execute(
            f"""SELECT count(*),
                       percentile_cont(0.50) WITHIN GROUP (ORDER BY extract(epoch FROM finished_at-created_at)),
                       percentile_cont(0.95) WITHIN GROUP (ORDER BY extract(epoch FROM finished_at-created_at)),
                       percentile_cont(0.99) WITHIN GROUP (ORDER BY extract(epoch FROM finished_at-created_at)),
                       max(extract(epoch FROM finished_at-created_at)),
                       extract(epoch FROM max(finished_at) - min(created_at))
                FROM jobs {where}""", params).fetchone()
    n, p50, p95, p99, mx, span = row
    return {"n": n, "p50_s": _r(p50), "p95_s": _r(p95), "p99_s": _r(p99), "max_s": _r(mx),
            "span_s": _r(span), "throughput_jobs_per_s": _r(n / span) if span else None}


def _r(x: Any, nd: int = 3) -> Any:
    return round(float(x), nd) if x is not None else None


# ---------------------------------------------------------------- compose
def compose(*args: str, env: dict | None = None, check: bool = True) -> subprocess.CompletedProcess:
    full_env = {**os.environ, **(env or {})}
    return subprocess.run([*COMPOSE, *args], cwd=ROOT, env=full_env, check=check,
                          capture_output=True, text=True)


def scale_workers(n: int, env: dict | None = None) -> list[str]:
    """(Re)create the worker service with n replicas (env overrides e.g. CLAIM_IDLE_MS)."""
    compose("up", "-d", "--no-deps", "--scale", f"worker={n}", "--force-recreate", "worker", env=env)
    time.sleep(3)  # let workers create their consumer and start reading
    return worker_containers()


def worker_containers() -> list[str]:
    out = compose("ps", "-q", "worker").stdout.split()
    return [c for c in out if c]


def container_hostname(cid: str) -> str:
    return subprocess.run(["docker", "inspect", "-f", "{{.Config.Hostname}}", cid],
                          check=True, capture_output=True, text=True).stdout.strip()


# ---------------------------------------------------------------- results
def write_result(name: str, payload: dict) -> Path:
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / f"{name}.json"
    path.write_text(json.dumps(payload, indent=2, default=str))
    return path


def api_reachable() -> bool:
    try:
        return httpx.get(f"{API_URL}/healthz", timeout=3).status_code == 200
    except httpx.HTTPError:
        return False
