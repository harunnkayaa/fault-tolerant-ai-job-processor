#!/usr/bin/env python3
"""Run every experiment in order and write results/SUMMARY.md.

    python scripts/experiments/run_all.py            # full sizes
    python scripts/experiments/run_all.py --smoke    # small N for a quick check
    python scripts/experiments/run_all.py --only exp1 exp5
"""
from __future__ import annotations

import argparse
import sys
import time
import traceback

from _base import _lib

import exp1_idempotency as e1
import exp2_no_loss as e2
import exp3_transient_failures as e3
import exp4_worker_crash as e4
import exp5_permanent_errors as e5
import exp6_scaling as e6

# (module, full kwargs, smoke kwargs)
PLAN = [
    (e1, {"n": 100}, {"n": 100}),
    (e2, {"n": 1000}, {"n": 50}),
    (e3, {"n": 500}, {"n": 40}),
    (e4, {"n": 300}, {"n": 60}),
    (e5, {"n": 100}, {"n": 10, "poison": 5, "exhaust": 3}),
    (e6, {"n": 500}, {"n": 60}),
]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--smoke", action="store_true")
    ap.add_argument("--only", nargs="*", default=None, help="prefixes like exp1 exp4")
    args = ap.parse_args()
    if not _lib.api_reachable():
        sys.exit(f"API not reachable at {_lib.API_URL}; run `make up` first")
    rows = []
    for mod, full, smoke in PLAN:
        if args.only and not any(mod.NAME.startswith(p) for p in args.only):
            continue
        print(f"\n=== {mod.NAME} ===")
        try:
            r = mod.run(**(smoke if args.smoke else full))
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            r = {"experiment": mod.NAME, "target": mod.TARGET, "measured": f"ERROR: {exc!r}", "passed": False}
            _lib.write_result(mod.NAME, r)
        rows.append(r)
    _lib.reset_state()
    lines = [
        "# Experiment summary", "",
        f"Generated {time.strftime('%Y-%m-%d %H:%M:%S')} ({'smoke' if args.smoke else 'full'} run). "
        "Per-experiment details: `results/<experiment>.json`.", "",
        "| Experiment | Target | Measured | Result |", "|---|---|---|---|",
    ]
    for r in rows:
        measured = str(r["measured"]).replace("|", "\\|")
        lines.append(f"| {r['experiment']} | {r['target']} | {measured} | {'PASS' if r['passed'] else 'FAIL'} |")
    (_lib.RESULTS / "SUMMARY.md").write_text("\n".join(lines) + "\n")
    print("\n" + "\n".join(lines))
    sys.exit(0 if all(r["passed"] for r in rows) else 1)


if __name__ == "__main__":
    main()
