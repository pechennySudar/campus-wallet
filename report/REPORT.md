# Campus Wallet File Backup & Recovery — Endterm Report

**Course:** Distributed Systems (CSS4004), Endterm pre-defense (Track B, 40 pts)
**Student:** Zhanbulatov Ali
**RUN_ID:** `cw-endterm-02` (same value in `.env`, every API response, the screenshots and `evidence/run_manifest.txt`)
**Repository:** https://github.com/pechennySudar/campus-wallet, tags `endterm` and `endterm-pre-defense` on the final commit of `main`
**Code under test:** commit `cd50f92` (all application code and tests; the tagged commit on top of it adds only README, report, slides and evidence)
**Run:** 2026-12-07, Ubuntu VM in VirtualBox, Docker Compose, bucket `cw-alikhan-endterm`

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
| RPO (data that can be lost) | Files accepted but not yet `VERIFIED`. The window is upload commit → worker `VERIFIED`: about one poll interval (2 s) plus copy and two hashes. Once `VERIFIED`, losing the original loses nothing. | ≤ 3.98 s. The whole integration test (upload → `BACKED_UP` → delete → restore) took 3.98 s, so the backup lag is below that. Manual run: `VERIFIED` on the first attempt (worker log 17:45:58 UTC). |
| RTO (time to recover one file) | `POST /restore` → `RESTORED` response, for a file ≤ 5 MiB. | ≤ 3.98 s for a 43-byte file (same integration test bound). The manual restore returned `RESTORED` in a single call. |

These are single-file upper bounds from one VM, not service-level guarantees. A separate timer per step was not recorded; both values are bounded by the measured integration test time in `evidence/a5_pytest_integration.txt`.

## 7. Test results

Run inside the API container, against the live Compose stack:

```
docker compose exec api pytest -q tests/test_integration.py::test_upload_backup_loss_and_restore
docker compose exec api pytest -q
```

| Test | What it proves | Result |
|---|---|---|
| `tests/test_integration.py` (2 tests, incl. lab A5 `test_upload_backup_loss_and_restore`) | upload → `BACKED_UP` → delete original → restore → identical bytes and hash `1 passed, 2 warnings in 3.98s` (lab A5 test alone) |
| `tests/test_resilience.py` (13 cases) | tampered backup and tampered sidecar block restore with 409; bucket provisioned private on a clean volume; anonymous reads refused; missing token, malformed multipart, missing file field, empty file, malformed/unknown file ID, bad copy kind all fail with clear 4xx | passed (part of the 29) |
| `tests/test_unit_pipeline.py` (14 cases) | chunked hash = one-shot hash, sidecar format, key layout, file name and owner validation | passed (part of the 29) |

Full suite (`docker compose exec api pytest -q tests/`): **`29 passed, 21 warnings in 17.72s`**. All 21 warnings are the same `DeprecationWarning` from `botocore` (`datetime.utcnow()`), not from project code.

Test samples: `dorm_electricity_bill.pdf`, `lab_adapter_receipt.jpg`. Raw output: `evidence/a5_pytest_integration.txt`, `evidence/a5_pytest_all.txt`.

![A5: integration test and full suite](../evidence/screenshots/08_a5_pytest_integration_and_suite.png)

### 7.1 Manual A1–A4 run (RUN_ID `cw-endterm-02`)

| Step | Result from my run | Raw file |
|---|---|---|
| A1 bucket | `cw-alikhan-endterm` created, versioning enabled, anonymous list → **HTTP 403** | screenshot 02 |
| A2 health | `{"status":"ok","run_id":"cw-endterm-02"}`; `minio`, `yb1`, `api`, `backup-worker-1` up | `evidence/a2_health.json` |
| A3 upload | `file_id` `7d97a1bd-b8dd-443b-8e54-dbe649df1a83`, `status` `UPLOADED`, 43 bytes | `evidence/a3_upload.json` |
| A3 catalogue | file `BACKED_UP`; job `VERIFIED`, `worker-1`, `attempts=1`, `last_error=null` | `evidence/a3_catalogue.json` |
| A3 worker | `[BACKUP-VERIFIED] … job=310b01c7-a329-43a1-936f-a0763a66635f attempts=1` | `evidence/a3_worker_log.txt` |
| A3 hashes | `sample.txt` = `backup-copy.txt` = `63a080315a862ade8e19322ae37efb859a5abfaeecdf35043d4df1e1c1fdbef1` | `evidence/a3_hash_compare.txt` |
| A4 loss | original deleted; `head-object` → **404 Not Found**; download of original → "missing from storage" | `evidence/a4_loss.txt` |
| A4 restore | `status` `RESTORED`, `original_present=false`, key `restored/cw-endterm-02/7d97a1bd-…/sample.txt` | `evidence/a4_restore.json` |
| A4 proof | `sample.txt` = `restored-copy.txt` (same SHA-256), `cmp` clean → **RESTORE TEST PASSED** | `evidence/a4_hash_compare.txt` |

MinIO pinned image and private bucket with versioning (A1):

![A1: bucket, versioning, anonymous 403](../evidence/screenshots/02_a1_bucket_versioning_anonymous_403.png)

API, worker and catalogue up (A2):

![A2: health ok and first upload](../evidence/screenshots/06_a2_health_ok_a3_upload.png)

Backup verified, original deleted, restore and hash comparison (A3–A4):

![A3–A4: catalogue, worker log, hashes, loss, restore](../evidence/screenshots/07_a3_backup_verified_a4_loss_restore.png)

## 8. Deployment notes from the run

Three problems came up on the Ubuntu VM. None needed a code change.

1. **Docker could not resolve registry names** inside the VM, so `docker pull` failed. Fix: set public DNS servers in `/etc/docker/daemon.json` (`{"dns": ["8.8.8.8", "1.1.1.1"]}`) and restart Docker. After that the pinned MinIO image pulled (screenshot 01).
2. **Port 8000 was already taken** by a container from another lab (`counter-lab-web-1`), so `api` could not bind it. Fix: `docker stop counter-lab-web-1`, then `docker compose up -d api`. `docker compose ps` then showed all four services (screenshot 04).
3. **The first upload failed**: the upload call did not return JSON, so the `file_id` step failed and the hash steps had nothing to work on (screenshot 05). Cause: the VM disk was nearly full and YugabyteDB refused writes. Fix: free disk space, `docker compose restart yb1`, wait for `pg_isready`, restart `api`. Health returned `ok` and the next upload succeeded (screenshot 06).

Lesson for the final: give the VM enough disk for YugabyteDB and check free space before a demo.

| # | Screenshot | Shows |
|---|---|---|
| 01 | `evidence/screenshots/01_a1_docker_dns_fix_minio_pull.png` | DNS fix, pinned MinIO image pulled |
| 02 | `evidence/screenshots/02_a1_bucket_versioning_anonymous_403.png` | bucket created, versioning on, anonymous list 403 |
| 03 | `evidence/screenshots/03_a2_yb1_ready_api_worker_build.png` | `yb1` accepting connections, API and worker image build |
| 04 | `evidence/screenshots/04_a2_port_8000_fix_compose_ps.png` | port 8000 freed, `docker compose ps` |
| 05 | `evidence/screenshots/05_a3_first_upload_failed_low_disk.png` | failed first upload (low disk) |
| 06 | `evidence/screenshots/06_a2_health_ok_a3_upload.png` | `yb1` restarted, health `ok`, upload accepted |
| 07 | `evidence/screenshots/07_a3_backup_verified_a4_loss_restore.png` | A3 catalogue, worker log, backup hash; A4 loss, restore, RESTORE TEST PASSED |
| 08 | `evidence/screenshots/08_a5_pytest_integration_and_suite.png` | A5: 1 passed, then 29 passed |

## 9. Security

- `.env` is git-ignored; only `.env.example` with placeholder values is committed. No real credential appears in Git, logs, screenshots or this report.
- Write and restore routes require `X-Admin-Token`.
- The bucket is private (no anonymous policy): an unsigned list request returns HTTP 403 (screenshot 02). MinIO ports 9000/9001 are published on the VM for the local lab only; nothing is exposed outside the VM's NAT network.

## 10. Known limitations (single-node constraints)

- **One database node.** If `yb1` is down, uploads and restores stop. There is no Raft replication in the endterm build.
- **One MinIO node, one disk, one bucket.** `backups/` sits in the same bucket and volume as `originals/`. The backup protects against loss of a single object (accidental delete, corruption), *not* against loss of the MinIO volume or the laptop. Versioning helps against overwrites but is not an off-site copy.
- **One worker.** Throughput is serial; the lease logic is ready for a second worker but is not exercised here.
- **Backup lag window.** A file deleted before its job reaches `VERIFIED` cannot be restored (see RPO).
- **Whole-file hashing in memory** is fine for the 5 MiB limit but would need streaming for large files.
- **Everything runs on one host**, so process failure is demonstrated, host failure is not.

Plan for the final: three YugabyteDB nodes, two workers, wallet transfers with JSON receipts backed up through the same pipeline.

## 11. Contributions

I worked alone. I set up the Ubuntu VM and Docker, configured `.env` (RUN_ID, bucket, credentials), ran A1–A5 and the test suite, fixed the three deployment problems in §8, collected the evidence and screenshots, built the Git history and tags, and reviewed the modules in `app/pipeline/`, `app/server.py` and `tests/` so I can explain and change them.

## 12. AI-assistance disclosure

Parts of this repository were drafted with an AI assistant (Claude, Anthropic): the code scaffolding and the pipeline module split, the tests, the commit-history script, and drafts of this report and the slide outline. The design follows the lab's Part C reference code. I set up the VM and Docker, ran A1–A5 and the full test suite on my own machine, diagnosed and fixed the three deployment problems in §8, and reviewed every module so that I can explain and modify it. Every value in this report comes from my own run with RUN_ID `cw-endterm-02`. I take responsibility for every line of code and every result submitted.

## 13. References

1. CSS4004 lab handout, *Final Project: Campus Wallet Backup & Recovery, Full Lab* (§1, §2, Part A, Part C): architecture, routes, key layout and reference tests.
2. NIST, *FIPS 180-4: Secure Hash Standard (SHS)*, 2015. https://nvlpubs.nist.gov/nistpubs/FIPS/NIST.FIPS.180-4.pdf
3. Python Software Foundation, `hashlib` documentation (incremental `update()`). https://docs.python.org/3/library/hashlib.html
4. Amazon Web Services, *Checking object integrity in Amazon S3* (ETag vs. content checksums). https://docs.aws.amazon.com/AmazonS3/latest/userguide/checking-object-integrity.html
5. MinIO, source and documentation, https://github.com/minio/minio ; pinned image `coollabsio/minio`, https://hub.docker.com/r/coollabsio/minio
6. Boto3 S3 client reference. https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/s3.html
7. YugabyteDB, `yugabyted` reference. https://docs.yugabyte.com/preview/reference/configuration/yugabyted/
8. PostgreSQL documentation, `UPDATE … RETURNING` (atomic job claim). https://www.postgresql.org/docs/current/sql-update.html
9. Psycopg 3, passing parameters to SQL queries. https://www.psycopg.org/psycopg3/docs/basic/params.html
10. FastAPI documentation, *Request Files* and *Lifespan Events*. https://fastapi.tiangolo.com/tutorial/request-files/ ; https://fastapi.tiangolo.com/advanced/events/
11. Docker documentation, Compose file reference: services (healthcheck, depends_on). https://docs.docker.com/reference/compose-file/services/
12. pytest documentation. https://docs.pytest.org/en/stable/
13. M. Kleppmann, *Designing Data-Intensive Applications*, O'Reilly, 2017 (replication, faults, recovery); and *How to do distributed locking*, 2016 (leases and guarded completion). https://martin.kleppmann.com/2016/02/08/how-to-do-distributed-locking.html

## Appendix — run manifest

Copy of `evidence/run_manifest.txt` (lab D1):

```
Campus Wallet endterm run manifest (lab D1)

Student name / student ID: Zhanbulatov Ali
RUN_ID: cw-endterm-02
Git repository: https://github.com/pechennySudar/campus-wallet
Final commit hash: cd50f92 (all application code and tests that ran; the tagged commit on top adds only README, report, slides and evidence)
Endterm tag: endterm-pre-defense (also endterm), on the final commit of main
Host machine (OS, CPU, RAM): @HOST@
Docker / Docker Compose version: @DOCKER@
MinIO endpoint (local run): http://localhost:9000
MinIO image: coollabsio/minio:RELEASE.2025-10-15T17-29-55Z
S3 bucket name: cw-a****-endterm
Test start/end time with timezone: @START@ / @END@
Integration test result: tests/test_integration.py::test_upload_backup_loss_and_restore: 1 passed, 2 warnings in 3.98s; full suite: 29 passed, 21 warnings in 17.72s
Manual A3/A4 result: file 7d97a1bd-b8dd-443b-8e54-dbe649df1a83, 43 bytes, sha256 63a080315a862ade8e19322ae37efb859a5abfaeecdf35043d4df1e1c1fdbef1; job 310b01c7-a329-43a1-936f-a0763a66635f VERIFIED by worker-1 on attempt 1; original deleted (head-object 404); restore RESTORED with original_present=false; sha256 of sample.txt, backup-copy.txt and restored-copy.txt identical; RESTORE TEST PASSED
Worker-recovery test result: not part of the endterm (Part B)
DB-node failure test result: not part of the endterm (Part B)
Load-test result summary: not part of the endterm (Part B)
Known limitations: one YugabyteDB node, one MinIO node and one bucket on one host; backups share the volume with originals, so the setup protects against loss or corruption of an object, not loss of the disk or host; files deleted before VERIFIED cannot be restored; one worker.

Local deployment record (B8, final project only):
Docker Compose project name: campus-wallet
Deployment smoke-test results: not part of the endterm
Redeploy result: not part of the endterm
```
