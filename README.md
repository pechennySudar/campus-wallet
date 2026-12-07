# Campus Wallet: File Backup and Recovery (endterm)

CSS4004 Distributed and Cloud Computing, endterm pre-defense (Part A, A1–A5).
Scope: one YugabyteDB node, a FastAPI file catalogue, one backup worker, and MinIO
(originals → verified backups → loss → restore). Wallet transfers, three DB nodes and
the second worker belong to the final project and are deliberately not in this tag.

## Architecture

```
client ─► FastAPI (app/server.py)
            │ ingest: 8 KB chunked SHA-256 ─► MinIO originals/$RUN_ID/$FILE_ID/<name>
            │ catalogue row (files) + PENDING backup job ─► YugabyteDB yb1
            ▼
backup-worker-1 (app/pipeline/replicator.py)
            claim job ─► verify original hash ─► copy to backups/$RUN_ID/$FILE_ID/<name>
            write <name>.sha256 sidecar ─► read back backup + sidecar ─► VERIFIED / BACKED_UP
            ▼
POST /files/{id}/restore (app/pipeline/recovery.py)
            detect missing original ─► hash backup vs catalogue AND sidecar
            ─► write restored/$RUN_ID/$FILE_ID/<name> ─► read back, hash again ─► RESTORED
```

All three copies live in ONE private bucket, `$S3_BUCKET`. The SHA-256 is stored in the
catalogue (`files.sha256`) and in a `sha256sum`-format sidecar next to the backup, so a
restore is blocked (HTTP 409, `[INTEGRITY-ALERT]` log, `BLOCKED` audit row) if either the
backup or its sidecar has been altered.

| Path | Stage |
|---|---|
| `app/models/manifest.py` | `ReceiptRecord`, `ChecksumDigest`, `ObjectKeys`, `RecoveryAuditEntry` |
| `app/pipeline/ingest.py` | upload validation, chunked hashing, original write, job enqueue |
| `app/pipeline/replicator.py` | job claim with lease, backup copy, sidecar, two-stage verification |
| `app/pipeline/recovery.py` | loss detection, pre-restore verification, restore, audit |
| `app/server.py` | FastAPI routes; `app/main.py` and `app/worker.py` are the lab entry points |
| `app/storage.py`, `app/db.py`, `app/config.py`, `app/schema.sql` | S3, database and settings helpers |

Log markers: `[INGEST-OK]`, `[BACKUP-VERIFIED]`, `[LOSS-DETECTED]`, `[RESTORE-COMPLETE]`,
`[INTEGRITY-ALERT]`, `[BACKUP-FAILED]`, `[BUCKET-PROVISIONED]`.

## Setup (A1–A2)

1. `cp .env.example .env` and replace `RUN_ID`, `ADMIN_TOKEN`, `S3_BUCKET` and the MinIO
   credentials. Never commit `.env`.
2. Load it into your shell **before every `docker compose` command**:
   `set -a; source .env; set +a`. Shell variables override `.env` in Compose, so stale
   `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` values in your shell would start MinIO
   with different credentials than the ones you use with the AWS CLI.

```bash
docker compose up -d minio
docker compose ps minio
aws s3api create-bucket --bucket "$S3_BUCKET" --endpoint-url http://localhost:9000
aws s3api put-bucket-versioning --bucket "$S3_BUCKET" \
  --endpoint-url http://localhost:9000 --versioning-configuration Status=Enabled   # optional

docker compose up -d yb1
until docker compose exec yb1 postgres/bin/pg_isready -U yugabyte -h yb1; do sleep 2; done
docker compose up --build -d api backup-worker-1
docker compose ps
curl http://localhost:8000/health
```

The API and worker also create `$S3_BUCKET` themselves if it is missing (clean MinIO
volume) and remove any bucket policy, so objects are never publicly readable. The
manual `create-bucket` step from A1 still works; it simply runs first.

MinIO is pinned to `coollabsio/minio:RELEASE.2025-10-15T17-29-55Z` with an `mc ready local`
healthcheck. `yb1` runs with `user: root` because the pinned YugabyteDB image runs as
uid 10001 and cannot initialise a fresh named volume otherwise.

Ports: API 8000, MinIO API 9000, MinIO console 9001, YSQL 5433, YugabyteDB UI 15433.
Keep them local.

## Routes

| Method | Route | Purpose |
|---|---|---|
| GET | `/health` | YugabyteDB + MinIO check, returns `status` and `run_id` |
| POST | `/files?owner_name=` | Upload (multipart `file`, `X-Admin-Token`), 201 `{file_id, sha256, status, run_id}` |
| GET | `/files` | Catalogue for the current `RUN_ID` |
| GET | `/files/{file_id}` | `{file, backup_job}` |
| GET | `/files/{file_id}/download/{original\|backup\|restored}` | Download one copy (404 if that object is gone) |
| POST | `/files/{file_id}/restore` | Restore from the verified backup (`X-Admin-Token`) |
| GET | `/files/{file_id}/audit` | Restore attempts, including blocked ones |

Statuses: file `UPLOADED → BACKED_UP → RESTORED`; backup job `PENDING → RUNNING → VERIFIED`
(or back to `PENDING`, then `FAILED` after 3 attempts).

## Loss and restore (A3–A4)

Follow A3–A4 of the lab exactly. `scripts/simulate_loss.py` refuses any key outside
`originals/`, so the backup cannot be deleted by mistake.

## Tests (A5)

```bash
docker compose exec api pytest -q tests/test_integration.py::test_upload_backup_loss_and_restore
docker compose exec api pytest -q tests/            # all endterm tests
```

- `tests/test_integration.py`: lab tests `test_health` and `test_upload_backup_loss_and_restore`.
- `tests/test_resilience.py`: tampered backup and tampered sidecar block the restore;
  sidecar format and byte-identical restore; bucket auto-provisioned private on a clean
  volume; anonymous reads get 403; malformed multipart, missing file field, empty file,
  malformed and unknown file IDs. Samples: `dorm_electricity_bill.pdf`, `lab_adapter_receipt.jpg`.
- `tests/test_unit_pipeline.py`: chunked hashing, sidecar format, key layout, filename
  sanitising. Needs no running services.

## Evidence

Save raw command output, the catalogue JSON, hash comparisons and test output under
`evidence/`, all with your own `RUN_ID`. The two-page summary is in `report/`, the five
slides outline in `slides/`.

## Known single-node limits

One database node, one MinIO server and one host: a disk or host failure loses all
copies. The backup is a second object in the same bucket, which protects against
accidental deletion or corruption of the original, not against losing MinIO itself.
Persistent Docker volumes are not backups.

## Git history and tags

The history is 8 real, step-by-step commits. No date is ever faked: each commit gets the
time you run it. Set `git config user.name` / `user.email` first, then from the repo root:

```
scripts/build_commit_history.sh status     # which of the 8 commits exist
scripts/build_commit_history.sh day1       # Dec 5: commits 1-3
scripts/build_commit_history.sh day2       # Dec 6: commits 4-6
scripts/build_commit_history.sh day3       # Dec 7: commits 7-8, then tags
scripts/build_commit_history.sh steps      # print the same git commands to type by hand
```

`day3` tags the final commit with **both** `endterm` and `endterm-pre-defense`, and refuses
if HEAD is not the final commit or the tree is not clean. Check and push:

```
git tag --points-at HEAD                    # must list endterm and endterm-pre-defense
git push origin main && git push origin endterm endterm-pre-defense
```

The script stops if `.env` or `VIVA_DEFENSE_GUIDE.md` is not git-ignored. Re-running a stage
skips commits that already exist.
