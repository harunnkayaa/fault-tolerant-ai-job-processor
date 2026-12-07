"""Mock LLM service with injectable faults (CONTRACT.md §5).

Run: uvicorn app.mock_llm.main:app --host 0.0.0.0 --port 8100

Fault injection (one RNG draw per request, cumulative buckets, after POISON check):
    r < timeout_rate                          -> sleep timeout_sleep_s, then 200 (client has timed out)
    r < timeout_rate + failure_rate           -> 503
    r < ... + rate_limit_rate                 -> 429 with Retry-After: retry_after_s
    otherwise                                 -> 200 after latency in [latency_ms_min, latency_ms_max]
A document containing "POISON" always gets 422 (permanent error), independent of the RNG.

Everything is configurable via env at startup and at runtime via POST /admin/config
(partial JSON update; setting "seed" re-seeds the RNG).
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import random
import time
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, model_validator

from app.common.models import TaskType

MODEL_NAME = "mock-1"

LABELS = ["billing", "technical", "account", "shipping", "general"]
SENTIMENTS = ["positive", "neutral", "negative"]


def _f(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


def _i(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


class MockConfig(BaseModel):
    failure_rate: float = Field(default=0.0, ge=0.0, le=1.0)       # 503
    rate_limit_rate: float = Field(default=0.0, ge=0.0, le=1.0)    # 429 + Retry-After
    timeout_rate: float = Field(default=0.0, ge=0.0, le=1.0)       # sleep > client timeout
    latency_ms_min: int = Field(default=50, ge=0)
    latency_ms_max: int = Field(default=200, ge=0)
    retry_after_s: int = Field(default=1, ge=0)
    timeout_sleep_s: float = Field(default=7.0, ge=0.0)
    seed: int = 42

    @model_validator(mode="after")
    def _check(self) -> "MockConfig":
        if self.latency_ms_max < self.latency_ms_min:
            raise ValueError("latency_ms_max must be >= latency_ms_min")
        if self.failure_rate + self.rate_limit_rate + self.timeout_rate > 1.0 + 1e-9:
            raise ValueError("failure_rate + rate_limit_rate + timeout_rate must be <= 1")
        return self

    @classmethod
    def from_env(cls) -> "MockConfig":
        return cls(
            failure_rate=_f("MOCK_FAILURE_RATE", 0.0),
            rate_limit_rate=_f("MOCK_RATE_LIMIT_RATE", 0.0),
            timeout_rate=_f("MOCK_TIMEOUT_RATE", 0.0),
            latency_ms_min=_i("MOCK_LATENCY_MS_MIN", 50),
            latency_ms_max=_i("MOCK_LATENCY_MS_MAX", 200),
            retry_after_s=_i("MOCK_RETRY_AFTER_S", 1),
            timeout_sleep_s=_f("MOCK_TIMEOUT_SLEEP_S", _f("LLM_TIMEOUT_S", 5.0) + 2.0),
            seed=_i("MOCK_SEED", 42),
        )


class ConfigPatch(BaseModel):
    failure_rate: float | None = None
    rate_limit_rate: float | None = None
    timeout_rate: float | None = None
    latency_ms_min: int | None = None
    latency_ms_max: int | None = None
    retry_after_s: int | None = None
    timeout_sleep_s: float | None = None
    seed: int | None = None


class GenerateRequest(BaseModel):
    task_type: TaskType
    document: str
    job_id: str = ""


def _digest(document: str) -> bytes:
    return hashlib.sha256(document.encode("utf-8")).digest()


def deterministic_output(task_type: TaskType | str, document: str) -> dict[str, Any]:
    """Pure function of (task_type, document): same input -> same output."""
    tt = TaskType(task_type)
    h = _digest(document)
    words = document.split()
    if tt is TaskType.classify:
        return {
            "label": LABELS[h[0] % len(LABELS)],
            "confidence": round(0.5 + (h[1] / 255) * 0.49, 3),
        }
    if tt is TaskType.summarize:
        head = " ".join(words[:12])
        suffix = "..." if len(words) > 12 else ""
        return {"summary": f"Summary ({len(words)} words): {head}{suffix}"}
    # analyze
    uniq: list[str] = []
    for w in sorted({w.strip(".,;:!?\"'()").lower() for w in words}, key=lambda w: (-len(w), w)):
        if w and w not in uniq:
            uniq.append(w)
    return {
        "sentiment": SENTIMENTS[h[2] % len(SENTIMENTS)],
        "keywords": uniq[:5],
        "word_count": len(words),
    }


class MockState:
    def __init__(self, config: MockConfig) -> None:
        self.config = config
        self.rng = random.Random(config.seed)
        self.lock = asyncio.Lock()
        self.stats: dict[str, int] = {}

    def apply(self, patch: ConfigPatch) -> MockConfig:
        data = self.config.model_dump()
        data.update(patch.model_dump(exclude_none=True))
        new = MockConfig(**data)  # validates
        self.config = new
        if patch.seed is not None:
            self.rng = random.Random(new.seed)
        return new

    def count(self, outcome: str) -> None:
        self.stats[outcome] = self.stats.get(outcome, 0) + 1


def create_app(config: MockConfig | None = None) -> FastAPI:
    app = FastAPI(title="mock-llm")
    state = MockState(config or MockConfig.from_env())
    app.state.mock = state

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"status": "ok"}

    @app.get("/admin/config")
    async def get_config() -> dict:
        return state.config.model_dump()

    @app.post("/admin/config")
    async def set_config(patch: ConfigPatch):
        try:
            new = state.apply(patch)
        except ValueError as exc:
            return JSONResponse(status_code=422, content={"detail": str(exc)})
        return new.model_dump()

    @app.get("/admin/stats")
    async def get_stats() -> dict:
        return dict(state.stats)

    @app.post("/admin/stats/reset")
    async def reset_stats() -> dict:
        state.stats.clear()
        return {}

    @app.post("/v1/generate")
    async def generate(req: GenerateRequest):
        cfg = state.config
        if "POISON" in req.document:
            state.count("poison_422")
            return JSONResponse(status_code=422, content={"detail": "poison document"})

        async with state.lock:  # RNG draws stay deterministic in arrival order
            r = state.rng.random()
            latency_ms = state.rng.randint(cfg.latency_ms_min, cfg.latency_ms_max)

        started = time.perf_counter()
        if r < cfg.timeout_rate:
            state.count("timeout")
            await asyncio.sleep(cfg.timeout_sleep_s)
            return JSONResponse(status_code=504, content={"detail": "late response (simulated timeout)"})
        r -= cfg.timeout_rate
        if r < cfg.failure_rate:
            state.count("error_503")
            await asyncio.sleep(latency_ms / 1000 / 4)
            return JSONResponse(status_code=503, content={"detail": "simulated overload"})
        r -= cfg.failure_rate
        if r < cfg.rate_limit_rate:
            state.count("rate_limited_429")
            return JSONResponse(
                status_code=429,
                content={"detail": "simulated rate limit"},
                headers={"Retry-After": str(cfg.retry_after_s)},
            )

        await asyncio.sleep(latency_ms / 1000)
        state.count("ok")
        return {
            "output": deterministic_output(req.task_type, req.document),
            "model": MODEL_NAME,
            "latency_ms": int((time.perf_counter() - started) * 1000),
        }

    return app


app = create_app()
