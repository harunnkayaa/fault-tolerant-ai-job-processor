-- Single source of truth for the database schema. Idempotent: safe to run many times.

CREATE TABLE IF NOT EXISTS jobs (
    id               UUID PRIMARY KEY,
    idempotency_key  TEXT NOT NULL UNIQUE,
    request_hash     TEXT NOT NULL,              -- sha256 of canonical request body
    task_type        TEXT NOT NULL CHECK (task_type IN ('classify', 'summarize', 'analyze')),
    document         TEXT NOT NULL,
    status           TEXT NOT NULL CHECK (status IN
                        ('queued', 'processing', 'retrying', 'succeeded', 'dead_lettered')),
    attempts         INT  NOT NULL DEFAULT 0,    -- incremented when a worker STARTS an attempt
    max_attempts     INT  NOT NULL,
    result           JSONB,
    last_error       TEXT,
    worker_id        TEXT,                       -- last worker that touched the job
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    enqueued_at      TIMESTAMPTZ,                -- set after a successful XADD; NULL => reconciler re-enqueues
    started_at       TIMESTAMPTZ,                -- first attempt start
    finished_at      TIMESTAMPTZ                 -- terminal state reached
);

CREATE INDEX IF NOT EXISTS jobs_status_idx ON jobs (status);
CREATE INDEX IF NOT EXISTS jobs_unenqueued_idx ON jobs (created_at) WHERE enqueued_at IS NULL;

CREATE TABLE IF NOT EXISTS job_attempts (
    id          BIGSERIAL PRIMARY KEY,
    job_id      UUID NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    attempt     INT  NOT NULL,
    worker_id   TEXT NOT NULL,
    outcome     TEXT NOT NULL CHECK (outcome IN
                   ('succeeded', 'transient_error', 'permanent_error', 'timeout')),
    error       TEXT,
    latency_ms  INT  NOT NULL,
    started_at  TIMESTAMPTZ NOT NULL,
    finished_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS job_attempts_job_idx ON job_attempts (job_id);
