#!/usr/bin/env python3
"""Exp 3 — 20% transient (503) mock failures: all jobs eventually succeed via retries."""
from __future__ import annotations

import asyncio
import time

from _base import _lib, cli, finish

NAME = "exp3_transient_failures"
TARGET = "20% transient LLM failures -> 100% eventually succeed"


def run(n: int = 500, failure_rate: float = 0.2, max_attempts: int = 8, timeout: float = 600, **_) -> dict:
    t0 = time.time()
    _lib.reset_state()
    cfg = _lib.mock_config(failure_rate=failure_rate)
    try:
        docs = _lib.load_documents(n=n)
        res = asyncio.run(_lib.submit_many(docs, key_prefix=f"exp3-{int(t0)}", max_attempts=max_attempts))
        ids = [r["id"] for r in res if r["id"]]
        w = _lib.wait_terminal(len(docs), timeout_s=timeout, ids=ids)
        mock = _lib.mock_stats()
    finally:
        _lib.mock_config(**_lib.MOCK_BASELINE)
    counts = _lib.status_counts(ids)
    dist = _lib.attempts_distribution(ids)
    with _lib.db() as conn:
        outcomes = dict(conn.execute(
            "SELECT outcome, count(*) FROM job_attempts WHERE job_id = ANY(%s::uuid[]) GROUP BY 1",
            [ids]).fetchall())
    ok = counts.get("succeeded", 0)
    total_attempts = sum(outcomes.values()) or 1
    observed_rate = round(1 - outcomes.get("succeeded", 0) / total_attempts, 3)
    passed = ok == len(docs) and not w["timed_out"]
    return finish(NAME, TARGET, {
        "measured": f"{ok}/{len(docs)} succeeded; attempts dist={dist}; observed failure rate={observed_rate}",
        "passed": passed, "mock_config": cfg, "max_attempts": max_attempts, "status_counts": counts,
        "attempts_distribution": dist, "attempt_outcomes": outcomes,
        "observed_attempt_failure_rate": observed_rate, "mock_stats": mock,
        "latency": _lib.latency_stats(ids), "timed_out": w["timed_out"],
    }, t0)


def _extra(ap):
    ap.add_argument("--failure-rate", dest="failure_rate", type=float, default=0.2)
    ap.add_argument("--max-attempts", dest="max_attempts", type=int, default=8)


if __name__ == "__main__":
    cli(run, 500, _extra)
