"""Wallet stage: the atomic, idempotent, double-entry transfer.

One database transaction does all of this, or none of it:
  1. look up the Idempotency-Key (a replay returns the first transfer, no new money moves),
  2. lock both account rows with SELECT ... FOR UPDATE in account_id order
     (same order for every request, so two transfers cannot deadlock each other),
  3. check the sender's balance (409 Insufficient balance if too low),
  4. debit the sender and credit the receiver,
  5. insert the transfer, one DEBIT and one CREDIT ledger entry,
  6. insert the PENDING receipt row in the file catalogue.
The receipt JSON itself is written later by a worker (app/pipeline/receipts.py), because
YugabyteDB and MinIO cannot commit atomically together.
"""
import logging
import uuid
from decimal import Decimal

import psycopg

from ..config import settings
from ..db import connect, with_retry
from ..models.manifest import ReceiptRecord
from ..models.wallet import public_transfer, receipt_name
from . import PipelineError

log = logging.getLogger("ledger")


def _receipt_for(cur, transfer_id):
    cur.execute("SELECT * FROM files WHERE transfer_id=%s", (transfer_id,))
    row = cur.fetchone()
    return ReceiptRecord.from_row(row).public() if row else None


def _find_by_key(cur, idempotency_key):
    cur.execute("SELECT * FROM transfers WHERE run_id=%s AND idempotency_key=%s",
                (settings.run_id, idempotency_key))
    return cur.fetchone()


def _replay(cur, existing, from_account, to_account, amount):
    """Same key again: return the original transfer. A different body is a client bug."""
    same = (existing["from_account"] == from_account and existing["to_account"] == to_account
            and Decimal(existing["amount"]) == Decimal(amount))
    if not same:
        raise PipelineError(422, "Idempotency-Key was already used for a different transfer")
    return public_transfer(existing, _receipt_for(cur, existing["transfer_id"]))


def get_transfer(transfer_id) -> dict:
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM transfers WHERE transfer_id=%s AND run_id=%s",
                    (transfer_id, settings.run_id))
        row = cur.fetchone()
        if not row:
            raise PipelineError(404, "Transfer not found")
        return public_transfer(row, _receipt_for(cur, transfer_id))


def _post_once(from_account, to_account, amount, idempotency_key):
    with connect() as conn, conn.cursor() as cur:
        existing = _find_by_key(cur, idempotency_key)
        if existing:
            return _replay(cur, existing, from_account, to_account, amount), False

        cur.execute("SELECT account_id,balance FROM accounts "
                    "WHERE account_id IN (%s,%s) AND run_id=%s "
                    "ORDER BY account_id FOR UPDATE",
                    (from_account, to_account, settings.run_id))
        rows = {r["account_id"]: r for r in cur.fetchall()}
        if len(rows) != 2:
            raise PipelineError(404, "Sender or receiver account not found")
        if rows[from_account]["balance"] < amount:
            raise PipelineError(409, "Insufficient balance")

        transfer_id, file_id = uuid.uuid4(), uuid.uuid4()
        try:
            cur.execute("UPDATE accounts SET balance=balance-%s WHERE account_id=%s",
                        (amount, from_account))
            cur.execute("UPDATE accounts SET balance=balance+%s WHERE account_id=%s",
                        (amount, to_account))
            cur.execute(
                "INSERT INTO transfers(transfer_id,run_id,idempotency_key,"
                "from_account,to_account,amount,status) "
                "VALUES (%s,%s,%s,%s,%s,%s,'RECEIPT_PENDING')",
                (transfer_id, settings.run_id, idempotency_key, from_account, to_account,
                 amount))
            for account_id, direction in ((from_account, "DEBIT"), (to_account, "CREDIT")):
                cur.execute("INSERT INTO ledger_entries(entry_id,transfer_id,account_id,"
                            "direction,amount) VALUES (%s,%s,%s,%s,%s)",
                            (uuid.uuid4(), transfer_id, account_id, direction, amount))
            cur.execute(
                "INSERT INTO files(file_id,run_id,owner_name,original_name,file_kind,"
                "transfer_id,status) VALUES (%s,%s,'wallet-service',%s,'RECEIPT',%s,'PENDING')",
                (file_id, settings.run_id, receipt_name(transfer_id), transfer_id))
            conn.commit()
        except psycopg.errors.UniqueViolation:
            # A concurrent request with the same key committed first: return its transfer.
            conn.rollback()
            existing = _find_by_key(cur, idempotency_key)
            if not existing:
                raise
            return _replay(cur, existing, from_account, to_account, amount), False

        cur.execute("SELECT * FROM transfers WHERE transfer_id=%s", (transfer_id,))
        result = public_transfer(cur.fetchone(), _receipt_for(cur, transfer_id))
    log.info("[TRANSFER-POSTED] transfer_id=%s key=%s from=%s to=%s amount=%s",
             transfer_id, idempotency_key, from_account, to_account, amount)
    return result, True


def post_transfer(from_account, to_account, amount, idempotency_key):
    """Returns (transfer, created). created=False means an idempotent replay."""
    if from_account == to_account:
        raise PipelineError(422, "Sender and receiver must be different")
    if not 3 <= len(idempotency_key or "") <= 100:
        raise PipelineError(422, "Idempotency-Key must contain 3-100 characters")
    return with_retry(lambda: _post_once(from_account, to_account, Decimal(amount),
                                         idempotency_key))


def ledger_for(transfer_id) -> list[dict]:
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT l.* FROM ledger_entries l JOIN transfers t USING(transfer_id) "
                    "WHERE l.transfer_id=%s AND t.run_id=%s ORDER BY l.direction",
                    (transfer_id, settings.run_id))
        rows = cur.fetchall()
    if not rows:
        raise PipelineError(404, "No ledger entries found")
    return [{"entry_id": str(r["entry_id"]), "transfer_id": str(r["transfer_id"]),
             "account_id": str(r["account_id"]), "direction": r["direction"],
             "amount": f"{r['amount']:.2f}"} for r in rows]
