"""LLM backends. Use `create_llm_client(settings)`; failures raise TransientLLMError / PermanentLLMError."""
from __future__ import annotations

from app.common.config import Settings
from app.llm.base import LLMClient, LLMError, PermanentLLMError, TransientLLMError
from app.llm.mock_client import MockLLMClient
from app.llm.ollama_client import OllamaClient

__all__ = [
    "LLMClient",
    "LLMError",
    "MockLLMClient",
    "OllamaClient",
    "PermanentLLMError",
    "TransientLLMError",
    "create_llm_client",
]


def create_llm_client(settings: Settings) -> LLMClient:
    backend = settings.llm_backend.lower()
    if backend == "mock":
        return MockLLMClient(settings.mock_llm_url, settings.llm_timeout_s)
    if backend == "ollama":
        return OllamaClient(settings.ollama_url, settings.ollama_model, settings.llm_timeout_s)
    raise ValueError(f"unknown LLM_BACKEND {settings.llm_backend!r} (expected 'mock' or 'ollama')")
