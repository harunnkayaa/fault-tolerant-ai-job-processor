import random

from app.llm.base import PermanentLLMError, TransientLLMError
from app.worker.policy import (
    OUTCOME_PERMANENT,
    OUTCOME_SUCCEEDED,
    OUTCOME_TIMEOUT,
    OUTCOME_TRANSIENT,
    Action,
    backoff_ms,
    budget_exhausted_before_call,
    classify_error,
    decide,
)


def test_backoff_grows_exponentially_without_jitter():
    vals = [backoff_ms(a, 500, 30_000, jitter_ratio=0) for a in range(1, 6)]
    assert vals == [500, 1000, 2000, 4000, 8000]


def test_backoff_capped_at_max_plus_jitter():
    rng = random.Random(1)
    for attempt in (7, 10, 50, 1000):
        d = backoff_ms(attempt, 500, 30_000, rng=rng)
        assert 30_000 <= d <= 45_000


def test_backoff_jitter_bounds_and_spread():
    rng = random.Random(7)
    vals = [backoff_ms(3, 500, 30_000, rng=rng) for _ in range(200)]
    assert all(2000 <= v <= 3000 for v in vals)
    assert len(set(vals)) > 50  # jitter actually spreads retries


def test_backoff_respects_larger_retry_after():
    assert backoff_ms(1, 500, 30_000, retry_after_s=5, jitter_ratio=0) == 5000
    # smaller Retry-After does not shorten the exponential delay
    assert backoff_ms(4, 500, 30_000, retry_after_s=1, jitter_ratio=0) == 4000


def test_backoff_attempt_zero_treated_as_one():
    assert backoff_ms(0, 500, 30_000, jitter_ratio=0) == 500


def test_classify_error():
    assert classify_error(TransientLLMError("x")) == OUTCOME_TRANSIENT
    assert classify_error(TransientLLMError("x", is_timeout=True)) == OUTCOME_TIMEOUT
    assert classify_error(PermanentLLMError("x")) == OUTCOME_PERMANENT
    assert classify_error(RuntimeError("bug")) == OUTCOME_TRANSIENT


def test_decide_success():
    assert decide(OUTCOME_SUCCEEDED, 4, 4) is Action.SUCCEED


def test_decide_transient_retries_until_budget():
    assert decide(OUTCOME_TRANSIENT, 1, 4) is Action.RETRY
    assert decide(OUTCOME_TIMEOUT, 3, 4) is Action.RETRY
    assert decide(OUTCOME_TRANSIENT, 4, 4) is Action.DEAD_LETTER
    assert decide(OUTCOME_TIMEOUT, 5, 4) is Action.DEAD_LETTER


def test_decide_permanent_always_dlq():
    assert decide(OUTCOME_PERMANENT, 1, 4) is Action.DEAD_LETTER


def test_single_attempt_budget():
    assert decide(OUTCOME_TRANSIENT, 1, 1) is Action.DEAD_LETTER


def test_budget_exhausted_before_call_only_after_abandoned_attempts():
    assert not budget_exhausted_before_call(4, 4)  # last allowed attempt still runs
    assert budget_exhausted_before_call(5, 4)


def test_stuck_retry_threshold_ms():
    from app.worker.policy import stuck_retry_threshold_ms

    assert stuck_retry_threshold_ms(30_000, 10) == 40_000
    assert stuck_retry_threshold_ms(2_000, 2) == 4_000


def test_lost_retry_ids_selects_missing_scores():
    import pytest

    from app.worker.policy import lost_retry_ids

    assert lost_retry_ids(["a", "b", "c"], [123.0, None, 0.0]) == ["b"]  # score 0.0 is present, not lost
    assert lost_retry_ids([], []) == []
    with pytest.raises(ValueError):
        lost_retry_ids(["a"], [])
