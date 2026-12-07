from __future__ import annotations

import pytest

pytestmark = pytest.mark.integration

STATUSES = {"queued", "processing", "retrying", "succeeded", "dead_lettered"}


def test_stats_shape(client):
    r = client.get("/stats")
    assert r.status_code == 200
    s = r.json()
    assert set(s) >= {"jobs_by_status", "stream_length", "pending", "retry_scheduled", "dlq_length"}
    assert isinstance(s["jobs_by_status"], dict)
    assert set(s["jobs_by_status"]) <= STATUSES
    for k in ("stream_length", "pending", "retry_scheduled", "dlq_length"):
        assert isinstance(s[k], int) and s[k] >= 0, (k, s[k])
    assert all(isinstance(v, int) and v >= 0 for v in s["jobs_by_status"].values())


def test_healthz_and_metrics(client):
    assert client.get("/healthz").status_code == 200
    m = client.get("/metrics")
    assert m.status_code == 200
    assert "api_jobs_created_total" in m.text
