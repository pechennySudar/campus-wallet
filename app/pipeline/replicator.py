"""Stage 2: the backup worker.

Poll for a PENDING backup job, claim it, then:
  1. stream the original and check its SHA-256 against the catalogue (first verification),
  2. copy it to backups/$RUN_ID/$FILE_ID/<name> and write <name>.sha256 beside it,
  3. read the backup and the sidecar back and check both again (second verification),
  4. mark the job VERIFIED and the file BACKED_UP.
"""
import logging
import time

from ..config import settings
from ..db import connect, init_db
from ..models.manifest import ChecksumDigest, ObjectKeys
from ..storage import copy_object, ensure_bucket, get_bytes, iter_object, put_bytes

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

    keys = ObjectKeys.for_file(row["run_id"], row["file_id"], row["original_name"])
    copy_object(row["original_key"], keys.backup)
    put_bytes(keys.backup_sidecar, original.sidecar(row["original_name"]), "text/plain")

    backup = ChecksumDigest.of_chunks(iter_object(keys.backup))
    if backup.sha256 != expected or backup.size_bytes != row["size_bytes"]:
        raise ValueError("Backup checksum differs from catalogue")
    if ChecksumDigest.parse_sidecar(get_bytes(keys.backup_sidecar)) != expected:
        raise ValueError("Backup .sha256 sidecar differs from catalogue")
    return keys.backup


def process_job(job):
    try:
        with connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT * FROM files WHERE file_id=%s", (job["file_id"],))
            row = cur.fetchone()
        if not row or not row["original_key"]:
            raise ValueError("Original object is not ready")
        backup_key = replicate(row)
        with connect() as conn, conn.cursor() as cur:
            # worker_id in the condition: only the current lease holder may complete the job.
            cur.execute(
                "UPDATE backup_jobs SET status='VERIFIED',last_error=NULL,"
                "lease_until=NULL,updated_at=now() "
                " WHERE job_id=%s AND worker_id=%s AND status='RUNNING'",
                (job["job_id"], settings.worker_id),
            )
            if cur.rowcount != 1:
                conn.rollback()
                log.warning("completion ignored, lease lost for job=%s", job["job_id"])
                return
            cur.execute("UPDATE files SET backup_key=%s,status='BACKED_UP',"
                        "updated_at=now() WHERE file_id=%s AND status='UPLOADED'",
                        (backup_key, row["file_id"]))
            conn.commit()
        log.info("[BACKUP-VERIFIED] file_id=%s job=%s attempts=%s sha256=%s key=%s",
                 row["file_id"], job["job_id"], job["attempts"], row["sha256"], backup_key)
    except Exception as exc:
        fail_job(job["job_id"], f"{type(exc).__name__}: {exc}")


def run_once() -> bool:
    job = claim_job()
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
