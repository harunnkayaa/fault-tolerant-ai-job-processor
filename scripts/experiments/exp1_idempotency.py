#!/usr/bin/env python3
"""Exp 1 — the same request sent 100x concurrently creates exactly 1 logical job (and 1 XADD)."""
from __future__ import annotations

import asyncio
import collections
import time
import uuid

import httpx

from _base import _lib, cli, finish

NAME = "exp1_idempotency"
TARGET = "100 concurrent identical requests -> exactly 1 job row, 1 enqueue"


async def _fire(n: int, key: str, body: dict) -> list[httpx.Response]:
    async with httpx.AsyncClient(base_url=_lib.API_URL, timeout=30,
                                 limits=httpx.Limits(max_connections=n)) as c:
        return await asyncio.gather(*[c.post("/jobs", json=body, headers={"Idempotency-Key": key})
                                      for _ in range(n)])


def run(n: int = 100, **_) -> dict:
    t0 = time.time()
    _lib.reset_state()
    key = f"exp1-{uuid.uuid4()}"
    body = {"task_type": "classify", "document": "Duplicate submission probe: my payment failed twice."}
    resps = asyncio.run(_fire(n, key, body))
    codes = collections.Counter(r.status_code for r in resps)
    ids = {r.json().get("id") for r in resps if r.status_code in (200, 201)}
    with _lib.db() as conn:
        rows = conn.execute("SELECT count(*) FROM jobs WHERE idempotency_key=%s", [key]).fetchone()[0]
    job_id = next(iter(ids)) if ids else None
    xadds = 0
    if job_id:
        xadds = sum(1 for _, f in _lib.rds().xrange(_lib.JOB_STREAM) if f.get("job_id") == job_id)
        _lib.wait_terminal(1, timeout_s=30, ids=[job_id], progress=False)
    passed = rows == 1 and len(ids) == 1 and codes.get(201, 0) == 1 and xadds == 1
    return finish(NAME, TARGET, {
        "measured": f"{rows} row(s), {len(ids)} distinct id(s), {xadds} XADD(s), codes={dict(codes)}",
        "passed": passed, "requests": n, "status_codes": dict(codes), "rows": rows,
        "distinct_ids": len(ids), "stream_entries_for_job": xadds,
        "final_status": _lib.status_counts([job_id]) if job_id else {},
    }, t0)


if __name__ == "__main__":
    cli(run, 100)
