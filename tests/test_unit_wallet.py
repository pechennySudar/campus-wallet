"""Pure unit tests for the receipt format and retry rules (no database or MinIO)."""
import json
import uuid
from decimal import Decimal

import psycopg

from app.db import is_retryable
from app.models.wallet import LedgerLine, build_receipt, money, receipt_key

T = {"run_id": "cw-test", "transfer_id": uuid.UUID(int=7), "idempotency_key": "pay-1",
     "from_account": uuid.UUID(int=1), "to_account": uuid.UUID(int=2), "amount": Decimal("25")}
LEDGER = [LedgerLine(uuid.UUID(int=1), "DEBIT", Decimal("25")),
          LedgerLine(uuid.UUID(int=2), "CREDIT", Decimal("25.00"))]


def test_receipt_bytes_are_deterministic_and_order_independent():
    assert build_receipt(T, LEDGER) == build_receipt(T, list(reversed(LEDGER)))


def test_receipt_contents():
    body = json.loads(build_receipt(T, LEDGER))
    assert body["run_id"] == "cw-test" and body["amount"] == "25.00"
    assert [e["direction"] for e in body["ledger"]] == ["CREDIT", "DEBIT"]
    assert {e["amount"] for e in body["ledger"]} == {"25.00"}


def test_receipt_key_depends_only_on_run_and_transfer():
    assert receipt_key("r", T["transfer_id"]) == f"originals/r/receipts/{T['transfer_id']}.json"


def test_money_format():
    assert money(Decimal("1")) == "1.00" and money("0.5") == "0.50"


class FakeError(Exception):
    def __init__(self, sqlstate):
        self.sqlstate = sqlstate


def test_retry_classification():
    assert is_retryable(FakeError("40001")) and is_retryable(FakeError("40P01"))
    assert not is_retryable(FakeError("23505"))  # unique violation is handled, not retried
    assert is_retryable(psycopg.OperationalError("connection lost"))
    assert not is_retryable(psycopg.errors.QueryCanceled("statement timeout"))
