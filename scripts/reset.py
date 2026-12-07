#!/usr/bin/env python3
"""Reset experiment state: TRUNCATE jobs/job_attempts, clear jobs:stream/jobs:dlq/jobs:retry
(keeping the consumer group), and restore the mock LLM baseline config. Never FLUSHALL."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _lib import reset_state  # noqa: E402

if __name__ == "__main__":
    reset_state(mock="--no-mock" not in sys.argv)
    print("reset ok")
