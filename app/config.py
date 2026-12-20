import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv(
        "DATABASE_URL",
        "postgresql://yugabyte:yugabyte@yb1:5433/yugabyte",
    )
    s3_bucket: str = os.getenv("S3_BUCKET", "campus-wallet-files")
    s3_endpoint_url: str = os.getenv("S3_ENDPOINT_URL") or "http://localhost:9000"
    run_id: str = os.getenv("RUN_ID", "CWFB-DEFAULT-RUN")
    admin_token: str = os.getenv("ADMIN_TOKEN", "local-development-token")
    worker_id: str = os.getenv("WORKER_ID", "worker-1")
    lease_seconds: int = int(os.getenv("LEASE_SECONDS", "15"))
    # B5 experiment only: pause after claiming a job so the worker can be stopped mid-job.
    worker_delay_seconds: int = int(os.getenv("WORKER_DELAY_SECONDS", "0"))
    db_connect_timeout: int = int(os.getenv("DB_CONNECT_TIMEOUT", "5"))
    db_statement_timeout_ms: int = int(os.getenv("DB_STATEMENT_TIMEOUT_MS", "15000"))
    db_retry_attempts: int = int(os.getenv("DB_RETRY_ATTEMPTS", "6"))
    max_file_bytes: int = 5 * 1024 * 1024
    chunk_bytes: int = 8 * 1024


settings = Settings()
