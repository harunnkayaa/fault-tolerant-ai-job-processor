"""Shared pytest fixtures.

Integration tests (marked `integration`) talk to the running compose stack and are skipped
cleanly when the API is not reachable. Unit tests need nothing from here.
"""
from __future__ import annotations

import os
import uuid

import httpx
import pytest

API_URL = os.environ.get("API_URL", "http://localhost:18000")
MOCK_URL = os.environ.get("MOCK_ADMIN_URL", "http://localhost:18100")


def _reachable(url: str) -> bool:
    try:
        return httpx.get(f"{url}/healthz", timeout=3).status_code == 200
    except httpx.HTTPError:
        return False


@pytest.fixture(scope="session")
def api_url() -> str:
    if not _reachable(API_URL):
        pytest.skip(f"API not reachable at {API_URL} (run `make up`)")
    return API_URL


@pytest.fixture(scope="session")
def mock_url() -> str:
    if not _reachable(MOCK_URL):
        pytest.skip(f"mock LLM not reachable at {MOCK_URL}")
    return MOCK_URL


@pytest.fixture
def client(api_url: str):
    with httpx.Client(base_url=api_url, timeout=30) as c:
        yield c


@pytest.fixture
def unique_key() -> str:
    return f"it-{uuid.uuid4()}"
