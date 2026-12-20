"""Wallet reconciliation (B7): transfers move value, they never create or destroy it.

Three checks for the current RUN_ID:
  1. sum(balance) == sum(initial_balance) over all accounts,
  2. every transfer has exactly one DEBIT and one CREDIT of the transfer amount,
  3. every account: balance == initial_balance + credits - debits.
"""
from ..config import settings
from ..db import connect

BAD_TRANSFERS_SQL = """
SELECT t.transfer_id, t.amount, count(l.entry_id) AS entries,
       count(*) FILTER (WHERE l.direction='DEBIT') AS debits,
       count(*) FILTER (WHERE l.direction='CREDIT') AS credits,
       coalesce(sum(CASE WHEN l.direction='DEBIT' THEN l.amount ELSE -l.amount END), 0) AS net
FROM transfers t LEFT JOIN ledger_entries l USING (transfer_id)
WHERE t.run_id=%s
GROUP BY t.transfer_id, t.amount
HAVING count(l.entry_id) <> 2
    OR count(*) FILTER (WHERE l.direction='DEBIT') <> 1
    OR count(*) FILTER (WHERE l.direction='CREDIT') <> 1
    OR coalesce(sum(CASE WHEN l.direction='DEBIT' THEN l.amount ELSE -l.amount END), 0) <> 0
    OR bool_or(l.amount <> t.amount)
"""

ACCOUNT_DRIFT_SQL = """
SELECT a.account_id, a.owner_name, a.balance, a.initial_balance,
       a.initial_balance
         + coalesce(sum(l.amount) FILTER (WHERE l.direction='CREDIT'), 0)
         - coalesce(sum(l.amount) FILTER (WHERE l.direction='DEBIT'), 0) AS expected
FROM accounts a LEFT JOIN ledger_entries l USING (account_id)
WHERE a.run_id=%s
GROUP BY a.account_id, a.owner_name, a.balance, a.initial_balance
HAVING a.balance <> a.initial_balance
         + coalesce(sum(l.amount) FILTER (WHERE l.direction='CREDIT'), 0)
         - coalesce(sum(l.amount) FILTER (WHERE l.direction='DEBIT'), 0)
"""


def reconcile(run_id=None) -> dict:
    run_id = run_id or settings.run_id
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) AS accounts, coalesce(sum(balance),0) AS total_balance, "
                    "coalesce(sum(initial_balance),0) AS total_initial "
                    "FROM accounts WHERE run_id=%s", (run_id,))
        totals = cur.fetchone()
        cur.execute("SELECT count(*) AS transfers FROM transfers WHERE run_id=%s", (run_id,))
        transfers = cur.fetchone()["transfers"]
        cur.execute("SELECT count(*) AS entries FROM ledger_entries l "
                    "JOIN transfers t USING (transfer_id) WHERE t.run_id=%s", (run_id,))
        entries = cur.fetchone()["entries"]
        cur.execute(BAD_TRANSFERS_SQL, (run_id,))
        bad = [{k: str(v) for k, v in r.items()} for r in cur.fetchall()]
        cur.execute(ACCOUNT_DRIFT_SQL, (run_id,))
        drift = [{k: str(v) for k, v in r.items()} for r in cur.fetchall()]
    conserved = totals["total_balance"] == totals["total_initial"]
    return {
        "run_id": run_id,
        "accounts": totals["accounts"],
        "transfers": transfers,
        "ledger_entries": entries,
        "total_balance": f"{totals['total_balance']:.2f}",
        "total_initial": f"{totals['total_initial']:.2f}",
        "value_conserved": conserved,
        "unbalanced_transfers": bad,
        "account_drift": drift,
        "ok": conserved and not bad and not drift and entries == 2 * transfers,
    }
