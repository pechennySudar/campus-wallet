-- Endterm catalogue only. Wallet tables (accounts, transfers, ledger) belong to Part B.
CREATE TABLE IF NOT EXISTS files (
    file_id UUID PRIMARY KEY,
    run_id TEXT NOT NULL,
    owner_name TEXT NOT NULL,
    original_name TEXT NOT NULL,
    file_kind TEXT NOT NULL CHECK (file_kind IN ('UPLOAD')),
    original_key TEXT,
    backup_key TEXT,
    restored_key TEXT,
    sha256 TEXT,
    size_bytes BIGINT,
    status TEXT NOT NULL CHECK (status IN ('UPLOADED', 'BACKED_UP', 'RESTORED')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS backup_jobs (
    job_id UUID PRIMARY KEY,
    file_id UUID NOT NULL UNIQUE REFERENCES files(file_id),
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'RUNNING', 'VERIFIED', 'FAILED')),
    worker_id TEXT,
    attempts INT NOT NULL DEFAULT 0,
    lease_until TIMESTAMPTZ,
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS backup_jobs_status_idx ON backup_jobs(status, created_at);

-- One row per restore attempt, including blocked attempts (integrity alerts).
CREATE TABLE IF NOT EXISTS recovery_audit (
    audit_id UUID PRIMARY KEY,
    file_id UUID NOT NULL REFERENCES files(file_id),
    run_id TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('RESTORED', 'BLOCKED')),
    original_present BOOLEAN NOT NULL,
    expected_sha256 TEXT NOT NULL,
    observed_sha256 TEXT,
    detail TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS recovery_audit_file_idx ON recovery_audit(file_id);
