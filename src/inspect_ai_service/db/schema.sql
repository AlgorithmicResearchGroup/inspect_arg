CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    project TEXT NOT NULL,
    queue_name TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    display_name TEXT,
    owner TEXT,
    submitted_by TEXT,
    created_from TEXT,
    tags_json TEXT NOT NULL DEFAULT '[]',
    created_at TIMESTAMP NOT NULL,
    updated_at TIMESTAMP NOT NULL,
    spec_json TEXT NOT NULL
);

ALTER TABLE runs ADD COLUMN IF NOT EXISTS owner TEXT;
ALTER TABLE runs ADD COLUMN IF NOT EXISTS submitted_by TEXT;
ALTER TABLE runs ADD COLUMN IF NOT EXISTS created_from TEXT;
ALTER TABLE runs ADD COLUMN IF NOT EXISTS tags_json TEXT NOT NULL DEFAULT '[]';

CREATE INDEX IF NOT EXISTS runs_queue_idx ON runs (status, queue_name, priority DESC, created_at ASC);
CREATE INDEX IF NOT EXISTS runs_project_idx ON runs (project, created_at DESC);

CREATE TABLE IF NOT EXISTS run_attempts (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    attempt_number INTEGER NOT NULL,
    status TEXT NOT NULL,
    worker_id TEXT,
    started_at TIMESTAMP,
    heartbeat_at TIMESTAMP,
    completed_at TIMESTAMP,
    log_uri TEXT
);

CREATE INDEX IF NOT EXISTS run_attempts_run_idx ON run_attempts (run_id, attempt_number ASC);
CREATE INDEX IF NOT EXISTS run_attempts_worker_idx ON run_attempts (worker_id, status);

CREATE TABLE IF NOT EXISTS workers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    status TEXT NOT NULL,
    last_heartbeat_at TIMESTAMP,
    labels_json TEXT NOT NULL DEFAULT '{}',
    capabilities_json TEXT NOT NULL DEFAULT '{}',
    concurrency_limit INTEGER NOT NULL DEFAULT 1,
    active_attempts INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS run_events (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    attempt_id TEXT REFERENCES run_attempts(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    ts TIMESTAMP NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS run_events_attempt_idx ON run_events (attempt_id, seq ASC);

CREATE TABLE IF NOT EXISTS run_artifacts (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    attempt_id TEXT REFERENCES run_attempts(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    uri TEXT NOT NULL,
    content_type TEXT,
    size_bytes BIGINT
);

CREATE INDEX IF NOT EXISTS run_artifacts_run_idx ON run_artifacts (run_id, kind);
