"""Pure retry/DLQ policy (no I/O) — unit tested in tests/unit/test_worker_policy.py."""
from __future__ import annotations

import random
from dataclasses import dataclass
from enum import Enum

from app.llm.base import PermanentLLMError, TransientLLMError


class Action(str, Enum):
    SUCCEED = "succeed"
    RETRY = "retry"
    DEAD_LETTER = "dead_letter"


# Values of job_attempts.outcome (schema CHECK constraint)
OUTCOME_SUCCEEDED = "succeeded"
OUTCOME_TRANSIENT = "transient_error"
OUTCOME_PERMANENT = "permanent_error"
OUTCOME_TIMEOUT = "timeout"


def backoff_ms(
    attempt: int,
    base_ms: int,
    max_ms: int,
    *,
    retry_after_s: float | None = None,
    rng: random.Random | None = None,
    jitter_ratio: float = 0.5,
) -> int:
    """Delay before the retry that follows failed attempt number `attempt` (1-based).

    delay = min(max_ms, base_ms * 2**(attempt-1)) + uniform(0, jitter_ratio * that)
    A server-provided Retry-After wins if it is larger.
    """
    attempt = max(1, attempt)
    exp = min(max_ms, base_ms * (2 ** min(attempt - 1, 40)))
    r = rng if rng is not None else random
    delay = exp + r.uniform(0, jitter_ratio * exp)
    if retry_after_s is not None:
        delay = max(delay, retry_after_s * 1000.0)
    return int(delay)


def classify_error(exc: BaseException) -> str:
    """Map an exception from the LLM call to a job_attempts.outcome value."""
    if isinstance(exc, TransientLLMError):
        return OUTCOME_TIMEOUT if exc.is_timeout else OUTCOME_TRANSIENT
    if isinstance(exc, PermanentLLMError):
        return OUTCOME_PERMANENT
    # Unknown/unexpected errors (bugs, odd library exceptions) are treated as transient so a
    # bounded number of retries happens; max_attempts still sends them to the DLQ eventually.
    return OUTCOME_TRANSIENT


def decide(outcome: str, attempts: int, max_attempts: int) -> Action:
    """attempts = number of attempts started so far (including the current one)."""
    if outcome == OUTCOME_SUCCEEDED:
        return Action.SUCCEED
    if outcome == OUTCOME_PERMANENT:
        return Action.DEAD_LETTER
    if attempts < max_attempts:
        return Action.RETRY
    return Action.DEAD_LETTER


def budget_exhausted_before_call(attempts: int, max_attempts: int) -> bool:
    """True when the attempt counter already exceeds the budget at attempt start.

    Happens only when earlier attempts never finished (worker crashed / killed mid-job) and the
    message was reclaimed via XAUTOCLAIM: the job goes straight to the DLQ without calling the LLM.
    This bounds 'poison pills that crash workers'.
    """
    return attempts > max_attempts


def stuck_retry_threshold_ms(retry_max_delay_ms: int, reconcile_after_s: int) -> int:
    """CONTRACT §4.7 (v1.1): a 'retrying' job untouched for longer than this, with no member in
    jobs:retry, has lost its scheduled retry and must be re-enqueued by the reconciler."""
    return int(retry_max_delay_ms) + int(reconcile_after_s) * 1000


def lost_retry_ids(ids: list, scores: list) -> list:
    """Given candidate job ids and their ZSCOREs in jobs:retry (same order), return the ids
    whose score is missing (None), i.e. whose retry entry Redis no longer has."""
    if len(ids) != len(scores):
        raise ValueError("ids and scores must have the same length")
    return [i for i, sc in zip(ids, scores) if sc is None]


@dataclass(frozen=True)
class AttemptResult:
    outcome: str
    action: Action
    error: str | None = None
    retry_delay_ms: int | None = None
