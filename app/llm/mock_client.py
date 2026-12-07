"""HTTP client for the mock LLM service (app/mock_llm)."""
from __future__ import annotations

from typing import Any

import httpx

from app.llm.base import PermanentLLMError, TransientLLMError, error_for_status, validate_output


class MockLLMClient:
    def __init__(self, base_url: str, timeout_s: float, transport: httpx.AsyncBaseTransport | None = None):
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=httpx.Timeout(timeout_s),
            transport=transport,
        )

    async def generate(self, task_type: str, document: str, job_id: str) -> dict[str, Any]:
        try:
            resp = await self._client.post(
                "/v1/generate", json={"task_type": task_type, "document": document, "job_id": job_id}
            )
        except httpx.TimeoutException as exc:
            raise TransientLLMError(f"timeout: {type(exc).__name__}", is_timeout=True) from exc
        except httpx.TransportError as exc:  # connect errors, resets, protocol errors
            raise TransientLLMError(f"transport error: {type(exc).__name__}: {exc}") from exc

        err = error_for_status(resp.status_code, resp.text, resp.headers.get("Retry-After"))
        if err is not None:
            raise err
        try:
            payload = resp.json()
        except ValueError as exc:
            raise PermanentLLMError("response is not valid JSON") from exc
        if not isinstance(payload, dict) or "output" not in payload:
            raise PermanentLLMError("response missing 'output'")
        return validate_output(task_type, payload["output"])

    async def aclose(self) -> None:
        await self._client.aclose()
