from fastapi.testclient import TestClient

from app.mock_llm.main import MockConfig, create_app, deterministic_output

FAST = dict(latency_ms_min=0, latency_ms_max=0)


def _tc(**cfg) -> TestClient:
    return TestClient(create_app(MockConfig(**{**FAST, **cfg})))


def _gen(tc, task_type="classify", document="The invoice was charged twice"):
    return tc.post("/v1/generate", json={"task_type": task_type, "document": document, "job_id": "j"})


def test_outputs_are_deterministic_per_task_type():
    tc1, tc2 = _tc(), _tc(seed=999)
    for tt, keys in [("classify", {"label", "confidence"}), ("summarize", {"summary"}),
                     ("analyze", {"sentiment", "keywords", "word_count"})]:
        r1, r2 = _gen(tc1, tt), _gen(tc2, tt)
        assert r1.status_code == r2.status_code == 200
        assert r1.json()["output"] == r2.json()["output"]
        assert set(r1.json()["output"]) == keys
        assert r1.json()["model"] == "mock-1"
    assert deterministic_output("analyze", "a b c")["word_count"] == 3


def test_poison_always_422_even_with_zero_failure_rate():
    tc = _tc()
    for _ in range(5):
        assert _gen(tc, document="this is POISON").status_code == 422


def test_failure_rate_one_gives_503():
    assert _gen(_tc(failure_rate=1.0)).status_code == 503


def test_rate_limit_gives_429_with_retry_after():
    r = _gen(_tc(rate_limit_rate=1.0, retry_after_s=3))
    assert r.status_code == 429 and r.headers["Retry-After"] == "3"


def test_timeout_sleeps_then_returns_non_200():
    r = _gen(_tc(timeout_rate=1.0, timeout_sleep_s=0.01))
    assert r.status_code == 504


def test_seeded_fault_sequence_is_reproducible():
    def seq():
        tc = _tc(failure_rate=0.5, seed=123)
        return [_gen(tc).status_code for _ in range(30)]

    a, b = seq(), seq()
    assert a == b and {200, 503} == set(a)


def test_admin_config_runtime_update_and_validation():
    tc = _tc()
    assert tc.get("/admin/config").json()["failure_rate"] == 0.0
    r = tc.post("/admin/config", json={"failure_rate": 1.0})
    assert r.status_code == 200 and r.json()["failure_rate"] == 1.0
    assert _gen(tc).status_code == 503
    assert tc.post("/admin/config", json={"failure_rate": 0.0}).status_code == 200
    assert _gen(tc).status_code == 200
    assert tc.post("/admin/config", json={"failure_rate": 0.7, "timeout_rate": 0.7}).status_code == 422
    assert tc.get("/admin/config").json()["timeout_rate"] == 0.0  # rejected patch not applied


def test_stats_and_healthz():
    tc = _tc()
    _gen(tc)
    _gen(tc, document="POISON")
    assert tc.get("/admin/stats").json() == {"ok": 1, "poison_422": 1}
    tc.post("/admin/stats/reset")
    assert tc.get("/admin/stats").json() == {}
    assert tc.get("/healthz").json() == {"status": "ok"}


def test_unknown_task_type_rejected():
    assert _gen(_tc(), task_type="translate").status_code == 422
