import asyncio
import json

import httpx
import pytest

from app.common.config import Settings
from app.llm import MockLLMClient, OllamaClient, create_llm_client
from app.llm.base import PermanentLLMError, TransientLLMError, error_for_status, parse_retry_after, validate_output
from app.llm.ollama_client import parse_model_text


def _client(handler) -> MockLLMClient:
    return MockLLMClient("http://mock", 1.0, transport=httpx.MockTransport(handler))


def _call(client, task_type="classify", document="hello world"):
    async def go():
        try:
            return await client.generate(task_type, document, "job-1")
        finally:
            await client.aclose()

    return asyncio.run(go())


def test_success_returns_validated_output():
    def h(req):
        body = json.loads(req.content)
        assert req.url.path == "/v1/generate" and body["job_id"] == "job-1"
        return httpx.Response(200, json={"output": {"label": "billing", "confidence": 0.9}, "model": "m"})

    assert _call(_client(h)) == {"label": "billing", "confidence": 0.9}


@pytest.mark.parametrize("status", [500, 502, 503])
def test_5xx_is_transient(status):
    with pytest.raises(TransientLLMError):
        _call(_client(lambda r: httpx.Response(status, text="boom")))


def test_429_is_transient_with_retry_after():
    with pytest.raises(TransientLLMError) as ei:
        _call(_client(lambda r: httpx.Response(429, headers={"Retry-After": "3"})))
    assert ei.value.retry_after_s == 3.0
    assert not ei.value.is_timeout


@pytest.mark.parametrize("status", [400, 404, 422])
def test_other_4xx_is_permanent(status):
    with pytest.raises(PermanentLLMError):
        _call(_client(lambda r: httpx.Response(status, json={"detail": "poison document"})))


def test_timeout_is_transient_timeout():
    def h(req):
        raise httpx.ReadTimeout("slow", request=req)

    with pytest.raises(TransientLLMError) as ei:
        _call(_client(h))
    assert ei.value.is_timeout


def test_connect_error_is_transient():
    def h(req):
        raise httpx.ConnectError("refused", request=req)

    with pytest.raises(TransientLLMError) as ei:
        _call(_client(h))
    assert not ei.value.is_timeout


def test_invalid_json_and_bad_shape_are_permanent():
    with pytest.raises(PermanentLLMError):
        _call(_client(lambda r: httpx.Response(200, text="not json")))
    with pytest.raises(PermanentLLMError):
        _call(_client(lambda r: httpx.Response(200, json={"output": {"summary": "x"}})))  # classify expected


def test_parse_retry_after():
    assert parse_retry_after(None) is None
    assert parse_retry_after("") is None
    assert parse_retry_after("2") == 2.0
    assert parse_retry_after("-5") == 0.0
    assert parse_retry_after("garbage") is None
    assert parse_retry_after("Wed, 21 Oct 2015 07:28:10 GMT", now=1445412480.0) == pytest.approx(10.0)


def test_error_for_status_mapping():
    assert error_for_status(200) is None
    assert isinstance(error_for_status(504), TransientLLMError) and error_for_status(504).is_timeout
    assert isinstance(error_for_status(401), PermanentLLMError)


def test_validate_output_shapes():
    assert validate_output("summarize", {"summary": "s"}) == {"summary": "s"}
    out = validate_output("analyze", {"sentiment": "neutral", "keywords": ["a"], "word_count": 3})
    assert out["word_count"] == 3
    with pytest.raises(PermanentLLMError):
        validate_output("analyze", {"sentiment": "neutral", "keywords": "a", "word_count": 3})
    with pytest.raises(PermanentLLMError):
        validate_output("classify", {"label": "x", "confidence": True})
    with pytest.raises(PermanentLLMError):
        validate_output("translate", {})


def test_ollama_parsing_best_effort():
    assert parse_model_text("classify", '{"label": "tech", "confidence": 0.7}', "d") == {
        "label": "tech", "confidence": 0.7}
    assert parse_model_text("summarize", "Just prose.", "d") == {"summary": "Just prose."}
    out = parse_model_text("analyze", 'sure: {"sentiment": "Positive", "keywords": "a, b"} ok', "one two three")
    assert out == {"sentiment": "positive", "keywords": ["a", "b"], "word_count": 3}
    with pytest.raises(PermanentLLMError):
        parse_model_text("classify", "no json here", "d")


def test_ollama_client_request_and_errors():
    def h(req):
        body = json.loads(req.content)
        assert req.url.path == "/api/generate" and body["stream"] is False and body["model"] == "tiny"
        return httpx.Response(200, json={"response": '{"summary": "short"}'})

    c = OllamaClient("http://ollama", "tiny", 1.0, transport=httpx.MockTransport(h))
    assert _call(c, "summarize") == {"summary": "short"}
    c = OllamaClient("http://ollama", "tiny", 1.0, transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    with pytest.raises(TransientLLMError):
        _call(c, "summarize")


def test_factory():
    assert isinstance(create_llm_client(Settings(llm_backend="mock")), MockLLMClient)
    assert isinstance(create_llm_client(Settings(llm_backend="ollama")), OllamaClient)
    with pytest.raises(ValueError):
        create_llm_client(Settings(llm_backend="nope"))
