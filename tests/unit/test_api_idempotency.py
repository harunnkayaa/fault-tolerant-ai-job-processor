"""Pure unit tests: header validation and the idempotent create_job service."""
from __future__ import annotations

import asyncio

import pytest

from app.api import service
from app.api.schemas import InvalidIdempotencyKey, validate_idempotency_key
from app.common.models import JobCreate
from tests.unit.test_api_fakes import FakeQueue, FakeStore

BODY = JobCreate(task_type="classify", document="hello world")


@pytest.mark.parametrize("key", ["a", "x" * 200, "order-123:retry", "  padded  "])
def test_valid_keys(key):
    assert validate_idempotency_key(key) == key


@pytest.mark.parametrize("key", [None, "", "   ", "x" * 201, "bad\nkey", "tab\tkey"])
def test_invalid_keys(key):
    with pytest.raises(InvalidIdempotencyKey):
        validate_idempotency_key(key)


def test_new_then_replay_then_conflict():
    async def run():
        store, queue = FakeStore(), FakeQueue()
        first = await service.create_job(store, queue, "k1", BODY, 4)
        again = await service.create_job(store, queue, "k1", BODY, 4)
        assert first.created and not again.created
        assert first.row["id"] == again.row["id"]
        assert len(queue.messages) == 1 and queue.messages[0]["reason"] == "new"
        assert store.jobs[first.row["id"]]["enqueued_at"] is not None
        with pytest.raises(service.IdempotencyConflict):
            await service.create_job(store, queue, "k1", JobCreate(task_type="classify", document="other"), 4)

    asyncio.run(run())


def test_default_and_explicit_max_attempts():
    async def run():
        store, queue = FakeStore(), FakeQueue()
        a = await service.create_job(store, queue, "a", BODY, 4)
        b = await service.create_job(store, queue, "b", JobCreate(task_type="analyze", document="d", max_attempts=7), 4)
        assert a.row["max_attempts"] == 4 and b.row["max_attempts"] == 7

    asyncio.run(run())


def test_100_concurrent_identical_requests_one_row_one_xadd():
    async def run():
        store, queue = FakeStore(), FakeQueue()
        results = await asyncio.gather(
            *[service.create_job(store, queue, "same", BODY, 4) for _ in range(100)]
        )
        assert sum(r.created for r in results) == 1
        assert len({r.row["id"] for r in results}) == 1
        assert len(store.jobs) == 1
        assert len(queue.messages) == 1

    asyncio.run(run())


def test_xadd_failure_still_creates_job_unenqueued():
    async def run():
        store, queue = FakeStore(), FakeQueue()
        queue.fail = True
        res = await service.create_job(store, queue, "k", BODY, 4)
        assert res.created
        assert store.jobs[res.row["id"]]["enqueued_at"] is None  # reconciler will pick it up

    asyncio.run(run())
