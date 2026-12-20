"""Wallet data structures and the deterministic receipt format.

Receipt bytes depend only on committed database facts (run, transfer, accounts, amount,
ledger entries), never on time or randomness. A worker that crashes after writing the
receipt and retries writes the same key with byte-identical content.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Iterable
from uuid import UUID

RECEIPT_VERSION = 1


def money(value) -> str:
    return f"{Decimal(value):.2f}"


@dataclass(frozen=True)
class LedgerLine:
    account_id: UUID | str
    direction: str  # DEBIT or CREDIT
    amount: Decimal | str

    def public(self) -> dict:
        return {"account_id": str(self.account_id), "direction": self.direction,
                "amount": money(self.amount)}


def receipt_name(transfer_id) -> str:
    return f"receipt-{transfer_id}.json"


def receipt_key(run_id: str, transfer_id) -> str:
    """Deterministic S3 key: one transfer always maps to the same object."""
    return f"originals/{run_id}/receipts/{transfer_id}.json"


def build_receipt(transfer: dict, ledger: Iterable[LedgerLine]) -> bytes:
    lines = sorted((line.public() for line in ledger), key=lambda e: e["direction"])
    body = {
        "receipt_version": RECEIPT_VERSION,
        "run_id": transfer["run_id"],
        "transfer_id": str(transfer["transfer_id"]),
        "idempotency_key": transfer["idempotency_key"],
        "from_account": str(transfer["from_account"]),
        "to_account": str(transfer["to_account"]),
        "amount": money(transfer["amount"]),
        "ledger": lines,
    }
    return (json.dumps(body, sort_keys=True, indent=2) + "\n").encode()


def public_transfer(row: dict, receipt: dict | None = None) -> dict:
    return {
        "transfer_id": str(row["transfer_id"]),
        "run_id": row["run_id"],
        "idempotency_key": row["idempotency_key"],
        "from_account": str(row["from_account"]),
        "to_account": str(row["to_account"]),
        "amount": money(row["amount"]),
        "status": row["status"],
        "receipt": receipt,
    }


def public_account(row: dict) -> dict:
    return {"account_id": str(row["account_id"]), "owner_name": row["owner_name"],
            "balance": money(row["balance"]), "run_id": row["run_id"]}
