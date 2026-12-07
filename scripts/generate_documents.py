#!/usr/bin/env python3
"""Generate synthetic documents for experiments.

    python scripts/generate_documents.py                    # data/documents.jsonl, 1000 docs, no poison
    python scripts/generate_documents.py --poison 10 --out data/poison.jsonl

Each line: {"id": "doc-0001", "task_type": "classify|summarize|analyze", "document": "..."}.
Deterministic (seeded). The token POISON appears only when --poison N > 0 (mock LLM -> always 422).
"""
from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

TOPICS = {
    "billing": ["invoice", "refund", "charge", "payment", "subscription", "receipt", "credit", "overdue"],
    "shipping": ["package", "delivery", "courier", "tracking", "warehouse", "delayed", "address", "parcel"],
    "technical": ["error", "crash", "login", "password", "server", "timeout", "update", "browser"],
    "product": ["feature", "quality", "design", "battery", "screen", "size", "colour", "warranty"],
    "account": ["profile", "email", "settings", "privacy", "verification", "username", "security", "delete"],
}
TONES = {
    "positive": ["great", "excellent", "happy", "fast", "helpful", "love", "smooth", "recommend"],
    "negative": ["terrible", "angry", "slow", "broken", "disappointed", "worst", "useless", "frustrated"],
    "neutral": ["noticed", "wondering", "received", "checked", "asked", "mentioned", "reviewed", "saw"],
}
FILLER = ["the", "a", "my", "our", "this", "that", "was", "is", "and", "but", "with", "for", "after",
          "before", "today", "yesterday", "again", "still", "very", "quite", "customer", "team", "order"]
TASKS = ["classify", "summarize", "analyze"]
# length buckets in words: short / medium / long
LENGTHS = [((8, 30), 0.4), ((30, 150), 0.4), ((150, 600), 0.2)]


def sentence(rng: random.Random, topic: str, tone: str) -> str:
    n = rng.randint(6, 16)
    words = []
    for _ in range(n):
        r = rng.random()
        if r < 0.25:
            words.append(rng.choice(TOPICS[topic]))
        elif r < 0.4:
            words.append(rng.choice(TONES[tone]))
        else:
            words.append(rng.choice(FILLER))
    s = " ".join(words)
    return s[0].upper() + s[1:] + rng.choice([".", ".", ".", "!", "?"])


def make_doc(rng: random.Random) -> str:
    (lo, hi), = rng.choices([b for b, _ in LENGTHS], weights=[w for _, w in LENGTHS])
    target = rng.randint(lo, hi)
    topic = rng.choice(list(TOPICS))
    tone = rng.choice(list(TONES))
    out: list[str] = []
    count = 0
    while count < target:
        s = sentence(rng, topic, tone)
        out.append(s)
        count += len(s.split())
    return " ".join(out)


def generate(n: int, seed: int, poison: int) -> list[dict]:
    rng = random.Random(seed)
    poison_idx = set(rng.sample(range(n), poison)) if poison else set()
    docs = []
    for i in range(n):
        text = make_doc(rng)
        if i in poison_idx:
            words = text.split()
            words.insert(rng.randint(0, len(words)), "POISON")
            text = " ".join(words)
        docs.append({"id": f"doc-{i:04d}", "task_type": rng.choice(TASKS), "document": text})
    return docs


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--n", type=int, default=1000)
    ap.add_argument("--seed", type=int, default=1337)
    ap.add_argument("--poison", type=int, default=0, help="number of documents containing the POISON token")
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "documents.jsonl")
    args = ap.parse_args()
    docs = generate(args.n, args.seed, args.poison)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w") as f:
        for d in docs:
            f.write(json.dumps(d) + "\n")
    lens = sorted(len(d["document"].split()) for d in docs)
    by_task = {t: sum(d["task_type"] == t for d in docs) for t in TASKS}
    n_poison = sum("POISON" in d["document"] for d in docs)
    print(f"wrote {len(docs)} docs -> {args.out} | tasks={by_task} | words min/median/max="
          f"{lens[0]}/{lens[len(lens)//2]}/{lens[-1]} | poison={n_poison}")


if __name__ == "__main__":
    main()
