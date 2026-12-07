# Experiment summary

Generated 2026-12-07 10:20:49 (full run). Per-experiment details: `results/<experiment>.json`.

| Experiment | Target | Measured | Result |
|---|---|---|---|
| exp1_idempotency | 100 concurrent identical requests -> exactly 1 job row, 1 enqueue | 1 row(s), 1 distinct id(s), 1 XADD(s), codes={200: 99, 201: 1} | PASS |
| exp2_no_loss | 1000 jobs submitted -> 0 lost (rows == 1000, all succeeded|dead_lettered) | 1000 rows, 1000/1000 terminal, lost=0 ({'succeeded': 1000}) | PASS |
| exp3_transient_failures | 20% transient LLM failures -> 100% eventually succeed | 500/500 succeeded; attempts dist={'1': 397, '2': 79, '3': 18, '4': 5, '5': 1}; observed failure rate=0.211 | PASS |
| exp4_worker_crash | kill 1 of 2 workers mid-processing -> its pending jobs reclaimed by the other, 0 lost | victim held 4 pending msgs (4 in 'processing'); reclaimed+succeeded by survivor: 4; all jobs: 300/300 succeeded | PASS |
| exp5_permanent_errors | POISON -> DLQ after 1 attempt; exhausted retries -> DLQ after max_attempts; DLQ count matches | poison 20/20 DLQ attempts={'1': 20}; exhausted 10/10 DLQ attempts={'3': 10}; normal 100/100 ok; dlq_len=30 | PASS |
| exp6_scaling | 2 workers vs 1: higher throughput, lower p95 latency | 1w: 29.206 jobs/s p95=12.106s \| 2w: 59.315 jobs/s p95=3.051s \| speedup x2.03 | PASS |
