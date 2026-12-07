"""Environment-driven configuration shared by every service."""
from __future__ import annotations

import os
import socket
from dataclasses import dataclass, field


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def _float(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


@dataclass(frozen=True)
class Settings:
    # Infrastructure
    database_url: str = field(
        default_factory=lambda: os.environ.get(
            "DATABASE_URL", "postgresql://jobs:jobs@localhost:15432/jobs"
        )
    )
    redis_url: str = field(
        default_factory=lambda: os.environ.get("REDIS_URL", "redis://localhost:16379/0")
    )

    # LLM backend: "mock" (HTTP mock service) or "ollama"
    llm_backend: str = field(default_factory=lambda: os.environ.get("LLM_BACKEND", "mock"))
    mock_llm_url: str = field(
        default_factory=lambda: os.environ.get("MOCK_LLM_URL", "http://localhost:18100")
    )
    ollama_url: str = field(
        default_factory=lambda: os.environ.get("OLLAMA_URL", "http://localhost:11434")
    )
    ollama_model: str = field(default_factory=lambda: os.environ.get("OLLAMA_MODEL", "llama3.2:1b"))
    llm_timeout_s: float = field(default_factory=lambda: _float("LLM_TIMEOUT_S", 5.0))

    # Worker behaviour
    worker_id: str = field(
        default_factory=lambda: os.environ.get("WORKER_ID", f"worker-{socket.gethostname()}")
    )
    worker_concurrency: int = field(default_factory=lambda: _int("WORKER_CONCURRENCY", 4))
    default_max_attempts: int = field(default_factory=lambda: _int("DEFAULT_MAX_ATTEMPTS", 4))
    retry_base_delay_ms: int = field(default_factory=lambda: _int("RETRY_BASE_DELAY_MS", 500))
    retry_max_delay_ms: int = field(default_factory=lambda: _int("RETRY_MAX_DELAY_MS", 30_000))
    # A pending (unacked) message idle longer than this is considered abandoned
    # by a crashed worker and is reclaimed with XAUTOCLAIM.
    claim_idle_ms: int = field(default_factory=lambda: _int("CLAIM_IDLE_MS", 15_000))
    # Jobs stuck in 'queued' with enqueued_at IS NULL for longer than this are re-enqueued
    # (covers a crash between the Postgres INSERT and the Redis XADD in the API).
    reconcile_after_s: int = field(default_factory=lambda: _int("RECONCILE_AFTER_S", 10))
    metrics_port: int = field(default_factory=lambda: _int("WORKER_METRICS_PORT", 9100))


def get_settings() -> Settings:
    return Settings()
