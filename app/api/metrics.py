"""Prometheus metrics for the API (names fixed by CONTRACT.md §6)."""
from __future__ import annotations

import time

from prometheus_client import Counter, Histogram
from starlette.types import ASGIApp, Message, Receive, Scope, Send

JOBS_CREATED = Counter("api_jobs_created_total", "Jobs newly created via POST /jobs")
JOBS_DEDUPLICATED = Counter(
    "api_jobs_deduplicated_total", "POST /jobs requests answered from an existing idempotency key"
)
REQUEST_LATENCY = Histogram(
    "api_request_latency_seconds", "API request latency by route template", ["route"]
)


class LatencyMiddleware:
    """Pure ASGI middleware: observes latency labelled by the matched route template
    (e.g. ``/jobs/{job_id}``) to keep label cardinality bounded."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        start = time.perf_counter()
        try:
            await self.app(scope, receive, send)
        finally:
            route = scope.get("route")
            label = getattr(route, "path", None) or "unmatched"
            REQUEST_LATENCY.labels(route=label).observe(time.perf_counter() - start)
