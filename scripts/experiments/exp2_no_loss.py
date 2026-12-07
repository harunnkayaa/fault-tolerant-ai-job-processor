#!/usr/bin/env python3
"""Exp 2 — submit N (1000) documents; none is lost: rows == N and every job terminal."""
from __future__ import annotations

import asyncio
import collections
import time

from _base import _lib, cli, finish

NAME = "exp2_no_loss"
TARGET = "1000 jobs submitted -> 0 lost (rows == 1000, all succeeded|dead_lettered)"


def run(n: int = 1000, timeout: float = 600, **_) -> dict:
    t0 = time.time()
    _lib.reset_state()
    docs = _lib.load_documents(n=n)
    ts = time.perf_counter()
    res = asyncio.run(_lib.submit_many(docs, concurrency=50, key_prefix=f"exp2-{int(t0)}"))
    submit_s = time.perf_counter() - ts
    codes = collections.Counter(r["status_code"] for r in res)
    ids = [r["id"] for r in res if r["id"]]
    w = _lib.wait_terminal(len(docs), timeout_s=timeout, ids=ids)
    counts = _lib.status_counts(ids)
    with _lib.db() as conn:
        rows = conn.execute("SELECT count(*) FROM jobs").fetchone()[0]
    terminal = counts.get("succeeded", 0) + counts.get("dead_lettered", 0)
    lost = len(docs) - terminal
    passed = rows == len(docs) and lost == 0 and len(set(ids)) == len(docs)
    return finish(NAME, TARGET, {
        "measured": f"{rows} rows, {terminal}/{len(docs)} terminal, lost={lost} ({counts})",
        "passed": passed, "submitted": len(docs), "status_codes": dict(codes), "rows": rows,
        "status_counts": counts, "lost": lost, "timed_out": w["timed_out"],
        "submit_seconds": round(submit_s, 2), "latency": _lib.latency_stats(ids),
        "attempts_distribution": _lib.attempts_distribution(ids),
    }, t0)


if __name__ == "__main__":
    cli(run, 1000)
