"""Experiment plumbing: every experiment module defines NAME, TARGET and run(**kw) -> dict
with at least {"measured": str, "passed": bool}. `main(module)` adds a CLI (--n) and writes
results/<NAME>.json."""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # scripts/ -> _lib
import _lib  # noqa: E402,F401


def finish(name: str, target: str, result: dict, started: float) -> dict:
    result = {"experiment": name, "target": target, **result,
              "duration_s": round(time.time() - started, 1),
              "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    path = _lib.write_result(name, result)
    flag = "PASS" if result["passed"] else "FAIL"
    print(f"[{flag}] {name}: {result['measured']}  (target: {target})  -> {path.relative_to(_lib.ROOT)}")
    return result


def cli(run, default_n: int, extra=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=default_n, help="number of jobs (small N = smoke run)")
    if extra:
        extra(ap)
    args = ap.parse_args()
    if not _lib.api_reachable():
        sys.exit(f"API not reachable at {_lib.API_URL}; run `make up` first")
    res = run(**vars(args))
    sys.exit(0 if res["passed"] else 1)
