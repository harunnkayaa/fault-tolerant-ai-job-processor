"""HTTP-level tests with FastAPI TestClient and in-memory fakes (no external services)."""
from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.api.main import create_app
from app.common.config import Settings
from tests.unit.test_api_fakes import FakeQueue, FakeStore, now

BODY = {"task_type": "summarize", "document": "some text"}


@pytest.fixture
def env():
    app = create_app(Settings(), manage_resources=False)
    app.state.store, app.state.queue = FakeStore(), FakeQueue()
    with TestClient(app) as client:
        yield client, app.state.store, app.state.queue


def post(client, body=BODY, key="key-1"):
    headers = {"Idempotency-Key": key} if key is not None else {}
    return client.post("/jobs", json=body, headers=headers)


def test_create_201_replay_200_conflict_409(env):
    client, store, queue = env
    r1 = post(client)
    assert r1.status_code == 201
    job = r1.json()
    assert job["status"] == "queued" and job["attempts"] == 0 and job["idempotency_key"] == "key-1"
    assert "request_hash" not in job and "document" not in job

    r2 = post(client)
    assert r2.status_code == 200 and r2.json()["id"] == job["id"]
    assert len(queue.messages) == 1

    r3 = post(client, body={**BODY, "document": "different"})
    assert r3.status_code == 409


@pytest.mark.parametrize("key", [None, "", "x" * 201])
def test_bad_idempotency_key_400(env, key):
    client, store, _ = env
    assert post(client, key=key).status_code == 400
    assert not store.jobs


def test_invalid_body_422(env):
    client, _, _ = env
    assert post(client, body={"task_type": "nope", "document": "x"}).status_code == 422
    assert post(client, body={"task_type": "classify", "document": ""}).status_code == 422


def test_get_job_and_404(env):
    client, _, _ = env
    job = post(client).json()
    assert client.get(f"/jobs/{job['id']}").json()["id"] == job["id"]
    assert client.get(f"/jobs/{uuid4()}").status_code == 404
    assert client.get("/jobs/not-a-uuid").status_code == 422


def test_list_jobs_filter_and_paging(env):
    client, store, _ = env
    ids = [post(client, key=f"k{i}").json()["id"] for i in range(5)]
    next(j for j in store.jobs.values() if str(j["id"]) == ids[0])["status"] = "succeeded"

    page = client.get("/jobs", params={"limit": 2, "offset": 0}).json()
    assert page["total"] == 5 and len(page["items"]) == 2
    assert client.get("/jobs", params={"status": "succeeded"}).json()["total"] == 1
    assert client.get("/jobs", params={"status": "queued"}).json()["total"] == 4
    assert client.get("/jobs", params={"status": "bogus"}).status_code == 422
    assert client.get("/jobs", params={"limit": 0}).status_code == 422


def test_attempts(env):
    client, store, _ = env
    job = post(client).json()
    jid = next(iter(store.jobs))
    store.attempts.append({
        "id": 1, "job_id": jid, "attempt": 1, "worker_id": "w1", "outcome": "transient_error",
        "error": "503", "latency_ms": 12, "started_at": now(), "finished_at": now(),
    })
    r = client.get(f"/jobs/{job['id']}/attempts")
    assert r.status_code == 200 and r.json()[0]["outcome"] == "transient_error"
    assert client.get(f"/jobs/{uuid4()}/attempts").status_code == 404


def test_stats_includes_zero_counts(env):
    client, _, _ = env
    post(client)
    s = client.get("/stats").json()
    assert s["jobs_by_status"] == {
        "queued": 1, "processing": 0, "retrying": 0, "succeeded": 0, "dead_lettered": 0
    }
    assert s["stream_length"] == 1 and s["pending"] == 1
    assert s["retry_scheduled"] == 2 and s["dlq_length"] == 3


def test_requeue(env):
    client, store, queue = env
    job = post(client).json()
    jid = next(iter(store.jobs))
    assert client.post(f"/dlq/{job['id']}/requeue").status_code == 409  # still queued
    assert client.post(f"/dlq/{uuid4()}/requeue").status_code == 404

    store.jobs[jid].update(status="dead_lettered", attempts=4, last_error="boom", finished_at=now())
    queue.fail = True
    assert client.post(f"/dlq/{job['id']}/requeue").status_code == 503
    assert store.jobs[jid]["status"] == "dead_lettered"  # rolled back

    queue.fail = False
    r = client.post(f"/dlq/{job['id']}/requeue")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "queued" and body["attempts"] == 0 and body["last_error"] is None
    assert queue.messages[-1] == {"job_id": job["id"], "reason": "requeue"}


def test_healthz(env):
    client, store, queue = env
    assert client.get("/healthz").json() == {"status": "ok", "postgres": "ok", "redis": "ok"}
    queue.fail = True
    r = client.get("/healthz")
    assert r.status_code == 503 and r.json()["redis"].startswith("error")


def test_metrics_exposes_contract_names(env):
    client, _, _ = env
    post(client)
    post(client)
    text = client.get("/metrics").text
    for name in ("api_jobs_created_total", "api_jobs_deduplicated_total", "api_request_latency_seconds_bucket"):
        assert name in text
    assert 'route="/jobs"' in text
