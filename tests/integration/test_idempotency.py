from __future__ import annotations

import asyncio
import uuid

import httpx
import pytest

pytestmark = pytest.mark.integration

BODY = {"task_type": "classify", "document": "My invoice was charged twice, please refund."}


def test_same_key_same_body_returns_same_job(client, unique_key):
    r1 = client.post("/jobs", json=BODY, headers={"Idempotency-Key": unique_key})
    assert r1.status_code == 201, r1.text
    r2 = client.post("/jobs", json=BODY, headers={"Idempotency-Key": unique_key})
    assert r2.status_code == 200, r2.text
    assert r1.json()["id"] == r2.json()["id"]
    assert r2.json()["idempotency_key"] == unique_key


def test_same_key_different_body_conflicts(client, unique_key):
    assert client.post("/jobs", json=BODY, headers={"Idempotency-Key": unique_key}).status_code == 201
    other = {**BODY, "document": BODY["document"] + " (edited)"}
    r = client.post("/jobs", json=other, headers={"Idempotency-Key": unique_key})
    assert r.status_code == 409, r.text


def test_missing_idempotency_key_is_400(client):
    r = client.post("/jobs", json=BODY)
    assert r.status_code == 400, r.text


def test_invalid_body_is_422(client, unique_key):
    r = client.post("/jobs", json={"task_type": "translate", "document": "x"},
                    headers={"Idempotency-Key": unique_key})
    assert r.status_code == 422


async def test_100_concurrent_identical_requests_create_one_job(api_url):
    key = f"it-conc-{uuid.uuid4()}"
    body = {"task_type": "summarize", "document": f"concurrency probe {key}"}
    limits = httpx.Limits(max_connections=100)
    async with httpx.AsyncClient(base_url=api_url, timeout=30, limits=limits) as c:
        resps = await asyncio.gather(*[
            c.post("/jobs", json=body, headers={"Idempotency-Key": key}) for _ in range(100)
        ])
        codes = [r.status_code for r in resps]
        ids = {r.json()["id"] for r in resps}
        assert codes.count(201) == 1, codes
        assert codes.count(200) == 99, codes
        assert len(ids) == 1
        listing = (await c.get("/jobs", params={"limit": 500})).json()
    # the key must map to exactly one row among recent jobs
    assert sum(1 for j in listing["items"] if j["idempotency_key"] == key) == 1
