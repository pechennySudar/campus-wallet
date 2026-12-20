"""Receipt stage (runs in the backup workers): turn a PENDING receipt row into a JSON
object in MinIO and queue its backup job.

Crash safety: the S3 key and the JSON bytes are deterministic (app/models/wallet.py).
If a worker dies after the PUT but before the database commit, the next worker writes
the same bytes to the same key and then commits. No second transfer is ever created,
because this stage only reads the wallet tables.
"""
import logging
import uuid

from ..config import settings
from ..db import connect
from ..models.wallet import LedgerLine, build_receipt, receipt_key
from ..storage import put_bytes

log = logging.getLogger("receipts")


def generate_one_receipt() -> bool:
    """Write one pending receipt. Returns True if there was one to process."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT f.file_id,t.* FROM files f JOIN transfers t ON t.transfer_id=f.transfer_id "
            "WHERE f.file_kind='RECEIPT' AND f.original_key IS NULL AND f.run_id=%s "
            "ORDER BY f.created_at LIMIT 1", (settings.run_id,))
        row = cur.fetchone()
        if not row:
            return False
        cur.execute("SELECT account_id,direction,amount FROM ledger_entries "
                    "WHERE transfer_id=%s ORDER BY direction", (row["transfer_id"],))
        ledger = [LedgerLine(e["account_id"], e["direction"], e["amount"])
                  for e in cur.fetchall()]

        data = build_receipt(row, ledger)
        key = receipt_key(row["run_id"], row["transfer_id"])
        digest = put_bytes(key, data, "application/json")

        cur.execute("UPDATE files SET original_key=%s,sha256=%s,size_bytes=%s,"
                    "status='UPLOADED',updated_at=now() "
                    "WHERE file_id=%s AND original_key IS NULL",
                    (key, digest, len(data), row["file_id"]))
        if cur.rowcount != 1:  # another worker finished the same receipt first
            conn.rollback()
            return True
        cur.execute("INSERT INTO backup_jobs(job_id,file_id,status) VALUES (%s,%s,'PENDING') "
                    "ON CONFLICT (file_id) DO NOTHING", (uuid.uuid4(), row["file_id"]))
        cur.execute("UPDATE transfers SET status='RECEIPT_READY' WHERE transfer_id=%s",
                    (row["transfer_id"],))
        conn.commit()
    log.info("[RECEIPT-GENERATED] transfer_id=%s file_id=%s sha256=%s key=%s worker=%s",
             row["transfer_id"], row["file_id"], digest, key, settings.worker_id)
    return True
