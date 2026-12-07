"""Load test: `make load` or
    locust -f locustfile.py --host http://localhost:18000 --headless -u 50 -r 10 -t 60s
Each user submits jobs with a unique Idempotency-Key and polls them; ~10% of posts are
deliberate duplicates (same key + body) to exercise the dedup path.
"""
from __future__ import annotations

import json
import random
import uuid
from pathlib import Path

from locust import HttpUser, between, task

DOCS_PATH = Path(__file__).with_name("data") / "documents.jsonl"
try:
    DOCS = [json.loads(l) for l in DOCS_PATH.read_text().splitlines() if l.strip()]
except FileNotFoundError:  # pragma: no cover
    DOCS = [{"task_type": "classify", "document": "hello world"}]


class JobUser(HttpUser):
    wait_time = between(0.05, 0.3)

    def on_start(self) -> None:
        self.job_ids: list[str] = []
        self.last: tuple[str, dict] | None = None

    @task(3)
    def submit(self) -> None:
        if self.last and random.random() < 0.1:
            key, body = self.last  # duplicate -> expect 200
        else:
            doc = random.choice(DOCS)
            key, body = f"load-{uuid.uuid4()}", {"task_type": doc["task_type"], "document": doc["document"]}
        with self.client.post("/jobs", json=body, headers={"Idempotency-Key": key},
                              name="POST /jobs", catch_response=True) as r:
            if r.status_code in (200, 201):
                self.job_ids.append(r.json()["id"])
                self.job_ids = self.job_ids[-100:]
                self.last = (key, body)
                r.success()
            else:
                r.failure(f"unexpected {r.status_code}: {r.text[:200]}")

    @task(5)
    def poll(self) -> None:
        if not self.job_ids:
            return
        self.client.get(f"/jobs/{random.choice(self.job_ids)}", name="GET /jobs/{id}")

    @task(1)
    def stats(self) -> None:
        self.client.get("/stats", name="GET /stats")
