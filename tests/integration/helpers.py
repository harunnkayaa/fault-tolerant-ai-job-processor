from __future__ import annotations

import time

import httpx

TERMINAL = {"succeeded", "dead_lettered"}


def wait_for_status(client: httpx.Client, job_id: str, statuses: set[str] = TERMINAL,
                    timeout_s: float = 60.0) -> dict:
    deadline = time.monotonic() + timeout_s
    job: dict = {}
    while time.monotonic() < deadline:
        r = client.get(f"/jobs/{job_id}")
        r.raise_for_status()
        job = r.json()
        if job["status"] in statuses:
            return job
        time.sleep(0.25)
    raise AssertionError(f"job {job_id} did not reach {statuses} in {timeout_s}s; last={job}")
