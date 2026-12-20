# Campus Wallet, Receipt Backup and Recovery (final project)

CSS4004 Distributed and Cloud Computing. One system, two assessments:

- **Endterm (Part A, tag `endterm-pre-defense`):** file upload, SHA-256 catalogue, verified
  backup, simulated loss, byte-identical restore. It keeps working unchanged in this version.
- **Final (Part B, tag `final-release`):** atomic wallet transfers with a double-entry
  ledger, idempotency keys, last-balance concurrency control, deterministic JSON receipts
  that go through the same backup pipeline, a 3-node YugabyteDB cluster (RF 3, Raft), two
  backup workers with lease recovery, failure experiments, load tests and a full local
  Docker Compose deployment with persistent volumes.

## Architecture

```
client ──► FastAPI api (app/server.py) ──────────────► YugabyteDB yb1 / yb2 / yb3 (RF 3)
             │  POST /transfers: ONE transaction        accounts, transfers, ledger_entries,
             │  (lock rows, check balance, 2 updates,   files (catalogue), backup_jobs,
             │   transfer, DEBIT + CREDIT, PENDING      recovery_audit
             │   receipt row)                           each tablet = 3 Raft peers, 1 leader
             │  POST /files: chunked SHA-256 ──► MinIO originals/$RUN_ID/$FILE_ID/<name>
             ▼
backup-worker-1, backup-worker-2 (app/pipeline/replicator.py, receipts.py)
             1. PENDING receipt row ─► deterministic JSON ─► originals/$RUN_ID/receipts/<transfer>.json
             2. claim job (lease LEASE_SECONDS) ─► verify original hash ─► copy to backups/...
                write .sha256 sidecar ─► read back + verify ─► job VERIFIED, file BACKED_UP
             ▼
POST /files/{id}/restore (app/pipeline/recovery.py)
             detect lost original ─► verify backup vs catalogue + sidecar ─► restored/... ─► verify again
```

All objects live in ONE private MinIO bucket, `$S3_BUCKET`, under `originals/`, `backups/`
and `restored/`. YugabyteDB and MinIO do not commit atomically together: the transfer and
its PENDING receipt row commit in the database, and the worker writes the receipt object
afterwards. The receipt key and bytes are deterministic, so a retry after a crash
rewrites the same object and never creates a second financial transaction.

| Path | Role |
|---|---|
| `app/pipeline/ledger.py` | atomic, idempotent, double-entry transfer (B2, B3) |
| `app/pipeline/receipts.py` | deterministic receipt generation in the workers (B4) |
| `app/pipeline/replicator.py` | job claim with lease, backup copy, sidecar, two-stage verification (A3, B5) |
| `app/pipeline/recovery.py` | loss detection, pre-restore verification, restore, audit (A4) |
| `app/pipeline/reconcile.py` | value conservation and ledger-pair checks (B7) |
| `app/pipeline/ingest.py` | upload validation, 8 KB chunked hashing, original write (A3) |
| `app/models/wallet.py`, `app/models/manifest.py` | receipt format, catalogue records, keys, digests |
| `app/server.py` | FastAPI routes; `app/main.py` and `app/worker.py` are the lab entry points |
| `app/db.py` | connections (multi-host URL, statement timeout), retry rule, schema + endterm migration |
| `scripts/` | B5/B6/B9 experiment scripts, load generator, probe, reconciliation, graph |
| `tests/` | integration (6, Part C), wallet, lease, resilience, unit tests |

Log markers: `[TRANSFER-POSTED]`, `[IDEMPOTENT-REPLAY]`, `[RECEIPT-GENERATED]`,
`[BACKUP-CLAIMED]`, `[BACKUP-VERIFIED]`, `[LEASE-LOST]`, `[LOSS-DETECTED]`,
`[RESTORE-COMPLETE]`, `[INTEGRITY-ALERT]`, `[DB-RETRY]`, `[DB-UNAVAILABLE]`, `[SCHEMA-MIGRATED]`.

## Prerequisites

Docker with Docker Compose v2, Git, curl, Python 3 on the host (only for the helper
scripts' JSON parsing), AWS CLI optional. The final topology needs about 8 GB of free RAM:
close heavy applications and watch `docker stats`.

## Configuration

```bash
cp .env.example .env          # then edit RUN_ID, ADMIN_TOKEN, S3_BUCKET, MinIO credentials
set -a; source .env; set +a   # before every docker compose command
```

Shell variables override `.env` in Compose, so always load `.env` into the shell first.
Never commit `.env`. Compose names volumes after the project (the folder name, or
`COMPOSE_PROJECT_NAME`): run B1–B7 in the same folder as the endterm so `yb1-data` and
`minio-data` (and the endterm data in them) are reused.

## Run

```bash
# Endterm topology (still works): yb1, minio, api, backup-worker-1
docker compose up -d --build

# Final topology (B1, B8): + yb2, yb3, backup-worker-2
docker compose --profile cluster up -d --build
docker compose --profile cluster ps          # 7 services
curl http://localhost:8000/health            # {"status":"ok","run_id":"<your RUN_ID>"}

docker compose exec yb1 bin/ysqlsh -h yb1 -U yugabyte -d yugabyte \
  -c 'SELECT host,port,node_type,cloud,region,zone FROM yb_servers() ORDER BY host;'
docker compose exec yb1 bin/yugabyted status --base_dir=/home/yugabyte/yb_data   # Replication Factor: 3
```

On first start against an endterm database, the API and workers upgrade the `files`
table in place (`[SCHEMA-MIGRATED]` in the logs): they add `transfer_id`, allow
`file_kind='RECEIPT'` and `status='PENDING'`, and keep every endterm row.

## API

| Method | Route | Purpose |
|---|---|---|
| GET | `/health` | YugabyteDB + MinIO reachable, returns `RUN_ID` |
| POST | `/accounts` | create an account `{owner_name, initial_balance}` |
| GET | `/accounts`, `/accounts/{id}` | balances for the current run |
| POST | `/transfers` | atomic transfer; header `Idempotency-Key` (3–100 chars). 201 new, 200 replay, 409 insufficient balance, 422 same key with a different body |
| GET | `/transfers/{id}` | transfer + receipt catalogue record |
| GET | `/ledger/{id}` | its DEBIT and CREDIT entries |
| GET | `/wallet/reconciliation` | B7 checks as JSON (`ok: true` expected) |
| POST | `/files?owner_name=` | upload a file (endterm) |
| GET | `/files`, `/files/{id}`, `/files/{id}/audit` | catalogue, backup job, restore audit |
| GET | `/files/{id}/download/{original\|backup\|restored}` | download a copy |
| POST | `/files/{id}/restore` | restore from the verified backup |

Mutating routes require `X-Admin-Token`.

## Tests

```bash
docker compose exec api pytest -q tests/test_integration.py      # Part C, 6 tests
docker compose exec api pytest -q                                 # everything
docker compose exec api pytest -q tests/test_integration.py::test_upload_backup_loss_and_restore
```

`test_wallet.py` covers the last-balance race, concurrent identical keys, receipts and
reconciliation; `test_lease.py` covers lease expiry and stale-worker completion (needs
both workers); `test_resilience.py` covers tampered backups, bucket provisioning and
validation. Run tests only against your own stack and `RUN_ID`.

## Experiments (evidence goes to `evidence/final/`)

```bash
scripts/b5_lease_recovery.sh     # B5: kill the worker holding a job, other worker reclaims it
scripts/b6_raft_experiment.sh    # B6: one node down, recovery, two nodes down, recovery (~6 min)
scripts/b9_load_levels.sh        # B9: 1, 5, 10 concurrent clients x 50 transfers + graph
docker compose exec api python scripts/reconcile.py              # B7
```

The step-by-step guide with every command for B1–B9 and the live demo is in
`docs/RUNBOOK.md`.

## Deployment (B8)

```bash
git clone <your repo> campus-wallet && cd campus-wallet && git checkout final-release
cp .env.example .env   # fill in real values
set -a; source .env; set +a
docker compose --profile cluster up -d --build
docker compose --profile cluster down && docker compose --profile cluster up -d   # redeploy
```

Volumes `yb1-data`, `yb2-data`, `yb3-data`, `minio-data` survive `down`/`up` (never use
`down -v`). A persistent volume is not a backup: it does not survive host loss or volume
deletion; the verified MinIO backup and restore procedure is the separate recovery path.

## Limitations

- All three database containers run on one Docker host: this shows container/process
  failure and Raft replication, not protection against losing the host.
- RF 3 tolerates one node failure, not two at once; with two down, writes fail (503).
- MinIO is a single node; the backup is in the same bucket and on the same host as the
  original. It protects against object loss/corruption, not against losing MinIO.
- Receipt generation is asynchronous: for a short time a committed transfer has a PENDING
  receipt (status `RECEIPT_PENDING`).

## Security

Never commit `.env`, credentials or tokens. Do not expose ports 5433, 7000, 9000, 9001 or
15433 beyond your machine. The bucket has no policy, so anonymous reads return 403.

## Sources

YugabyteDB docs (Docker quick start, scaling tutorial, yb-admin, transaction isolation),
MinIO docs, the CSS4004 lab tutorial Part C reference code. Final report: `report/FINAL_REPORT.md` (endterm report: `report/REPORT.md`). Slides: `slides/Final_Slides.pptx`.
