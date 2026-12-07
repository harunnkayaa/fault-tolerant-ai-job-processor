"""Optional real-model backend: Ollama POST /api/generate (stream=false).

The model is asked for JSON; parsing is best-effort and normalised into the same output
shapes as the mock (CONTRACT.md §5). Output that cannot be coerced -> PermanentLLMError.
"""
from __future__ import annotations

import json
import re
from typing import Any

import httpx

from app.llm.base import PermanentLLMError, TransientLLMError, error_for_status, validate_output

PROMPTS = {
    "classify": (
        "Classify the document into one short category label. Respond ONLY with JSON "
        '{"label": "<label>", "confidence": <number between 0 and 1>}.'
    ),
    "summarize": 'Summarize the document in 1-3 sentences. Respond ONLY with JSON {"summary": "<text>"}.',
    "analyze": (
        "Analyze the document. Respond ONLY with JSON "
        '{"sentiment": "positive|neutral|negative", "keywords": ["<up to 5 keywords>"]}.'
    ),
}

_JSON_OBJ = re.compile(r"\{.*\}", re.DOTALL)


def parse_model_text(task_type: str, text: str, document: str) -> dict[str, Any]:
    """Best-effort conversion of raw model text into the task's output dict."""
    data: Any = None
    try:
        data = json.loads(text)
    except ValueError:
        m = _JSON_OBJ.search(text)
        if m:
            try:
                data = json.loads(m.group(0))
            except ValueError:
                data = None
    if not isinstance(data, dict):
        if task_type == "summarize" and text.strip():
            data = {"summary": text.strip()}
        else:
            raise PermanentLLMError(f"unparseable model output: {text[:200]!r}")

    if task_type == "classify" and "confidence" not in data and isinstance(data.get("label"), str):
        data["confidence"] = 0.5
    if task_type == "analyze":
        data["word_count"] = len(document.split())  # computed locally; models count badly
        kws = data.get("keywords")
        if isinstance(kws, str):
            data["keywords"] = [k.strip() for k in kws.split(",") if k.strip()]
        elif isinstance(kws, list):
            data["keywords"] = [str(k) for k in kws][:5]
        if isinstance(data.get("sentiment"), str):
            data["sentiment"] = data["sentiment"].strip().lower()
    return validate_output(task_type, data)


class OllamaClient:
    def __init__(self, base_url: str, model: str, timeout_s: float, transport: httpx.AsyncBaseTransport | None = None):
        self._model = model
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"), timeout=httpx.Timeout(timeout_s), transport=transport
        )

    async def generate(self, task_type: str, document: str, job_id: str) -> dict[str, Any]:
        if task_type not in PROMPTS:
            raise PermanentLLMError(f"unknown task_type {task_type!r}")
        body = {
            "model": self._model,
            "prompt": f"{PROMPTS[task_type]}\n\nDocument:\n{document}",
            "stream": False,
            "format": "json",
        }
        try:
            resp = await self._client.post("/api/generate", json=body)
        except httpx.TimeoutException as exc:
            raise TransientLLMError(f"timeout: {type(exc).__name__}", is_timeout=True) from exc
        except httpx.TransportError as exc:
            raise TransientLLMError(f"transport error: {type(exc).__name__}: {exc}") from exc
        err = error_for_status(resp.status_code, resp.text, resp.headers.get("Retry-After"))
        if err is not None:
            raise err
        try:
            text = resp.json().get("response", "")
        except (ValueError, AttributeError) as exc:
            raise PermanentLLMError("ollama response is not valid JSON") from exc
        return parse_model_text(task_type, text, document)

    async def aclose(self) -> None:
        await self._client.aclose()
