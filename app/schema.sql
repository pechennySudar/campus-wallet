-- Campus Wallet final schema. Every statement is idempotent (IF NOT EXISTS), so the API
-- and both workers can run it on every start. Databases created by the endterm version
-- are upgraded in place by app/db.py (migrate_endterm_catalogue), keeping their data.

-- File catalogue: ordinary uploads (endterm) and wallet receipts (final).
CREATE TABLE IF NOT EXISTS files (
    file_id UUID PRIMARY KEY,
    run_id TEXT NOT NULL,
    owner_name TEXT NOT NULL,
    original_name TEXT NOT NULL,
    file_kind TEXT NOT NULL CONSTRAINT files_file_kind_check
        CHECK (file_kind IN ('UPLOAD', 'RECEIPT')),
    transfer_id UUID,
    original_key TEXT,
    backup_key TEXT,
    restored_key TEXT,
    sha256 TEXT,
    size_bytes BIGINT,
    -- PENDING = receipt row committed with the transfer, JSON not written to S3 yet.
    status TEXT NOT NULL CONSTRAINT files_status_check
        CHECK (status IN ('PENDING', 'UPLOADED', 'BACKED_UP', 'RESTORED')),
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

-- Wallet ---------------------------------------------------------------------------
-- balance >= 0 is a second guard: even if the application check were removed,
-- the database would refuse an overdraft and roll the transfer back.
CREATE TABLE IF NOT EXISTS accounts (
    account_id UUID PRIMARY KEY,
    run_id TEXT NOT NULL,
    owner_name TEXT NOT NULL,
    balance NUMERIC(14,2) NOT NULL CHECK (balance >= 0),
    -- Kept so reconciliation can prove balance = initial + credits - debits per account.
    initial_balance NUMERIC(14,2) NOT NULL CHECK (initial_balance >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE(run_id, owner_name)
);

CREATE TABLE IF NOT EXISTS transfers (
    transfer_id UUID PRIMARY KEY,
    run_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    from_account UUID NOT NULL REFERENCES accounts(account_id),
    to_account UUID NOT NULL REFERENCES accounts(account_id),
    amount NUMERIC(14,2) NOT NULL CHECK (amount > 0),
    status TEXT NOT NULL CHECK (status IN ('POSTED', 'RECEIPT_PENDING', 'RECEIPT_READY')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- The idempotency guarantee lives in the database, not only in application code.
    UNIQUE(run_id, idempotency_key),
    CHECK (from_account <> to_account)
);

CREATE TABLE IF NOT EXISTS ledger_entries (
    entry_id UUID PRIMARY KEY,
    transfer_id UUID NOT NULL REFERENCES transfers(transfer_id),
    account_id UUID NOT NULL REFERENCES accounts(account_id),
    direction TEXT NOT NULL CHECK (direction IN ('DEBIT', 'CREDIT')),
    amount NUMERIC(14,2) NOT NULL CHECK (amount > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- At most one DEBIT and one CREDIT per transfer.
    UNIQUE(transfer_id, direction)
);

CREATE INDEX IF NOT EXISTS ledger_transfer_idx ON ledger_entries(transfer_id);
CREATE INDEX IF NOT EXISTS ledger_account_idx ON ledger_entries(account_id);
