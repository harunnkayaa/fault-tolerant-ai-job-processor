#!/usr/bin/env python3
"""Exp 6 — throughput (jobs/s) and p95 end-to-end latency (created_at -> finished_at) with 1 vs 2
workers. The same N documents are submitted as a burst for each configuration."""
from __future__ import annotations

import asyncio
import time

from _base import _lib, cli, finish

NAME = "exp6_scaling"
TARGET = "2 workers vs 1: higher throughput, lower p95 latency"


def _one(n_workers: int, docs: list[dict], timeout: float) -> dict:
    _lib.scale_workers(n_workers)
    _lib.reset_state()
    res = asyncio.run(_lib.submit_many(docs, key_prefix=f"exp6-w{n_workers}-{int(time.time())}"))
    ids = [r["id"] for r in res if r["id"]]
    w = _lib.wait_terminal(len(ids), timeout_s=timeout, ids=ids)
    with _lib.db() as conn:
        span = conn.execute(
            "SELECT extract(epoch FROM max(finished_at) - min(started_at)) FROM jobs WHERE id = ANY(%s::uuid[])",
            [ids]).fetchone()[0]
    lat = _lib.latency_stats(ids)
    lat["processing_span_s"] = _lib._r(span)
    lat["processing_throughput_jobs_per_s"] = _lib._r(len(ids) / float(span)) if span else None
    lat["status_counts"] = _lib.status_counts(ids)
    lat["timed_out"] = w["timed_out"]
    return lat


def run(n: int = 500, timeout: float = 600, **_) -> dict:
    t0 = time.time()
    docs = _lib.load_documents(n=n)
    try:
        one = _one(1, docs, timeout)
        two = _one(2, docs, timeout)
    finally:
        _lib.scale_workers(2)
    t1, t2 = one["throughput_jobs_per_s"] or 0, two["throughput_jobs_per_s"] or 0
    speedup = round(t2 / t1, 2) if t1 else None
    passed = bool(speedup and speedup > 1.2 and two["p95_s"] < one["p95_s"]
                  and not one["timed_out"] and not two["timed_out"])
    return finish(NAME, TARGET, {
        "measured": (f"1w: {t1} jobs/s p95={one['p95_s']}s | 2w: {t2} jobs/s p95={two['p95_s']}s | "
                     f"speedup x{speedup}"),
        "passed": passed, "jobs": n, "one_worker": one, "two_workers": two, "speedup": speedup,
    }, t0)


if __name__ == "__main__":
    cli(run, 500)
