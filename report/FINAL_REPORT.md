# Campus Wallet: Receipts, Backup and Distributed Recovery — Final Report

| | |
|---|---|
| Student | Zhanbulatov Ali |
| Course | CSS4004 Distributed and Cloud Computing, final project |
| RUN_ID | `cw-final-01` |
| Repository / tag | https://github.com/pechennySudar/campus-wallet, tags `final-release` (lab handout) and `final` (course page) on the same commit, commit 8 of the final history. Code under test `948d124`; experiment scripts `e2e6f07`; raw evidence `5cf02b3` |
| Endterm basis | tag `endterm-pre-defense`, RUN_ID `cw-endterm-02` |
| Host | Windows PC, WSL2 Ubuntu (kernel `6.18.58.1-microsoft-standard-WSL2`), 32 CPUs, 7.6 GiB RAM for Docker; Docker `29.9.3`, Compose `v5.7.1` (Docker Desktop, WSL2 backend) |
| Run | 2026-12-20, about 18:15–18:55 UTC+5 (evidence timestamps are in UTC) |

> Every number in this report comes from my own run on 2026-12-20 and is in `evidence/final/`;
> nothing is copied from another run. Screenshots of the same run are in `evidence/screenshots/`
> (09–18; 01–08 are the endterm run).
>
> **Environment change.** The endterm ran on an Ubuntu VirtualBox VM. That VM broke before the
> final run, so I moved to Windows + WSL2 Ubuntu + Docker Desktop. The endterm database volumes
> were not migrated: the final run started on fresh volumes, and the endterm evidence stays in Git
> (tag `endterm-pre-defense`).

## 1. Problem and scope

The Campus Wallet stores simulated student credits. A transfer must move money atomically
and exactly once, even when a client retries, two clients compete for the last balance,
a worker crashes or a database node fails. Every transfer produces a receipt that must be
stored, backed up with a verified checksum and restorable. The endterm file backup and
recovery subsystem (Part A) has to keep working inside the integrated system.

Final topology, all local on one machine through Docker Compose (`--profile cluster`):
three YugabyteDB nodes `yb1–yb3` (image `2026.1.3.2-b1`, replication factor 3), MinIO
(`RELEASE.2025-10-15T17-29-55Z`, one private bucket), the FastAPI service and two backup
workers.

## 2. Architecture

```
client ─► api (FastAPI) ─── one SQL transaction ───► YugabyteDB yb1|yb2|yb3 (RF 3, Raft per tablet)
             │                                         accounts, transfers, ledger_entries,
             │ uploads: chunked SHA-256 ─► MinIO       files, backup_jobs, recovery_audit
             ▼                    originals/ backups/ restored/   (one private bucket)
backup-worker-1 / backup-worker-2
   PENDING receipt row ─► deterministic JSON ─► originals/$RUN_ID/receipts/<transfer>.json
   claim job with lease ─► verify original ─► copy + .sha256 sidecar ─► read back, verify ─► VERIFIED
restore: verify backup + sidecar ─► restored/... ─► verify again ─► RESTORED
```

The code is organised as pipeline stages: `app/pipeline/ledger.py` (transfer),
`receipts.py` (receipt generation), `replicator.py` (backup with lease), `recovery.py`
(restore), `reconcile.py` (B7), `ingest.py` (uploads). The API connects with a multi-host
URL `yb1:5433,yb2:5433,yb3:5433` so libpq falls through to the next node if one SQL
endpoint is down. Workers and API create or upgrade the schema on start; an endterm
database is migrated in place (new `transfer_id` column, `RECEIPT` kind, `PENDING` status)
without losing rows.

## 3. Design decisions

### 3.1 Atomic double-entry transfer (B2)

`POST /transfers` runs one transaction (`app/pipeline/ledger.py`):

1. look up `(run_id, idempotency_key)`; if it exists, return that transfer (§3.2);
2. `SELECT … FROM accounts WHERE account_id IN (a, b) ORDER BY account_id FOR UPDATE`;
3. if the sender's balance is below the amount → `409 Insufficient balance`;
4. `UPDATE` sender `balance - amount`, receiver `balance + amount`;
5. `INSERT` the transfer (`RECEIPT_PENDING`), one `DEBIT` and one `CREDIT` ledger entry;
6. `INSERT` the receipt catalogue row (`file_kind='RECEIPT'`, `status='PENDING'`);
7. `COMMIT`. Any exception before the commit rolls everything back.

Database constraints back up the code: `balance >= 0`, `amount > 0`,
`from_account <> to_account`, `UNIQUE(transfer_id, direction)` (at most one DEBIT and one
CREDIT), `UNIQUE(run_id, idempotency_key)` and one receipt per transfer (unique index on
`files.transfer_id`). I added `accounts.initial_balance` so reconciliation can prove every
account balance from its ledger.

### 3.2 Idempotency (B3)

The key is stored in a UNIQUE column, so the guarantee is in the database, not only in
application memory. Replay with the same body returns the original transfer with HTTP 200
(the first call returns 201); the same key with a different body returns 422, because
silently returning the old transfer would hide a client bug. If two requests with the same
key race, one insert wins and the other gets a unique violation, rolls back and returns
the winner's transfer. Retrying after a lost connection is safe for the same reason: if
the first commit actually happened, the retry finds it.

### 3.3 Concurrency control (B3)

Both account rows are locked with `FOR UPDATE` in `account_id` order. The balance check
happens after the lock, so two transfers from the same account are serialised: the second
one sees the first one's debit. Ordering the locks the same way for every request
prevents A→B / B→A deadlocks. The code does not rely on a particular isolation level: the
`FOR UPDATE` locks do the serialising (I did not save `SHOW yb_effective_transaction_isolation_level`
in this run, so I do not quote a measured value). Conflicts
that YugabyteDB still reports as `40001`/`40P01`, and lost connections, are retried with
jittered backoff up to 6 times (`app/db.py: with_retry`). A unique violation is not
retried; it is handled as an idempotent replay.

### 3.4 Deterministic receipts and the DB/S3 boundary (B4)

YugabyteDB and MinIO cannot commit together. The transfer and its `PENDING` receipt row
commit in the database; a worker then builds the JSON from committed facts only
(run, transfer, accounts, amount, ledger entries sorted by direction; `sort_keys`, fixed
indentation, no timestamps) and writes it to `originals/$RUN_ID/receipts/<transfer_id>.json`.
If a worker crashes between the S3 write and the database update, the next worker writes
the same bytes to the same key: the operation is idempotent and never touches money. The
catalogue update is conditional (`WHERE original_key IS NULL`), so two workers cannot both
register it. The receipt then enters the endterm backup pipeline unchanged.

### 3.5 Worker leases (B5)

A claim sets `status='RUNNING', worker_id, lease_until = now() + LEASE_SECONDS,
attempts = attempts + 1` in one conditional `UPDATE … RETURNING`. Any worker may claim a
`PENDING` job or a `RUNNING` job whose lease expired. Completion is
`UPDATE … WHERE job_id = ? AND worker_id = me AND status = 'RUNNING'`: a worker that was
paused past its lease and wakes up late updates 0 rows and logs `[LEASE-LOST]` instead of
overwriting the new owner's result. After 3 failed attempts a job becomes `FAILED`.

### 3.6 Honest failure

`statement_timeout` (15 s) and `connect_timeout` (5 s) bound every request. Without a Raft
majority the API answers `503 Database unavailable`, never a fake success.

## 4. Raft in YugabyteDB

Each table is split into tablets; with RF 3 each tablet has three replicas (one per node)
that form a Raft group with its own leader. There is no single database leader: leaders
are spread over the nodes, and the YB-Master group (also three, Raft) keeps metadata.
A write commits when a majority (2 of 3) has it. If a leader's node stops, the followers
stop receiving heartbeats and elect a new leader among themselves; with one node down every
tablet still has a majority. With two nodes down, tablets have one replica out of three and
cannot elect a leader or commit writes. `yb_servers()` shows membership; tablet leaders
come from `yb-admin list_tablets` and the UI Tablets view (port 15433).

## 5. Experiments and results

### 5.1 B1 — three-node cluster

`docker compose --profile cluster up -d --build` created 7 services and 4 volumes
(screenshot `09_b1_compose_up.png`). `/health` returns `{"status":"ok","run_id":"cw-final-01"}`;
`yb_servers()` lists `yb1, yb2, yb3` as `primary`; `yugabyted status` shows Replication Factor `3`
(`10_b1_cluster.png`, `b6/yugabyted_status.txt`). `yb-admin list_all_masters` shows yb1 LEADER
and yb2, yb3 FOLLOWER. Baseline tablet leaders for the 5 wallet/catalogue tables
(`b6/leaders_0_baseline.txt`): **yb1: 0, yb2: 3, yb3: 2**, so leadership is spread over
nodes and there is no single database leader. YugabyteDB UI on port 15433: `[SCREENSHOT b1_ui.png]`.

On the first start the API log shows one `[SCHEMA-RETRY] … SerializationFailure: schema version
mismatch` (worker and API created the schema at the same time); the retry in `app/db.py` handled
it and the API became healthy.

### 5.2 B2–B4 — wallet, idempotency, race, receipt

| Check | Result (evidence) |
|---|---|
| Transfer 25.00 Alikhan → Dana (`pay-cw-final-01-001`) | transfer `62cf693e-…0cb5`, 201, `RECEIPT_PENDING`; balances 1000.00 → **975.00**, 100.00 → **125.00**; ledger 1 DEBIT + 1 CREDIT of 25.00 (`b2_*.json`, `11_b2_accounts.png`, `12_b2_transfer.png`) |
| Same key again | **HTTP 200**, same `transfer_id`, status now `RECEIPT_READY`, balances unchanged, ledger still 2 entries (`b3_replay.txt`, `13_b3_replay_race.png`) |
| Race 2 × 80.00 from 100.00 | **201 + 409** (`Insufficient balance`), responses 3.6 ms apart; poor account **20.00**, receiver1 80.00, receiver2 0.00; exactly 1 transfer row (`b3_race.txt`, `13_b3_replay_race.png`) |
| Receipt | key `originals/cw-final-01/receipts/<transfer_id>.json`, 559 B; sha256 `46523b16fec1f653cb9107d7bc817d44de8cf2225fbd35b1d2ecd869c5211822` for original **and** backup; job `VERIFIED` by worker-1 on attempt 1; JSON holds RUN_ID, transfer, both ledger entries (`b4_hashes.txt`, `b4_receipt.json`, `14_b4_receipt.png`) |

### 5.3 B5 — worker lease recovery

`evidence/final/b5_lease_recovery.txt` (`WORKER_DELAY_SECONDS=10`, `LEASE_SECONDS=15`):

| Time (UTC) | Event |
|---|---|
| 13:39:51.3 | upload `b5_lease_sample.txt` (68 B), file `0bde9446-…93d4` |
| 13:39:53.2 | job `68ebc697-…671e` RUNNING, `worker_id=worker-1`, attempts 1, `lease_until` 13:40:08.07 |
| 13:39:54.2 | worker-1 killed mid-job (`docker compose kill backup-worker-1`), during its 10 s delay |
| 13:40:08.7 | lease expired; worker-2 claims the job, attempts 2 (`[BACKUP-CLAIMED] … worker=worker-2 attempts=2`) |
| 13:40:18.8 | worker-2 logs `[BACKUP-VERIFIED]`; job VERIFIED by worker-2, file `BACKED_UP` |

Recovery took **24.7 s** from the kill to `VERIFIED` in the worker log (the script, polling every
2 s, reports 27.0 s). Screenshot: `15_b5_lease.png`.

The time to recover is bounded by the lease (15 s) plus the polling interval (2 s) plus the
10 s experiment delay; a shorter lease recovers faster but risks stealing a slow but live job.

### 5.4 B6 — node failures

Probe: one 0.01 transfer every 0.5 s for the whole experiment (`b6/probe.csv`).

| Test | Action | Observation (my run) | Evidence |
|---|---|---|---|
| One node down | stop **yb2** (3 of 5 leaders) at 13:42:46 for 60 s | no leaders left on yb2 after **~21 s** (yb1: 1, yb3: 4). The request in flight got **503 after 15.3 s** (statement timeout). Every later write succeeded, but slowly: **~4.1 s each** until yb2 came back; yb2 master shown as `NETWORK_ERROR` | `events.log`, `leaders_1_yb2_down.txt`, `yb_servers_1_yb2_down.txt`, `16_b6_phase1_yb2_down.png` |
| Recovery | start yb2 at 13:43:46 | healthy after **7 s**; leaders yb1: 1, yb2: 1, yb3: 3; write latency back to **~137 ms** | `leaders_2_recovered.txt`, `probe.csv` |
| Two nodes down | stop yb2 + yb3 at 13:44:25 | **no write succeeded for ~79 s** (13:44:25 → 13:45:44): 2 requests hit the 30 s client timeout, 3 got `503 Database unavailable`; `/health` returned `Dependency unavailable`; `ysqlsh` and `yb-admin` could not reach a master. No false success | `summary.json`, `events.log`, `yb_servers_3_two_down.txt`, `17_b6_phase2_3_majority_lost.png` |
| Recovery | start both at 13:45:39 | first write succeeded at 13:45:50, **~11 s** after the nodes were started; masters re-elected (yb2 LEADER); leaders yb1: 2, yb2: 3. Reconciliation `ok: true`, total balance **104880.00 before = 104880.00 after** | `leaders_4_recovered.txt`, `reconcile_before/after.json` |

Probe totals: 148 requests, 143 × 201, 3 × 503, 2 × client timeout; median latency of successful
writes 137.3 ms, p95 5135 ms (the slow writes described above).

Interpretation: with one node down every tablet still had two of three replicas, so the
followers elected new leaders and writes continued; only the request that was in flight during
failure detection failed. Writes stayed at ~4.1 s while yb2 was down. I did not isolate the cause;
`yb_servers_1_yb2_down.txt` still lists yb2 as `ALIVE` with a 43.9 s heartbeat delay, so my best
guess is that some RPCs still went to the stopped node and waited for a timeout. With the majority
lost, the database refused writes and the API said so (503) instead of pretending.

**Ambiguous commit.** Reconciliation counted 14 transfers before and 158 after, so 144 transfers
committed, while the client saw only 143 successes. One request whose client saw an error (most
likely a 30 s timeout) had committed in the database. This is the classic ambiguous-commit case:
the client cannot know the outcome, and the fix is to retry with the **same** `Idempotency-Key`,
which returns the committed transfer instead of paying twice (§3.2). The probe does not retry,
so it shows the case honestly. No committed transfer was lost and no money was created.

**yb1 stayed stuck after phase 4.** After both nodes came back, YSQL on yb1 did not answer
(`ysqlsh` timeout on yb1 in `events.log`), although yb1's tablet server and master were `ALIVE`.
Every new API connection first tried yb1, waited the 5 s `connect_timeout`, then fell through to
yb2, which explains the ~5.1 s writes at the end of `probe.csv`. The API health check was failing
too and my first B9 attempt hung. Fixed with `docker compose restart yb1`, then a restart of the
API and both workers, before B9. Lesson: "node is back" in `yb-admin` does not mean its SQL
endpoint is back; check `ysqlsh` on each node after a majority loss.

### 5.5 B7 — reconciliation and tests

`scripts/reconcile.py` checks that every transfer has exactly one DEBIT and one CREDIT, that
each balance equals `initial_balance` plus its ledger, and that the total is conserved. I ran B7
after B2–B4 (`b7_reconcile.json`, `18_b7_reconcile_pytest.png`) and the same check again after
every later experiment:

| When | Accounts | Transfers | Ledger entries | Total balance = total initial | ok |
|---|---|---|---|---|---|
| B7, after B2–B4 | 5 | 2 | 4 | 1200.00 = 1200.00 | true |
| before B6 | 28 | 14 | 28 | 104880.00 = 104880.00 | true |
| after B6 (two node failures) | 28 | 158 | 316 | 104880.00 = 104880.00 | true |
| after B9 load test | 32 | 533 | 1066 | 124880.00 = 124880.00 | true |
| B8, before and after redeploy | 34 | 534 | 1068 | 124980.00 | true |

`unbalanced_transfers` and `account_drift` were empty every time. SQL cross-check
`SELECT run_id, sum(balance) … GROUP BY run_id` gave `cw-final-01 | 1200.00` at B7 (`b7_sql_totals.txt`).

| Suite | Result |
|---|---|
| `tests/test_integration.py` (Part C, 6 tests) | **6 passed**, 2 warnings in 4.81 s (`b7_pytest_integration.txt`) |
| all tests (integration, wallet, lease, resilience, unit) | **49 passed**, 25 warnings in 31.69 s (`b7_pytest_all.txt`) |

The warnings are botocore's `datetime.utcnow()` deprecation, not test problems.

### 5.6 B8 — local deployment

`scripts/b8_deploy_check.sh` (`b8_deploy.txt`), Compose project `campus-wallet`, 7 services
running (3 × `yugabytedb/yugabyte:2026.1.3.2-b1`, `coollabsio/minio:RELEASE.2025-10-15T17-29-55Z`,
API, 2 workers), volumes `yb1-data`, `yb2-data`, `yb3-data`, `minio-data`:

1. health → `{"status":"ok","run_id":"cw-final-01"}`;
2. transfer 10.00 (`899bcffd-…`) → 201, ledger DEBIT + CREDIT;
3. its receipt `BACKED_UP` about 2 s later (sha256 `171d5a57…`);
4. upload `b8_smoke.txt` → `BACKED_UP` → original deleted → restore `RESTORED`,
   `original_present=false`; sha256 `78f21586…3bf65` for the original and the restored copy;
5. redeploy `docker compose --profile cluster down` (volumes kept) + `up -d`: before **34 accounts,
   534 transfers, 1068 ledger entries, 545 files, total 124980.00, ok** = after the same;
   API healthy again 22 s after the redeploy started; `REDEPLOY OK`.

Deviation: I ran B8 in my working folder at commit `948d124` (`tag: none` in the log), not from
a clean clone of the `final-release` tag as the lab asks; the tag did not exist yet at that point.

### 5.7 B9 — performance

50 transfers of 1.00 per level, unique keys, same deployment and worker settings
(`b9_load.jsonl`, `b9_environment.txt`, graph `b9_load.svg`):

| Concurrency | Throughput (req/s) | Median (ms) | p95 (ms) | Errors |
|---|---|---|---|---|
| 1 | 7.08 | 141.54 | 146.89 | 0 |
| 5 | 19.06 | 250.97 | 310.13 | 0 |
| 10 | 18.94 | 457.06 | 861.85 | 0 |

Environment (`b9_environment.txt`): code `948d124`, WSL2 kernel 6.18.58.1, 32 CPUs, 7.6 GiB RAM
(3.3 GiB available), `WORKER_DELAY_SECONDS=0`, `LEASE_SECONDS=15`, `REQUEST_COUNT=50`, all 7
services healthy (B9 ran right after the yb1 restart described in §5.4). All 150 requests
returned 201.

All requests use one sender account, so they serialise on that account's row lock (a hot
account). Throughput grows from 1 to 5 clients while latency rises; beyond that, extra
clients mostly wait for the lock: throughput rose 2.7× from 1 to 5 clients (7.08 → 19.06 req/s)
and stayed flat at 10 clients (18.94 req/s), while median latency nearly doubled (251 → 457 ms)
and p95 almost tripled (310 → 862 ms). The system saturates at about 19 transfers per second for
one hot account; more clients only add queueing. Each transfer is a
distributed transaction with Raft replication of several rows, so per-request latency is
higher than on single-node PostgreSQL.

## 6. Limitations

- **Single host.** Three database containers on one machine show process/container failure
  and Raft behaviour, not high availability: losing the host loses everything.
- **RF 3 tolerates one failure.** Two simultaneous node failures stop writes (measured above).
- **Once RF 3, always three nodes.** After expansion, yb1 alone cannot start YSQL because the
  master quorum needs two nodes; the stack must always be started with `--profile cluster`.
- **DB/S3 consistency boundary.** Receipts are written after commit; for a short time a
  committed transfer has `RECEIPT_PENDING`. If MinIO is down, receipts wait; money is safe.
- **Backup placement.** Backups are in the same MinIO bucket and host as originals: they
  protect against object loss or corruption, not against losing MinIO or the disk.
- **Persistent volumes are not backups.** `down -v` or host loss deletes them.
- **Hot account contention** limits throughput when many transfers touch the same account.
- **Load test scale.** 50 requests per level on one laptop under WSL2 is a smoke-level
  measurement, not a capacity test.
- **Ambiguous commits need client retries.** A client that times out cannot tell whether the
  transfer committed (seen once in B6); only a retry with the same idempotency key resolves it.
- **A node can come back half-healthy.** After the majority loss, yb1's YSQL stayed stuck until a
  restart; libpq fell through to the next host, but every new connection paid a 5 s timeout.

## 6a. Problems I hit during the run

- **Old VM broke** → moved to Windows + WSL2 + Docker Desktop; fresh volumes (see the note at the top).
- **Scripts hung under WSL.** `ysql`/`yb_admin` in `scripts/lib.sh` ran `docker exec` under
  `timeout`, which puts it in the background; reading the terminal then stopped it with SIGTTIN.
  Fixed with `timeout --foreground` and `< /dev/null` (commit `e2e6f07`).
- **yb1 YSQL stuck after B6 phase 4** → `docker compose restart yb1`, then restart of API and
  workers (§5.4). The first B9 attempt hung because of it and was repeated.
- **Schema race on first start** → one `[SCHEMA-RETRY]` in the API log, handled by the retry.

## 7. Contributions

This is an individual project. I extended my endterm repository, ran every experiment on my
own machine and wrote this report. Git history: endterm commits (2026-12-07) and 8 final
commits on 2026-12-20 (18:34–18:55 UTC+5 for commits 1–7, then commit 8 with this report),
see `git log --oneline endterm-pre-defense..final-release`. The final history is short in time
because the final run had to be redone on the new WSL2 setup in one day.

## 8. AI-assistance disclosure

I used an AI assistant (Claude, Anthropic) to draft parts of the code (wallet transaction,
receipt stage, reconciliation, lease refactor, experiment scripts), tests, and drafts of
this report and the slides. I ran every command and test myself, filled in every number
from my own `evidence/final/` files, reviewed each module and can explain and modify it.
I remain responsible for correctness, security and every result in this submission.

## 9. References

1. CSS4004 lab handout, *Campus Wallet, Receipt Backup and Recovery — Full Lab Tutorial* (§1, §2, Parts A–D).
2. YugabyteDB, *Raft consensus protocol*. https://docs.yugabyte.com/preview/architecture/docdb-replication/raft/
3. YugabyteDB, *Synchronous replication*. https://docs.yugabyte.com/latest/architecture/docdb-replication/replication/
4. YugabyteDB, *Read Committed isolation level*. https://docs.yugabyte.com/latest/architecture/transactions/read-committed
5. YugabyteDB, *Handling zone failures*. https://docs.yugabyte.com/stable/explore/fault-tolerance/handling-zone-failures/
6. YugabyteDB, Docker quick start and scaling tutorial. https://docs.yugabyte.com/stable/quick-start/docker/
7. MinIO documentation. https://docs.min.io/
8. PostgreSQL documentation, *Explicit locking: row-level locks (SELECT … FOR UPDATE)*. https://www.postgresql.org/docs/current/explicit-locking.html
9. Ongaro, D., Ousterhout, J., *In Search of an Understandable Consensus Algorithm (Raft)*, USENIX ATC 2014.

## Appendix A — run manifest

See `evidence/final/run_manifest_final.txt`.

## Appendix B — screenshots (final run)

| File | Shows |
|---|---|
| `09_b1_compose_up.png` | `--profile cluster up -d --build`: images built, 4 volumes, 7 containers |
| `10_b1_cluster.png` | `/health` with RUN_ID, `yb_servers()` = yb1–yb3, `yugabyted status` RF 3 |
| `11_b2_accounts.png` | accounts Alikhan (1000.00) and Dana (100.00) created for `cw-final-01` |
| `12_b2_transfer.png` | transfer 25.00, balances 975.00/125.00, ledger, receipt `BACKED_UP` |
| `13_b3_replay_race.png` | replay HTTP 200 and the 201 + 409 race, poor account 20.00 |
| `14_b4_receipt.png` | receipt original and backup sha256 `46523b16…`, receipt JSON |
| `15_b5_lease.png` | worker-1 killed, worker-2 takes the expired lease, VERIFIED, attempts 2 |
| `16_b6_phase1_yb2_down.png` | B6 baseline, RF 3, leaders, stop yb2, leaders moved after ~21 s |
| `17_b6_phase2_3_majority_lost.png` | yb2 back, then yb2 + yb3 stopped: masters unreachable |
| `18_b7_reconcile_pytest.png` | reconciliation ok, SQL total, 6 + 49 tests passed |
| `[SCREENSHOT b1_ui.png]` | YugabyteDB UI (port 15433), 3 nodes, RF 3 |
| `[SCREENSHOT b6 phase 4, b8, b9]` | recovery after the majority loss, redeploy check, load test |
