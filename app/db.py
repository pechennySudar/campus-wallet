import logging
import random
import time
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from .config import settings

log = logging.getLogger("db")

# SQLSTATEs that mean "the transaction did not commit, try it again":
# 40001 serialization failure (YugabyteDB reports transaction conflicts this way),
# 40P01 deadlock detected.
RETRYABLE_SQLSTATES = {"40001", "40P01"}


def connect():
    # DATABASE_URL may list yb1,yb2,yb3: libpq tries them in order, so the API keeps
    # working while any one SQL endpoint is down. connect_timeout bounds each attempt.
    # statement_timeout makes a request fail honestly (HTTP 503) instead of hanging when
    # the Raft majority for a tablet is lost (B6, two nodes down).
    return psycopg.connect(settings.database_url, row_factory=dict_row,
                           connect_timeout=settings.db_connect_timeout,
                           options=f"-c statement_timeout={settings.db_statement_timeout_ms}")


def is_retryable(exc: Exception) -> bool:
    """True for a conflict/deadlock or a lost connection (node down, leader moving)."""
    if isinstance(exc, psycopg.OperationalError) and not isinstance(exc, psycopg.errors.QueryCanceled):
        return True
    return getattr(exc, "sqlstate", None) in RETRYABLE_SQLSTATES


def with_retry(fn, attempts=None, base_delay=0.05):
    """Run fn() again when it fails with a retryable error, with jittered backoff.

    Only use it for work that is safe to repeat. A wallet transfer is safe because the
    idempotency key is UNIQUE: if a commit actually succeeded before the connection
    dropped, the retry finds the existing transfer instead of posting a second one.
    """
    attempts = attempts or settings.db_retry_attempts
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except Exception as exc:
            if attempt == attempts or not is_retryable(exc):
                raise
            delay = base_delay * (2 ** (attempt - 1)) * (0.5 + random.random())
            log.warning("[DB-RETRY] attempt=%s/%s sqlstate=%s error=%s; retry in %.2fs",
                        attempt, attempts, getattr(exc, "sqlstate", None),
                        type(exc).__name__, delay)
            time.sleep(delay)


def column_exists(cur, table, column) -> bool:
    cur.execute("SELECT 1 FROM information_schema.columns "
                "WHERE table_name=%s AND column_name=%s", (table, column))
    return cur.fetchone() is not None


def migrate_endterm_catalogue(cur):
    """Upgrade a `files` table created by the endterm tag (keeps every row).

    The endterm table had no transfer_id and only allowed file_kind='UPLOAD' and no
    PENDING status. Receipts need all three.
    """
    if column_exists(cur, "files", "transfer_id"):
        return False
    cur.execute("ALTER TABLE files ADD COLUMN IF NOT EXISTS transfer_id UUID")
    cur.execute("ALTER TABLE files DROP CONSTRAINT IF EXISTS files_file_kind_check")
    cur.execute("ALTER TABLE files ADD CONSTRAINT files_file_kind_check "
                "CHECK (file_kind IN ('UPLOAD', 'RECEIPT'))")
    cur.execute("ALTER TABLE files DROP CONSTRAINT IF EXISTS files_status_check")
    cur.execute("ALTER TABLE files ADD CONSTRAINT files_status_check "
                "CHECK (status IN ('PENDING', 'UPLOADED', 'BACKED_UP', 'RESTORED'))")
    return True


def init_db():
    """Create or upgrade the schema. Retried because the API and two workers start
    together and concurrent DDL on YugabyteDB can fail with a catalog-version conflict."""
    schema = Path(__file__).with_name("schema.sql").read_text()

    def apply():
        with connect() as conn:
            with conn.cursor() as cur:
                cur.execute(schema)
                if migrate_endterm_catalogue(cur):
                    log.info("[SCHEMA-MIGRATED] files table upgraded for wallet receipts")
                # One receipt per transfer (created after the migration adds the column).
                cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS files_receipt_transfer_idx "
                            "ON files(transfer_id) WHERE transfer_id IS NOT NULL")
            conn.commit()

    for attempt in range(1, 11):
        try:
            apply()
            return
        except Exception as exc:
            if attempt == 10:
                raise
            log.warning("[SCHEMA-RETRY] attempt=%s error=%s: %s", attempt,
                        type(exc).__name__, str(exc).splitlines()[0] if str(exc) else "")
            time.sleep(1 + random.random() * 2)


def money(value) -> str:
    return f"{value:.2f}"
