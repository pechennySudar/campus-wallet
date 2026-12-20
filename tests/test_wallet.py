"""Final-project wallet tests against the running stack (B2-B4, B7).

    docker compose exec api pytest -q tests/test_wallet.py
"""
import hashlib
import json
import os
import threading
import time
import uuid
from decimal import Decimal

import boto3
import httpx
import pytest

BASE = os.getenv("API_URL", "http://localhost:8000")
TOKEN = os.environ["ADMIN_TOKEN"]
RUN_ID = os.environ["RUN_ID"]
BUCKET = os.environ["S3_BUCKET"]
HEADERS = {"X-Admin-Token": TOKEN}
client = httpx.Client(base_url=BASE, timeout=60)
s3 = boto3.client("s3", endpoint_url=os.getenv("S3_ENDPOINT_URL") or "http://localhost:9000")


def account(name, balance):
    r = client.post("/accounts", json={"owner_name": f"{name}-{uuid.uuid4()}",
                                       "initial_balance": str(balance)}, headers=HEADERS)
    assert r.status_code == 201, r.text
    return r.json()["account_id"]


def balance(account_id):
    return Decimal(client.get(f"/accounts/{account_id}").json()["balance"])


def transfer(sender, receiver, amount, key=None, http=None):
    return (http or client).post(
        "/transfers", json={"from_account": sender, "to_account": receiver, "amount": str(amount)},
        headers={**HEADERS, "Idempotency-Key": key or f"t-{uuid.uuid4()}"})


def concurrently(*calls):
    """Start every call at the same instant (barrier) and return their responses."""
    barrier, results = threading.Barrier(len(calls)), [None] * len(calls)

    def run(i, fn):
        http = httpx.Client(base_url=BASE, timeout=60)
        barrier.wait()
        results[i] = fn(http)

    threads = [threading.Thread(target=run, args=(i, fn)) for i, fn in enumerate(calls)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


def wait_backed_up(file_id, seconds=60):
    deadline = time.time() + seconds
    while time.time() < deadline:
        body = client.get(f"/files/{file_id}").json()
        if body["file"]["status"] == "BACKED_UP" and body["backup_job"]["status"] == "VERIFIED":
            return body
        time.sleep(1)
    pytest.fail(f"receipt {file_id} not backed up in {seconds}s")


def test_transfer_moves_exact_amount_and_writes_one_debit_one_credit():
    alice, bob = account("alice", "1000.00"), account("bob", "100.00")
    r = transfer(alice, bob, "25.00")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["run_id"] == RUN_ID and body["amount"] == "25.00"
    assert balance(alice) == Decimal("975.00") and balance(bob) == Decimal("125.00")
    entries = client.get(f"/ledger/{body['transfer_id']}").json()
    assert sorted((e["direction"], e["account_id"], e["amount"]) for e in entries) == [
        ("CREDIT", bob, "25.00"), ("DEBIT", alice, "25.00")]
    assert body["receipt"]["file_kind"] == "RECEIPT"


def test_failed_transfer_changes_nothing():
    poor, rich = account("poor", "10.00"), account("rich", "0.00")
    assert transfer(poor, rich, "10.01").status_code == 409
    assert balance(poor) == Decimal("10.00") and balance(rich) == Decimal("0.00")
    assert transfer(poor, str(uuid.uuid4()), "1.00").status_code == 404
    assert transfer(poor, poor, "1.00").status_code == 422
    assert transfer(poor, rich, "-1").status_code == 422
    assert balance(poor) == Decimal("10.00")


def test_replayed_key_returns_same_transfer_and_moves_money_once():
    a, b = account("idem-a", "100.00"), account("idem-b", "0.00")
    key = f"pay-{RUN_ID}-{uuid.uuid4()}"
    first, second, third = (transfer(a, b, "25.00", key) for _ in range(3))
    assert first.status_code == 201
    assert second.status_code == 200 and third.status_code == 200
    assert first.json()["transfer_id"] == second.json()["transfer_id"] == third.json()["transfer_id"]
    assert balance(a) == Decimal("75.00") and balance(b) == Decimal("25.00")
    assert len(client.get(f"/ledger/{first.json()['transfer_id']}").json()) == 2


def test_same_key_with_different_body_is_rejected():
    a, b = account("reuse-a", "100.00"), account("reuse-b", "0.00")
    key = f"reuse-{uuid.uuid4()}"
    assert transfer(a, b, "5.00", key).status_code == 201
    assert transfer(a, b, "6.00", key).status_code == 422
    assert balance(a) == Decimal("95.00")


def test_concurrent_same_key_creates_one_transfer():
    a, b = account("dup-a", "100.00"), account("dup-b", "0.00")
    key = f"dup-{uuid.uuid4()}"
    responses = concurrently(*[lambda h: transfer(a, b, "10.00", key, h)] * 4)
    assert all(r.status_code in (200, 201) for r in responses), [r.text for r in responses]
    assert len({r.json()["transfer_id"] for r in responses}) == 1
    assert sorted(r.status_code for r in responses).count(201) == 1
    assert balance(a) == Decimal("90.00")


def test_last_balance_race_cannot_overdraw():
    """B3: two different keys each try to send 80.00 out of 100.00 at the same time."""
    poor = account("race-poor", "100.00")
    r1, r2 = account("race-r1", "0.00"), account("race-r2", "0.00")
    a, b = concurrently(lambda h: transfer(poor, r1, "80.00", f"race-A-{uuid.uuid4()}", h),
                        lambda h: transfer(poor, r2, "80.00", f"race-B-{uuid.uuid4()}", h))
    assert sorted([a.status_code, b.status_code]) == [201, 409], (a.text, b.text)
    loser = a if a.status_code == 409 else b
    assert loser.json()["detail"] == "Insufficient balance"
    assert balance(poor) == Decimal("20.00")
    assert balance(r1) + balance(r2) == Decimal("80.00")


def test_receipt_is_deterministic_backed_up_and_restorable():
    """B4: receipt JSON has RUN_ID, transfer, accounts, amount, two ledger entries."""
    a, b = account("rcpt-a", "50.00"), account("rcpt-b", "0.00")
    body = transfer(a, b, "12.34").json()
    file_id = body["receipt"]["file_id"]
    details = wait_backed_up(file_id)
    assert client.get(f"/transfers/{body['transfer_id']}").json()["status"] == "RECEIPT_READY"

    original = client.get(f"/files/{file_id}/download/original").content
    backup = client.get(f"/files/{file_id}/download/backup").content
    assert original == backup
    assert hashlib.sha256(original).hexdigest() == details["file"]["sha256"]
    receipt = json.loads(original)
    assert receipt["run_id"] == RUN_ID and receipt["transfer_id"] == body["transfer_id"]
    assert receipt["from_account"] == a and receipt["to_account"] == b
    assert receipt["amount"] == "12.34"
    assert [(e["direction"], e["amount"]) for e in receipt["ledger"]] == [
        ("CREDIT", "12.34"), ("DEBIT", "12.34")]

    # Determinism: rebuilding the receipt from the database gives the same bytes.
    from app.models.wallet import LedgerLine, build_receipt
    ledger = client.get(f"/ledger/{body['transfer_id']}").json()
    rebuilt = build_receipt({**body, "run_id": RUN_ID},
                            [LedgerLine(e["account_id"], e["direction"], e["amount"])
                             for e in ledger])
    assert rebuilt == original

    # Lose the original receipt object and restore it from the verified backup.
    key = f"originals/{RUN_ID}/receipts/{body['transfer_id']}.json"
    s3.delete_object(Bucket=BUCKET, Key=key)
    restored = client.post(f"/files/{file_id}/restore", headers=HEADERS)
    assert restored.status_code == 200, restored.text
    assert restored.json()["original_present"] is False
    assert client.get(f"/files/{file_id}/download/restored").content == original


def test_reconciliation_is_clean():
    """B7: value is conserved and every transfer has one DEBIT and one CREDIT."""
    result = client.get("/wallet/reconciliation").json()
    assert result["run_id"] == RUN_ID
    assert result["value_conserved"] is True, result
    assert result["unbalanced_transfers"] == [], result
    assert result["account_drift"] == [], result
    assert result["ledger_entries"] == 2 * result["transfers"]
    assert result["ok"] is True
