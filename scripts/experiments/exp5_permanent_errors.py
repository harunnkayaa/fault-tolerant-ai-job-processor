#!/usr/bin/env python3
"""Exp 5 — permanent errors go to the DLQ.
 (a) POISON documents (mock -> 422, permanent): dead_lettered after exactly 1 attempt.
 (b) Always-failing transient errors (mock failure_rate=1.0): dead_lettered after max_attempts.
Normal documents mixed in must still succeed."""
from __future__ import annotations

import asyncio
import time

from _base import _lib, cli, finish

NAME = "exp5_permanent_errors"
TARGET = "POISON -> DLQ after 1 attempt; exhausted retries -> DLQ after max_attempts; DLQ count matches"


def run(n: int = 100, poison: int = 20, exhaust: int = 10, max_attempts: int = 3,
        timeout: float = 300, **_) -> dict:
    t0 = time.time()
    _lib.reset_state()
    poison_docs = [d for d in _lib.load_documents(_lib.DATA / "poison.jsonl")][:poison]
    normal = _lib.load_documents(n=n)
    # (a) poison + normal mixed
    res_p = asyncio.run(_lib.submit_many(poison_docs, key_prefix=f"exp5p-{int(t0)}"))
    res_n = asyncio.run(_lib.submit_many(normal, key_prefix=f"exp5n-{int(t0)}"))
    p_ids = [r["id"] for r in res_p if r["id"]]
    n_ids = [r["id"] for r in res_n if r["id"]]
    _lib.wait_terminal(len(p_ids) + len(n_ids), timeout_s=timeout, ids=p_ids + n_ids)
    # (b) retry exhaustion
    _lib.mock_config(failure_rate=1.0)
    try:
        ex_docs = [{"task_type": "summarize", "document": f"always failing doc {i} {t0}"} for i in range(exhaust)]
        res_e = asyncio.run(_lib.submit_many(ex_docs, key_prefix=f"exp5e-{int(t0)}", max_attempts=max_attempts))
        e_ids = [r["id"] for r in res_e if r["id"]]
        w = _lib.wait_terminal(len(e_ids), timeout_s=timeout, ids=e_ids)
    finally:
        _lib.mock_config(**_lib.MOCK_BASELINE)
    pc, nc, ec = _lib.status_counts(p_ids), _lib.status_counts(n_ids), _lib.status_counts(e_ids)
    p_att, e_att = _lib.attempts_distribution(p_ids), _lib.attempts_distribution(e_ids)
    dlq_len = _lib.rds().xlen(_lib.DLQ_STREAM)
    dlq_expected = pc.get("dead_lettered", 0) + ec.get("dead_lettered", 0)
    passed = (pc.get("dead_lettered", 0) == len(p_ids) and p_att == {"1": len(p_ids)}
              and ec.get("dead_lettered", 0) == len(e_ids) and e_att == {str(max_attempts): len(e_ids)}
              and nc.get("succeeded", 0) == len(n_ids) and dlq_len == dlq_expected)
    return finish(NAME, TARGET, {
        "measured": (f"poison {pc.get('dead_lettered', 0)}/{len(p_ids)} DLQ attempts={p_att}; "
                     f"exhausted {ec.get('dead_lettered', 0)}/{len(e_ids)} DLQ attempts={e_att}; "
                     f"normal {nc.get('succeeded', 0)}/{len(n_ids)} ok; dlq_len={dlq_len}"),
        "passed": passed, "poison_status": pc, "poison_attempts": p_att, "normal_status": nc,
        "exhausted_status": ec, "exhausted_attempts": e_att, "max_attempts": max_attempts,
        "dlq_length": dlq_len, "dlq_expected": dlq_expected, "timed_out": w["timed_out"],
    }, t0)


def _extra(ap):
    ap.add_argument("--poison", type=int, default=20)
    ap.add_argument("--exhaust", type=int, default=10)


if __name__ == "__main__":
    cli(run, 100, _extra)
