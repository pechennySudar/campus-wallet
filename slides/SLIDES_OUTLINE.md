# Endterm Pre-Defense — 5 Slides (5–7 min incl. live demo)

> The lab (A5) fixes the slide order: (1) problem and scope, (2) architecture and S3 keys, (3) checksum backup implementation, (4) loss/restore evidence, (5) limitations and final wallet plan. CLAUDE.md asks for failure modes, two-stage verification, live loss/restore demo steps, test outcomes and limitations. The outline below covers both with the lab order kept.
> **[FILL]** = value from your own run. Every slide footer: `RUN_ID: cw-endterm-02 · commit [FILL short hash]`.

---

## Slide 1 — Problem, scope and failure modes (≈45 s)

**Title:** What happens when the original file disappears?

- Campus Wallet stores uploads in MinIO (local S3). One object can be deleted by mistake or silently corrupted.
- Endterm goal: detect the loss and restore **byte-identical** data, with proof.
- Failure modes handled:
  - original object deleted → restore from verified backup
  - original corrupted before backup → worker refuses to copy it (hash ≠ catalogue)
  - backup tampered → restore blocked, integrity alert
  - worker crash mid-job → lease expires, job is reclaimed
- Scope: 1 YugabyteDB node, FastAPI, 1 worker, 1 private MinIO bucket. No wallet yet.

**Speaker note:** One sentence on why checksums: "a copy we cannot verify is not a backup."

## Slide 2 — Architecture and S3 keys (≈60 s)

**Visual:** the box diagram from REPORT.md §2 (api ↔ yb1, api → MinIO, worker ↔ yb1 + MinIO).

- Pipeline stages: **ingest → replicate → recover**, one module each in `app/pipeline/`.
- Catalogue in YugabyteDB: `files` (status, sha256, size, keys) and `backup_jobs` (status, worker, attempts, lease).
- One private bucket, three prefixes:
  - `originals/$RUN_ID/$FILE_ID/<name>`
  - `backups/$RUN_ID/$FILE_ID/<name>` (+ `.sha256`)
  - `restored/$RUN_ID/$FILE_ID/<name>`
- MinIO pinned to `coollabsio/minio:RELEASE.2025-10-15T17-29-55Z`, ports 9000 (S3) / 9001 (console). `.env` never committed.

**Speaker note:** RUN_ID in the key → every object traces to one run and one catalogue row.

## Slide 3 — Checksum backup: two-stage verification (≈60 s)

**Visual:** state diagram `UPLOADED → BACKED_UP → RESTORED` and job `PENDING → RUNNING → VERIFIED | FAILED`.

1. Ingest hashes the upload in 8 KB chunks (SHA-256) and stores it in the catalogue.
2. Worker claims the job atomically (`UPDATE … RETURNING`, lease 15 s).
3. **Check 1:** original hash = catalogue? Otherwise stop.
4. Copy to `backups/`, write `.sha256`, download again.
5. **Check 2:** backup hash = catalogue? Then `VERIFIED` + `BACKED_UP` in one transaction.
- Failures: retry up to 3 attempts, then `FAILED` with `last_error`.
- Restore adds a 3rd check: backup verified again **before** writing `restored/`.

**Speaker note:** Show `[BACKUP-VERIFIED]` log line.

## Slide 4 — Live demo: loss and restore evidence (≈2.5–3 min)

**Run live, keep screenshots as backup.** Commands are the lab's A3/A4:

1. `curl …/health` → `status: ok`, your RUN_ID.
2. Upload `sample.txt` → note `file_id`, `sha256`.
3. `curl …/files/$FILE_ID` → `BACKED_UP` + `VERIFIED`; `docker compose logs backup-worker-1`.
4. `aws s3 ls` originals and backups; `sha256sum sample.txt backup-copy.txt` match.
5. `simulate_loss.py "$ORIGINAL_KEY"` → `head-object` returns 404.
6. `POST …/restore` → `RESTORED`; download restored copy.
7. `sha256sum sample.txt restored-copy.txt` + `cmp … && echo 'RESTORE TEST PASSED'`.

**Test outcomes (from saved raw output):**

| Test | Result |
|---|---|
| `test_upload_backup_loss_and_restore` | `[FILL: "1 passed in …s"]` |
| `tests/test_resilience.py` (tamper, provisioning, validation) | `[FILL]` |
| Measured backup lag (upload → BACKED_UP) | `[FILL] s` |
| Measured restore time | `[FILL] s` |

## Slide 5 — Limitations and final wallet plan (≈45 s)

- Single node everywhere: if `yb1` or MinIO stops, uploads and restores stop.
- Backups share the bucket, volume and laptop with originals → protects against object loss, **not** disk or host loss.
- Files deleted before `VERIFIED` cannot be restored (RPO = backup lag).
- One worker, serial throughput.
- **Final project plan:** 3 YugabyteDB nodes (Raft), 2 workers using the same lease, wallet transfers with double-entry ledger, JSON receipts backed up and verified through this same pipeline.

**Close:** "Upload, verify twice, lose the original, restore identical bytes, prove it with the hash."
