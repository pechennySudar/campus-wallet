# Campus Wallet File Backup & Recovery — Endterm Report

**Course:** Distributed Systems (CSS4004), Endterm pre-defense (Track B, 40 pts)
**Student:** `[FILL: name / student ID]`
**RUN_ID:** `cw-endterm-02` `[CHECK: same value in .env, screenshots and evidence/run_manifest.txt]`
**Repository / tags:** `[FILL: repo URL]`, tags `endterm` and `endterm-pre-defense` on the final commit `[FILL: git rev-parse --short HEAD]`

> Markers used in this draft: **[FILL]** = value that must come from your own run; **[CHECK]** = an assumption about the code that you should confirm before submitting. Delete every marker before you submit.

---

## 1. Scope and reliability goal

The endterm system answers one operational question: *if the original copy of an uploaded file disappears, can we bring back exactly the same bytes, and prove it?*

In scope (lab §1, Part A): one YugabyteDB node (`yb1`), a FastAPI file catalogue (`api`), one backup worker (`backup-worker-1`), and a single-node MinIO object store with `originals/`, `backups/` and `restored/` prefixes in one private bucket. Out of scope: wallet transfers, receipts, the three-node cluster, the second worker and Raft experiments (Part B, the final project). For the same reason the repository leaves out `scripts/load_transfers.py` from the lab's §2 tree and the wallet tables from Part C's `schema.sql`: both only serve wallet transfers.

## 2. Architecture

```
client ──curl──▶ api (FastAPI :8000) ──SQL──▶ yb1 (YugabyteDB :5433)
                    │                          ▲  files + backup_jobs
                    │ PUT originals/…          │  catalogue
                    ▼                          │
                 MinIO (:9000 S3 API, :9001 console, private bucket)
                    ▲                          │
                    │ copy → backups/…         │ claim PENDING job (lease)
                 backup-worker-1 ──────────────┘
```

| Stage | Module | S3 key written |
|---|---|---|
| Ingest | `app/pipeline/ingest.py` | `originals/$RUN_ID/$FILE_ID/<name>` |
| Replicate | `app/pipeline/replicator.py` (run by `app/worker.py`) | `backups/$RUN_ID/$FILE_ID/<name>` and `<name>.sha256` (sidecar in `sha256sum` format) |
| Recover | `app/pipeline/recovery.py` | `restored/$RUN_ID/$FILE_ID/<name>` |
| API / audit log | `app/server.py` (`app/main.py` is the uvicorn entry point) | — |
| Records | `app/models/manifest.py` (`ChecksumDigest`, `ObjectKeys`, `ReceiptRecord`, `RecoveryAuditEntry`) | — |

Keys follow the lab layout so that every Part A grading command works unchanged. The run and file ID in each key make objects traceable to one run and one catalogue row. MinIO is pinned to `coollabsio/minio:RELEASE.2025-10-15T17-29-55Z` (the lab's image) with a healthcheck. The API and worker create the bucket if it is missing and remove any bucket policy on every start, so every read must be signed with the local credentials. The catalogue has three tables: `files`, `backup_jobs` and `recovery_audit` (one row per restore attempt, `RESTORED` or `BLOCKED`). Wallet tables from Part C are left out because they belong to Part B.

One deviation from the lab's compose file: `yb1` runs with `user: root`. The pinned YugabyteDB image runs as uid 10001 and cannot initialise a fresh named volume, so the compose file as printed in the lab fails on a clean machine.

## 3. Upload (ingest) flow

1. `POST /files?owner_name=…` with `X-Admin-Token`. Missing or wrong token → `401`; empty file, missing file field or malformed multipart → `422`; over 5 MiB → `413`. Unknown or malformed file IDs on read routes return `404` / `422`.
2. The file name is cleaned (no paths or control characters), then the body is read and hashed with SHA-256 in 8 KB chunks and written to `originals/…`.
3. One database transaction inserts the `files` row (`status=UPLOADED`, `sha256`, `size_bytes`, `original_key`, `run_id`) and a `backup_jobs` row (`status=PENDING`).
4. The API returns `201 {file_id, sha256, status, run_id}` and logs `[INGEST-OK]`.

## 4. Backup flow and two-stage verification

The worker polls for work and claims one job with a single `UPDATE … RETURNING` that moves it `PENDING → RUNNING`, sets `worker_id`, increments `attempts` and sets `lease_until`. A job whose lease expired can be reclaimed, so a crashed worker does not leave a file unprotected forever.

Verification happens twice before the catalogue says the file is safe:

1. **Pre-copy check:** read the original and compare its SHA-256 to the catalogue. If it differs, the original is already damaged and is *not* copied over a good backup.
2. **Read-back check:** copy to `backups/…` and write the `.sha256` sidecar, then download the backup and check its hash and size against the catalogue, and check the sidecar too.

Only if both match does one transaction set the job to `VERIFIED` and the file to `BACKED_UP` (logged `[BACKUP-VERIFIED]`). The update is guarded by `worker_id` and `status='RUNNING'`, so a worker that lost its lease cannot overwrite another worker's result. On error the job returns to `PENDING`; after 3 attempts it becomes `FAILED` with `last_error` stored.

## 5. Loss and restore flow

1. Loss is simulated by deleting only the original: `docker compose exec api python scripts/simulate_loss.py "$ORIGINAL_KEY"`. `head-object` then returns 404.
2. `POST /files/{id}/restore` refuses (`409`) unless the job is `VERIFIED` and a backup key exists.
3. The restore records whether the original is missing (`[LOSS-DETECTED]`), then reads the backup and checks its hash and its `.sha256` sidecar against the catalogue **before** anything is written. A tampered backup or sidecar returns `409 Backup integrity check failed …; restore blocked`, logs `[INTEGRITY-ALERT]`, writes a `BLOCKED` audit row and leaves the file `BACKED_UP`. Nothing is written to `restored/`.
4. The verified bytes are written to `restored/…`, read back and hashed a third time. The file becomes `RESTORED` and the API logs `[RESTORE-COMPLETE]`.
5. Proof outside the application: `sha256sum sample.txt restored-copy.txt` and `cmp` prints `RESTORE TEST PASSED`.

## 6. Recovery objectives (RPO / RTO)

| Metric | Definition in this system | Measured value |
|---|---|---|
| RPO (data that can be lost) | Files accepted but not yet `VERIFIED`. The window is upload commit → worker `VERIFIED`: about one poll interval (2 s) plus copy and two hashes. Once `VERIFIED`, losing the original loses nothing. | `[FILL: time from upload response to BACKED_UP, from your logs]` |
| RTO (time to recover one file) | `POST /restore` → `RESTORED` response, for a file ≤ 5 MiB. | `[FILL: e.g. time curl -X POST …/restore]` |

These are single-file figures from one laptop, not service-level guarantees.

## 7. Test results

Run inside the API container, against the live Compose stack:

```
docker compose exec api pytest -q tests/test_integration.py::test_upload_backup_loss_and_restore
docker compose exec api pytest -q
```

| Test | What it proves | Result |
|---|---|---|
| `tests/test_integration.py` (2 tests, incl. lab A5 `test_upload_backup_loss_and_restore`) | upload → `BACKED_UP` → delete original → restore → identical bytes and hash | `[FILL: paste raw line]` |
| `tests/test_resilience.py` (13 cases) | tampered backup and tampered sidecar block restore with 409; bucket provisioned private on a clean volume; anonymous reads refused; missing token, malformed multipart, missing file field, empty file, malformed/unknown file ID, bad copy kind all fail with clear 4xx | `[FILL]` |
| `tests/test_unit_pipeline.py` (14 cases) | chunked hash = one-shot hash, sidecar format, key layout, file name and owner validation | `[FILL]` |

Full suite: `docker compose exec api pytest -q` (29 tests). A development run of this code passed 29/29; replace that with your own raw output.

Test samples: `dorm_electricity_bill.pdf`, `lab_adapter_receipt.jpg`. Raw output is saved in `evidence/` **[FILL: file names]**.

Manual A3/A4 evidence (screenshots in `evidence/`): upload response with `file_id`, `sha256`, `run_id`; catalogue showing `BACKED_UP` + `VERIFIED`; deletion and failed `head-object`; restore response; matching `sha256sum` lines and `RESTORE TEST PASSED`.

## 8. Security

- `.env` is git-ignored; only `.env.example` with placeholder values is committed. No real credential appears in Git, logs, screenshots or this report.
- Write and restore routes require `X-Admin-Token`.
- The bucket is private (no anonymous policy); MinIO ports are bound for local use only.

## 9. Known limitations (single-node constraints)

- **One database node.** If `yb1` is down, uploads and restores stop. There is no Raft replication in the endterm build.
- **One MinIO node, one disk, one bucket.** `backups/` sits in the same bucket and volume as `originals/`. The backup protects against loss of a single object (accidental delete, corruption), *not* against loss of the MinIO volume or the laptop. Versioning helps against overwrites but is not an off-site copy.
- **One worker.** Throughput is serial; the lease logic is ready for a second worker but is not exercised here.
- **Backup lag window.** A file deleted before its job reaches `VERIFIED` cannot be restored (see RPO).
- **Whole-file hashing in memory** is fine for the 5 MiB limit but would need streaming for large files.
- **Everything runs on one host**, so process failure is demonstrated, host failure is not.

Plan for the final: three YugabyteDB nodes, two workers, wallet transfers with JSON receipts backed up through the same pipeline.

## 10. Contributions

`[FILL: who did what. If you worked alone, say so and list the modules you wrote or changed yourself.]`

## 11. AI-assistance disclosure

Parts of this repository (scaffolding, the pipeline module split, tests, and drafts of this report, the slide outline and the commit-history script) were drafted with an AI assistant (Claude, Anthropic). The design follows the lab's Part C reference code. I reviewed, ran and tested all code on my own machine; every value in this report comes from my own run with the RUN_ID above. `[CHECK: adjust to describe exactly what you changed yourself]`

## Appendix — run manifest

See `evidence/run_manifest.txt` (lab D1). Endterm fields: name/ID, RUN_ID, repository, final commit hash, endterm tag, host OS/CPU/RAM, Docker and Compose versions, MinIO endpoint `http://localhost:9000`, bucket name (masked), test start/end time with timezone, integration test result, known limitations. `[FILL: paste the manifest here]`
