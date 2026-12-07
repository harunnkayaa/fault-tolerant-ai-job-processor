#!/usr/bin/env python3
"""Submit documents from data/documents.jsonl to the running API.

    python scripts/seed.py --n 100
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _lib import API_URL, load_documents, submit_many  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=None)
    ap.add_argument("--file", type=Path, default=None)
    ap.add_argument("--concurrency", type=int, default=50)
    args = ap.parse_args()
    docs = load_documents(args.file, args.n)
    t0 = time.perf_counter()
    res = asyncio.run(submit_many(docs, concurrency=args.concurrency, key_prefix=f"seed-{int(time.time())}"))
    dt = time.perf_counter() - t0
    codes = collections.Counter(r["status_code"] for r in res)
    print(f"submitted {len(res)} docs to {API_URL} in {dt:.1f}s ({len(res)/dt:.0f}/s) status codes={dict(codes)}")


if __name__ == "__main__":
    main()
