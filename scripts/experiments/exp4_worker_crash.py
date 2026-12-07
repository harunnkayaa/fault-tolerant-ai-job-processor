#!/usr/bin/env python3
"""Exp 4 — SIGKILL a worker while it holds in-flight jobs; the surviving worker reclaims its
pending (unacked) messages via XAUTOCLAIM and every job still succeeds.

Workers are recreated with a lowered CLAIM_IDLE_MS (default 8000 — must stay > LLM_TIMEOUT_S*1000 +
max mock latency, otherwise healthy slow jobs get reclaimed and run twice) and restored to defaults at the end.
"""
from __future__ import annotations

import asyncio
import subprocess
import time

from _base import _lib, cli, finish

NAME = "exp4_worker_crash"
TARGET = "kill 1 of 2 workers mid-processing -> its pending jobs reclaimed by the other, 0 lost"


def _pending_for(consumer: str) -> list[tuple[str, str]]:
    r = _lib.rds()
    pend = r.xpending_range(_lib.JOB_STREAM, _lib.CONSUMER_GROUP, min="-", max="+", count=10_000,
                            consumername=consumer)
    out = []
    for p in pend:
        msgs = r.xrange(_lib.JOB_STREAM, min=p["message_id"], max=p["message_id"])
        if msgs:
            out.append((p["message_id"], msgs[0][1].get("job_id")))
    return out


def _reclaimed_metric(container: str) -> float | None:
    """Read worker_reclaimed_total from the survivor's Prometheus endpoint (port 9100, unpublished)."""
    code = ("import urllib.request;print(urllib.request.urlopen('http://localhost:9100/metrics',timeout=3)"
            ".read().decode())")
    out = subprocess.run(["docker", "exec", container, "python", "-c", code], capture_output=True, text=True)
    total = None
    for line in out.stdout.splitlines():
        if line.startswith("worker_reclaimed_total"):
            total = (total or 0) + float(line.split()[-1])
    return total


def run(n: int = 300, claim_idle_ms: int = 8000, timeout: float = 600, **_) -> dict:
    t0 = time.time()
    env = {"CLAIM_IDLE_MS": str(claim_idle_ms)}
    workers = _lib.scale_workers(2, env=env)
    if len(workers) < 2:
        raise SystemExit(f"need 2 workers, got {workers}")
    _lib.reset_state()
    # slower LLM so that jobs are in flight long enough to be caught by the kill
    _lib.mock_config(latency_ms_min=300, latency_ms_max=800)
    victim = workers[0]
    victim_host = _lib.container_hostname(victim)
    try:
        docs = _lib.load_documents(n=n)
        res = asyncio.run(_lib.submit_many(docs, key_prefix=f"exp4-{int(t0)}"))
        ids = [r["id"] for r in res if r["id"]]
        # find the victim's consumer name and wait until it holds pending messages
        consumer, pending = None, []
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            names = [c["name"] for c in _lib.rds().xinfo_consumers(_lib.JOB_STREAM, _lib.CONSUMER_GROUP)]
            consumer = next((c for c in names if victim_host in c), None)
            if consumer:
                pending = _pending_for(consumer)
                if pending:
                    break
            time.sleep(0.1)
        with _lib.db() as conn:
            processing_at_kill = conn.execute(
                "SELECT count(*) FROM jobs WHERE status='processing' AND worker_id=%s", [consumer]).fetchone()[0]
        subprocess.run(["docker", "kill", victim], check=True, capture_output=True)
        killed_at = time.time()
        pending = _pending_for(consumer) if consumer else []  # snapshot after the kill
        pending_ids = [j for _, j in pending if j]
        w = _lib.wait_terminal(len(docs), timeout_s=timeout, ids=ids)
    finally:
        _lib.mock_config(**_lib.MOCK_BASELINE)
    counts = _lib.status_counts(ids)
    with _lib.db() as conn:
        rec = conn.execute(
            """SELECT count(*) FILTER (WHERE status='succeeded' AND worker_id <> %s),
                      count(*) FILTER (WHERE status='succeeded'),
                      max(extract(epoch FROM finished_at)) FROM jobs WHERE id = ANY(%s::uuid[])""",
            [consumer, pending_ids]).fetchone()
    reclaimed_ok, pend_succeeded, last_fin = rec
    left = _lib.rds().xpending_range(_lib.JOB_STREAM, _lib.CONSUMER_GROUP, min="-", max="+",
                                     count=10, consumername=consumer) if consumer else []
    survivor = next(c for c in workers if c != victim)
    reclaimed_metric = _reclaimed_metric(survivor)
    ok = counts.get("succeeded", 0)
    passed = (bool(consumer) and len(pending_ids) > 0 and reclaimed_ok == len(pending_ids)
              and ok == len(docs) and not left)
    # restore default worker config (2 workers, default CLAIM_IDLE_MS)
    _lib.scale_workers(2)
    return finish(NAME, TARGET, {
        "measured": (f"victim held {len(pending_ids)} pending msgs ({processing_at_kill} in 'processing'); "
                     f"reclaimed+succeeded by survivor: {reclaimed_ok}; all jobs: {ok}/{len(docs)} succeeded"),
        "passed": passed, "claim_idle_ms": claim_idle_ms, "victim_container": victim[:12],
        "victim_consumer": consumer, "pending_at_kill": len(pending_ids),
        "processing_rows_at_kill": processing_at_kill, "reclaimed_succeeded": reclaimed_ok,
        "victim_pel_after": len(left), "survivor_worker_reclaimed_total": reclaimed_metric,
        "recovery_s": round(float(last_fin) - killed_at, 2) if last_fin else None,
        "status_counts": counts, "attempts_distribution": _lib.attempts_distribution(ids),
        "timed_out": w["timed_out"],
    }, t0)


def _extra(ap):
    ap.add_argument("--claim-idle-ms", dest="claim_idle_ms", type=int, default=8000)


if __name__ == "__main__":
    cli(run, 300, _extra)
