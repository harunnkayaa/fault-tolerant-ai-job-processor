"""Worker Prometheus metrics (names fixed by CONTRACT.md §6)."""
from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

JOBS_PROCESSED = Counter(
    "worker_jobs_processed_total",
    "Messages handled by this worker, by outcome",
    ["outcome"],  # succeeded | retry_scheduled | dead_lettered | duplicate | infra_error
)
JOB_LATENCY = Histogram(
    "worker_job_latency_seconds",
    "Job end-to-end latency: created/enqueued -> terminal state",
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 20, 30, 60, 120, 300),
)
LLM_CALL = Histogram(
    "worker_llm_call_seconds",
    "Duration of a single LLM call (any outcome)",
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10),
)
RETRIES_SCHEDULED = Counter("worker_retries_scheduled_total", "Retries put on the jobs:retry ZSET")
DEAD_LETTERED = Counter("worker_dead_lettered_total", "Jobs moved to the DLQ by this worker")
RECLAIMED = Counter("worker_reclaimed_total", "Pending messages reclaimed with XAUTOCLAIM")
# Extra (non-contract) helpers
INFLIGHT = Gauge("worker_inflight_jobs", "Jobs currently being processed by this worker")
RETRY_PROMOTED = Counter("worker_retry_promoted_total", "Due retries moved from jobs:retry back to the stream")
RECONCILED = Counter("worker_reconciled_total", "Jobs re-enqueued by the reconciler")
