from __future__ import annotations

import uuid

import pytest

from .helpers import wait_for_status

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("task_type,expected_keys", [
    ("classify", {"label", "confidence"}),
    ("summarize", {"summary"}),
    ("analyze", {"sentiment", "keywords", "word_count"}),
])
def test_happy_path_reaches_succeeded(client, unique_key, task_type, expected_keys):
    body = {"task_type": task_type, "document": f"The courier delivered my package late. {uuid.uuid4()}"}
    r = client.post("/jobs", json=body, headers={"Idempotency-Key": unique_key})
    assert r.status_code == 201, r.text
    job = r.json()
    assert job["status"] in {"queued", "processing", "succeeded"}
    done = wait_for_status(client, job["id"])
    assert done["status"] == "succeeded", done
    assert done["attempts"] >= 1
    assert done["finished_at"] is not None
    assert expected_keys <= set(done["result"]), done["result"]
    attempts = client.get(f"/jobs/{job['id']}/attempts").json()
    assert any(a["outcome"] == "succeeded" for a in attempts)


def test_poison_document_is_dead_lettered(client, unique_key):
    before = client.get("/stats").json()["dlq_length"]
    body = {"task_type": "analyze", "document": f"this text contains POISON {uuid.uuid4()}"}
    r = client.post("/jobs", json=body, headers={"Idempotency-Key": unique_key})
    assert r.status_code == 201, r.text
    done = wait_for_status(client, r.json()["id"])
    assert done["status"] == "dead_lettered", done
    assert done["attempts"] == 1, "permanent error must not be retried"
    assert done["last_error"]
    stats = client.get("/stats").json()
    assert stats["dlq_length"] >= before + 1
    assert stats["jobs_by_status"]["dead_lettered"] >= 1


def test_dlq_requeue_rejects_non_dead_lettered(client, unique_key):
    r = client.post("/jobs", json={"task_type": "classify", "document": f"fine {uuid.uuid4()}"},
                    headers={"Idempotency-Key": unique_key})
    done = wait_for_status(client, r.json()["id"])
    assert done["status"] == "succeeded"
    assert client.post(f"/dlq/{done['id']}/requeue").status_code == 409


def test_unknown_job_is_404(client):
    assert client.get(f"/jobs/{uuid.uuid4()}").status_code == 404
