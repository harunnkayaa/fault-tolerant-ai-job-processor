"""LLM client protocol, error taxonomy and pure helpers (no I/O)."""
from __future__ import annotations

import email.utils
import time
from typing import Any, Protocol, runtime_checkable


class LLMError(Exception):
    """Base class for all LLM call failures."""


class TransientLLMError(LLMError):
    """Retryable: timeouts, connection errors, 5xx, 429."""

    def __init__(self, message: str, *, retry_after_s: float | None = None, is_timeout: bool = False):
        super().__init__(message)
        self.retry_after_s = retry_after_s
        self.is_timeout = is_timeout


class PermanentLLMError(LLMError):
    """Not retryable: 4xx other than 429 (incl. 422 poison), unparseable/invalid output."""


@runtime_checkable
class LLMClient(Protocol):
    async def generate(self, task_type: str, document: str, job_id: str) -> dict[str, Any]:
        """Return the task output dict (shape per CONTRACT.md §5) or raise LLMError."""
        ...

    async def aclose(self) -> None: ...


def parse_retry_after(value: str | None, now: float | None = None) -> float | None:
    """Retry-After is either delta-seconds or an HTTP-date. Returns seconds (>=0) or None."""
    if not value:
        return None
    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if dt is None:
        return None
    now = time.time() if now is None else now
    return max(0.0, dt.timestamp() - now)


def error_for_status(status: int, body: str = "", retry_after: str | None = None) -> LLMError | None:
    """Map an HTTP status to an LLMError (None for 2xx)."""
    if 200 <= status < 300:
        return None
    snippet = body[:300]
    if status == 429:
        return TransientLLMError(f"rate limited (429): {snippet}", retry_after_s=parse_retry_after(retry_after))
    if status == 408 or status == 504:
        return TransientLLMError(f"upstream timeout ({status}): {snippet}", is_timeout=True)
    if status >= 500:
        return TransientLLMError(f"server error ({status}): {snippet}", retry_after_s=parse_retry_after(retry_after))
    return PermanentLLMError(f"client error ({status}): {snippet}")


def validate_output(task_type: str, output: Any) -> dict[str, Any]:
    """Check the output shape for a task type; raise PermanentLLMError if invalid."""
    if not isinstance(output, dict):
        raise PermanentLLMError(f"output is not an object: {type(output).__name__}")
    if task_type == "classify":
        label, conf = output.get("label"), output.get("confidence")
        if not isinstance(label, str) or not label:
            raise PermanentLLMError("classify output missing 'label'")
        if isinstance(conf, bool) or not isinstance(conf, (int, float)):
            raise PermanentLLMError("classify output missing numeric 'confidence'")
        return {"label": label, "confidence": float(conf)}
    if task_type == "summarize":
        summary = output.get("summary")
        if not isinstance(summary, str) or not summary:
            raise PermanentLLMError("summarize output missing 'summary'")
        return {"summary": summary}
    if task_type == "analyze":
        sentiment, keywords, wc = output.get("sentiment"), output.get("keywords"), output.get("word_count")
        if not isinstance(sentiment, str):
            raise PermanentLLMError("analyze output missing 'sentiment'")
        if not isinstance(keywords, list) or not all(isinstance(k, str) for k in keywords):
            raise PermanentLLMError("analyze output 'keywords' must be a list of strings")
        if isinstance(wc, bool) or not isinstance(wc, int):
            raise PermanentLLMError("analyze output missing int 'word_count'")
        return {"sentiment": sentiment, "keywords": keywords, "word_count": wc}
    raise PermanentLLMError(f"unknown task_type {task_type!r}")
