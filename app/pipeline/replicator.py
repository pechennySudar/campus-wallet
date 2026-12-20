"""Stage 2: the backup worker (two of them run in the final topology).

Each loop: first write any pending wallet receipt (app/pipeline/receipts.py), then
claim one backup job with a lease and:
  1. stream the original and check its SHA-256 against the catalogue (first verification),
  2. copy it to backups/$RUN_ID/$FILE_ID/<name> and write <name>.sha256 beside it,
  3. read the backup and the sidecar back and check both again (second verification),
  4. mark the job VERIFIED and the file BACKED_UP.

Lease recovery (B5): a claim sets lease_until = now() + LEASE_SECONDS. A job that is
still RUNNING after its lease expired belongs to a worker that crashed or hung, so any
worker may claim it again (attempts + 1). Completion is conditional on worker_id, so a
stale worker that wakes up late cannot overwrite the newer owner's result.
"""
import logging
import time

from ..config import settings
from ..db import connect, init_db, with_retry
from ..models.manifest import ChecksumDigest, ObjectKeys
from ..storage import copy_object, ensure_bucket, get_bytes, iter_object, put_bytes
from .receipts import generate_one_receipt

log = logging.getLogger("replicator")
MAX_ATTEMPTS = 3


def claim_job():
    """Atomically move one PENDING (or lease-expired RUNNING) job to RUNNING for this worker."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            "WITH candidate AS ("
            " SELECT job_id FROM backup_jobs WHERE status='PENDING' "
            " OR (status='RUNNING' AND lease_until < now()) ORDER BY created_at LIMIT 1"
            ") UPDATE backup_jobs j SET status='RUNNING',worker_id=%s,"
            " lease_until=now()+(%s || ' seconds')::interval,attempts=j.attempts+1,updated_at=now() "
            " FROM candidate c WHERE j.job_id=c.job_id "
            " AND (j.status='PENDING' OR (j.status='RUNNING' AND j.lease_until<now())) "
            " RETURNING j.job_id,j.file_id,j.attempts",
            (settings.worker_id, str(settings.lease_seconds)),
        )
        row = cur.fetchone()
        conn.commit()
        return row


def fail_job(job_id, message):
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE backup_jobs SET status=CASE WHEN attempts<%s THEN 'PENDING' ELSE 'FAILED' END,"
            " last_error=%s,worker_id=NULL,lease_until=NULL,updated_at=now() "
            " WHERE job_id=%s AND worker_id=%s AND status='RUNNING'",
            (MAX_ATTEMPTS, message[:1000], job_id, settings.worker_id),
        )
        conn.commit()
    log.error("[BACKUP-FAILED] job=%s error=%s", job_id, message)


def replicate(row) -> str:
    """Copy one catalogued original to backups/ with two checksum verifications."""
    expected = row["sha256"]
    original = ChecksumDigest.of_chunks(iter_object(row["original_key"]))
    if original.sha256 != expected:
        raise ValueError("Original checksum differs from catalogue")
    if settings.worker_delay_seconds:  # B5 only: window to stop this worker mid-job
        log.info("[BACKUP-DELAY] sleeping %ss before copy file_id=%s",
                 settings.worker_delay_seconds, row["file_id"])
        time.sleep(settings.worker_delay_seconds)

    keys = ObjectKeys.for_file(row["run_id"], row["file_id"], row["original_name"])
    copy_object(row["original_key"], keys.backup)
    put_bytes(keys.backup_sidecar, original.sidecar(row["original_name"]), "text/plain")

    backup = ChecksumDigest.of_chunks(iter_object(keys.backup))
    if backup.sha256 != expected or backup.size_bytes != row["size_bytes"]:
        raise ValueError("Backup checksum differs from catalogue")
    if ChecksumDigest.parse_sidecar(get_bytes(keys.backup_sidecar)) != expected:
        raise ValueError("Backup .sha256 sidecar differs from catalogue")
    return keys.backup


def complete_job(job_id, worker_id, file_id, backup_key) -> bool:
    """Mark the job VERIFIED only if worker_id still owns it. Returns False if not."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE backup_jobs SET status='VERIFIED',last_error=NULL,"
            "lease_until=NULL,updated_at=now() "
            " WHERE job_id=%s AND worker_id=%s AND status='RUNNING'",
            (job_id, worker_id),
        )
        if cur.rowcount != 1:
            conn.rollback()
            return False
        cur.execute("UPDATE files SET backup_key=%s,status='BACKED_UP',"
                    "updated_at=now() WHERE file_id=%s AND status='UPLOADED'",
                    (backup_key, file_id))
        conn.commit()
        return True


def process_job(job):
    log.info("[BACKUP-CLAIMED] job=%s file_id=%s worker=%s attempts=%s lease=%ss",
             job["job_id"], job["file_id"], settings.worker_id, job["attempts"],
             settings.lease_seconds)
    try:
        with connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT * FROM files WHERE file_id=%s", (job["file_id"],))
            row = cur.fetchone()
        if not row or not row["original_key"]:
            raise ValueError("Original object is not ready")
        backup_key = replicate(row)
        if not complete_job(job["job_id"], settings.worker_id, row["file_id"], backup_key):
            log.warning("[LEASE-LOST] completion ignored: job=%s is no longer owned by %s",
                        job["job_id"], settings.worker_id)
            return
        log.info("[BACKUP-VERIFIED] file_id=%s job=%s worker=%s attempts=%s sha256=%s key=%s",
                 row["file_id"], job["job_id"], settings.worker_id, job["attempts"],
                 row["sha256"], backup_key)
    except Exception as exc:
        fail_job(job["job_id"], f"{type(exc).__name__}: {exc}")


def run_once() -> bool:
    if with_retry(generate_one_receipt):
        return True
    job = with_retry(claim_job)
    if not job:
        return False
    process_job(job)
    return True


def run():
    while True:  # wait for the database and bucket on a cold start
        try:
            init_db()
            if ensure_bucket():
                log.info("[BUCKET-PROVISIONED] bucket=%s (private)", settings.s3_bucket)
            break
        except Exception as exc:
            log.warning("waiting for dependencies: %s", exc)
            time.sleep(3)
    log.info("starting worker=%s run=%s bucket=%s", settings.worker_id, settings.run_id,
             settings.s3_bucket)
    while True:
        try:
            if not run_once():
                time.sleep(2)
        except Exception as exc:
            log.exception("worker loop error: %s", exc)
            time.sleep(3)
