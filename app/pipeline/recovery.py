"""Stage 3: restore a file from its verified backup.

1. Load the catalogue row; a VERIFIED backup job is required.
2. Detect whether the original is still in originals/ (recorded, not required).
3. Pre-restore check: hash the backup and compare it with the catalogue AND the
   .sha256 sidecar. Any mismatch blocks the restore and raises an integrity alert.
4. Write the verified bytes to restored/$RUN_ID/$FILE_ID/<name>, read them back,
   and hash them again before marking the file RESTORED.
Every attempt, blocked or not, is written to recovery_audit.
"""
import logging
import uuid

from ..config import settings
from ..db import connect
from ..models.manifest import ChecksumDigest, ObjectKeys, ReceiptRecord, RecoveryAuditEntry
from ..storage import delete_object, get_bytes, is_missing, iter_object, object_exists, put_bytes
from . import PipelineError

log = logging.getLogger("recovery")


def record_audit(entry: RecoveryAuditEntry):
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO recovery_audit(audit_id,file_id,run_id,outcome,original_present,"
            "expected_sha256,observed_sha256,detail) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (uuid.uuid4(), entry.file_id, entry.run_id, entry.outcome, entry.original_present,
             entry.expected_sha256, entry.observed_sha256, entry.detail),
        )
        conn.commit()


def load_for_restore(file_id) -> ReceiptRecord:
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT f.*,j.status AS job_status FROM files f "
                    "JOIN backup_jobs j ON j.file_id=f.file_id "
                    "WHERE f.file_id=%s AND f.run_id=%s", (file_id, settings.run_id))
        row = cur.fetchone()
    if not row:
        raise PipelineError(404, "File or backup job not found")
    if row["job_status"] != "VERIFIED" or not row["backup_key"]:
        raise PipelineError(409, "A verified backup is required")
    return ReceiptRecord.from_row(row)


def block(record, original_present, observed, detail):
    record_audit(RecoveryAuditEntry(record.file_id, record.run_id, "BLOCKED", original_present,
                                    record.sha256, observed, detail))
    log.error("[INTEGRITY-ALERT] file_id=%s expected=%s observed=%s detail=%s",
              record.file_id, record.sha256, observed, detail)
    raise PipelineError(409, f"Backup integrity check failed: {detail}; restore blocked")


def verified_backup_bytes(record: ReceiptRecord, original_present: bool) -> bytes:
    sidecar_key = record.backup_key + ".sha256"
    try:
        chunks = list(iter_object(record.backup_key))
    except Exception as exc:
        if is_missing(exc):
            block(record, original_present, None, "backup object is missing")
        raise
    observed = ChecksumDigest.of_chunks(chunks)
    if observed.sha256 != record.sha256:
        block(record, original_present, observed.sha256, "backup hash differs from catalogue")
    try:
        sidecar = ChecksumDigest.parse_sidecar(get_bytes(sidecar_key))
    except ValueError:
        block(record, original_present, observed.sha256, "backup .sha256 sidecar is malformed")
    except Exception as exc:
        if is_missing(exc):
            block(record, original_present, observed.sha256, "backup .sha256 sidecar is missing")
        raise
    if sidecar != record.sha256:
        block(record, original_present, observed.sha256, "backup .sha256 sidecar differs")
    return b"".join(chunks)


def restore(file_id) -> dict:
    record = load_for_restore(file_id)
    keys = ObjectKeys.for_file(record.run_id, record.file_id, record.original_name)
    original_present = object_exists(record.original_key)
    if not original_present:
        log.warning("[LOSS-DETECTED] file_id=%s missing=%s", record.file_id, record.original_key)

    data = verified_backup_bytes(record, original_present)
    put_bytes(keys.restored, data)
    restored = ChecksumDigest.of_chunks(iter_object(keys.restored))
    if restored.sha256 != record.sha256:
        delete_object(keys.restored)
        block(record, original_present, restored.sha256, "restored copy failed read-back check")

    with connect() as conn, conn.cursor() as cur:
        cur.execute("UPDATE files SET restored_key=%s,status='RESTORED',"
                    "updated_at=now() WHERE file_id=%s", (keys.restored, record.file_id))
        conn.commit()
    record_audit(RecoveryAuditEntry(record.file_id, record.run_id, "RESTORED", original_present,
                                    record.sha256, restored.sha256, "byte-identical restore"))
    log.info("[RESTORE-COMPLETE] file_id=%s sha256=%s original_present=%s key=%s",
             record.file_id, restored.sha256, original_present, keys.restored)
    return {"file_id": str(record.file_id), "status": "RESTORED", "restored_key": keys.restored,
            "sha256": record.sha256, "original_present": original_present,
            "run_id": record.run_id}


def audit_trail(file_id) -> list[dict]:
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM recovery_audit WHERE file_id=%s AND run_id=%s "
                    "ORDER BY created_at", (file_id, settings.run_id))
        rows = cur.fetchall()
    return [RecoveryAuditEntry(r["file_id"], r["run_id"], r["outcome"], r["original_present"],
                               r["expected_sha256"], r["observed_sha256"], r["detail"],
                               r["created_at"]).public() for r in rows]
