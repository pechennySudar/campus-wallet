# Campus Wallet endterm: A1–A5 terminal walkthrough (v2)

Status: **checked against the real code** in `campus-wallet/`. The expected output below is
copied from a real sandbox run (`sandbox-run/a1a2.log`, `a3a4.log`, `a5.log`), with the RUN_ID
switched to `cw-endterm-02` (the value now in `.env.example`) and the hashes and sizes recomputed for
it. Bucket: `cw-alikhan-endterm`. Your UUIDs, times, container name
prefixes and image names will differ. Because `sample.txt` contains only your RUN_ID, its SHA-256 is always
`63a08031…dbef1` when RUN_ID is cw-endterm-02.

Run everything from the repository root in **bash** (Linux, macOS, or Git Bash / WSL on Windows).
Prerequisites: Docker Desktop or Docker Engine with Compose v2, AWS CLI v2, Python 3.12, `curl`.
On macOS, use `shasum -a 256` wherever this says `sha256sum` (same output format).

> **Two gotchas**
> 1. Run `set -a; source .env; set +a` in **every new terminal** before any `docker compose` or
>    `aws` command. If your shell already has other `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY`
>    values exported, they override `.env` and MinIO will reject you or start with the wrong password.
> 2. `yb1` runs with `user: root` in `docker-compose.yml`. The build set this on purpose, so leave it
>    in place.

---

## A1. Prepare MinIO and local configuration

```bash
cp .env.example .env
# Edit .env now. Change at least:
#   RUN_ID=cw-endterm-02               (never leave CWFB-STUDENT01-RUN01 or CWFB-DEFAULT-RUN)
#   ADMIN_TOKEN=<long random string>   e.g. python3 -c "import secrets;print(secrets.token_urlsafe(32))"
#   S3_BUCKET=cw-alikhan-endterm       (lowercase, 3-63 chars, no underscores)
#   AWS_ACCESS_KEY_ID=<minio user>
#   AWS_SECRET_ACCESS_KEY=<minio password, at least 8 chars>

git check-ignore .env && echo ".env is ignored by Git"

set -a; source .env; set +a
echo "RUN_ID=$RUN_ID  S3_BUCKET=$S3_BUCKET"
mkdir -p evidence
```

Expected:
```
.env
.env is ignored by Git
RUN_ID=cw-endterm-02  S3_BUCKET=cw-alikhan-endterm
```

Start MinIO and wait for its healthcheck (`mc ready local`):

```bash
docker compose up -d minio
until [ "$(docker inspect -f '{{.State.Health.Status}}' "$(docker compose ps -q minio)")" = healthy ]; do sleep 2; done
docker compose ps minio --format '{{.Service}} {{.Status}}'
```

Expected:
```
 Container campus-wallet-minio-1 Started
minio Up 5 seconds (healthy)
```

Open http://localhost:9001 and sign in with `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` (screenshot
for evidence). Create the bucket, turn on versioning, and prove the bucket is private:

```bash
aws s3api create-bucket --bucket "$S3_BUCKET" --endpoint-url http://localhost:9000

aws s3api put-bucket-versioning --bucket "$S3_BUCKET" \
  --endpoint-url http://localhost:9000 \
  --versioning-configuration Status=Enabled && echo versioning-on

curl -s -o /dev/null -w 'anonymous list -> HTTP %{http_code}\n' "http://localhost:9000/$S3_BUCKET/"
```

Expected:
```
{
    "Location": "/cw-alikhan-endterm"
}
versioning-on
anonymous list -> HTTP 403
```

The API and worker also create the bucket (private) on startup if it is missing, which is what
`test_bucket_is_provisioned_private_on_a_clean_volume` checks. In this walkthrough A1 runs first, so
`create-bucket` succeeds normally. If you ever see `BucketAlreadyOwnedByYou`, the app made it
first; carry on.

---

## A2. Start the single-node endterm system

```bash
docker compose up -d yb1
until docker compose exec yb1 postgres/bin/pg_isready -U yugabyte -h yb1; do sleep 2; done

docker compose up --build -d api backup-worker-1
docker compose ps --format 'table {{.Service}}\t{{.Image}}\t{{.Status}}'
curl -s http://localhost:8000/health | tee evidence/a2_health.json; echo
```

Expected:
```
yb1:5433 - no response
yb1:5433 - no response
yb1:5433 - accepting connections
SERVICE           IMAGE                                           STATUS
api               campus-wallet-api                               Up 6 seconds (health: starting)
backup-worker-1   campus-wallet-backup-worker-1                   Up 8 seconds
minio             coollabsio/minio:RELEASE.2025-10-15T17-29-55Z   Up 24 seconds (healthy)
yb1               yugabytedb/yugabyte:2026.1.3.2-b1               Up 18 seconds (healthy)
{"status":"ok","run_id":"cw-endterm-02"}
```

A few `no response` lines are normal while YugabyteDB starts. `api` shows `(health: starting)` for
up to 30 s; that is its healthcheck interval, not a fault. The api and worker wait for `yb1` and
`minio` to be healthy before starting.

Checkpoint: four services running, `/health` shows `status: ok` and **your** RUN_ID.

---

## A3. Upload a file and verify its backup

```bash
printf 'Campus recovery evidence for %s\n' "$RUN_ID" > sample.txt

curl -s -X POST 'http://localhost:8000/files?owner_name=student-a' \
  -H "X-Admin-Token: $ADMIN_TOKEN" \
  -F 'file=@sample.txt' | tee evidence/a3_upload.json; echo
```

Expected (HTTP 201):
```
{"file_id":"1b0b8d0b-4414-4bdb-bb69-6f40bbac6d35","sha256":"63a080315a862ade8e19322ae37efb859a5abfaeecdf35043d4df1e1c1fdbef1","status":"UPLOADED","run_id":"cw-endterm-02"}
```

Save the file_id and expected hash without copying them by hand:

```bash
export FILE_ID=$(python3 -c "import json;print(json.load(open('evidence/a3_upload.json'))['file_id'])")
export EXPECTED_SHA=$(python3 -c "import json;print(json.load(open('evidence/a3_upload.json'))['sha256'])")
echo "FILE_ID=$FILE_ID"
sha256sum sample.txt
```

Expected:
```
FILE_ID=1b0b8d0b-4414-4bdb-bb69-6f40bbac6d35
63a080315a862ade8e19322ae37efb859a5abfaeecdf35043d4df1e1c1fdbef1  sample.txt
```
The `sha256sum` value equals `sha256` in the upload response.

Wait for the worker, then show the catalogue and the worker log:

```bash
until curl -s "http://localhost:8000/files/$FILE_ID" | grep -q '"BACKED_UP"'; do sleep 1; done
curl -s "http://localhost:8000/files/$FILE_ID" | python3 -m json.tool | tee evidence/a3_catalogue.json

docker compose logs --tail=50 backup-worker-1 | grep BACKUP-VERIFIED | tee evidence/a3_worker_log.txt
```

Expected:
```json
{
    "file": {
        "file_id": "1b0b8d0b-4414-4bdb-bb69-6f40bbac6d35",
        "run_id": "cw-endterm-02",
        "owner_name": "student-a",
        "original_name": "sample.txt",
        "file_kind": "UPLOAD",
        "sha256": "63a080315a862ade8e19322ae37efb859a5abfaeecdf35043d4df1e1c1fdbef1",
        "size_bytes": 43,
        "status": "BACKED_UP"
    },
    "backup_job": {
        "status": "VERIFIED",
        "worker_id": "worker-1",
        "attempts": 1,
        "last_error": null
    }
}
```
```
backup-worker-1-1  | 2026-12-05 15:48:04,093 INFO replicator [BACKUP-VERIFIED] file_id=1b0b8d0b-4414-4bdb-bb69-6f40bbac6d35 job=31036a1f-2bf6-4e95-96f0-08178ac3c01d attempts=1 sha256=63a080315a862ade8e19322ae37efb859a5abfaeecdf35043d4df1e1c1fdbef1 key=backups/cw-endterm-02/1b0b8d0b-4414-4bdb-bb69-6f40bbac6d35/sample.txt
```
`size_bytes` is 30 plus the length of your RUN_ID (43 for cw-endterm-02). `GET /files` lists every
catalogue record for your RUN_ID if you want to show the whole catalogue.

Verify the S3 objects independently with the AWS CLI:

```bash
aws s3 ls "s3://$S3_BUCKET/originals/$RUN_ID/$FILE_ID/" --recursive --endpoint-url http://localhost:9000
aws s3 ls "s3://$S3_BUCKET/backups/$RUN_ID/$FILE_ID/"   --recursive --endpoint-url http://localhost:9000

aws s3 cp "s3://$S3_BUCKET/backups/$RUN_ID/$FILE_ID/sample.txt" backup-copy.txt \
  --endpoint-url http://localhost:9000

sha256sum sample.txt backup-copy.txt | tee evidence/a3_hash_compare.txt
```

Expected:
```
2026-12-05 15:48:03         43 originals/cw-endterm-02/1b0b8d0b-4414-4bdb-bb69-6f40bbac6d35/sample.txt
2026-12-05 15:48:04         43 backups/cw-endterm-02/1b0b8d0b-4414-4bdb-bb69-6f40bbac6d35/sample.txt
2026-12-05 15:48:04         77 backups/cw-endterm-02/1b0b8d0b-4414-4bdb-bb69-6f40bbac6d35/sample.txt.sha256
download: s3://cw-alikhan-endterm/backups/cw-endterm-02/1b0b8d0b-4414-4bdb-bb69-6f40bbac6d35/sample.txt to ./backup-copy.txt
63a080315a862ade8e19322ae37efb859a5abfaeecdf35043d4df1e1c1fdbef1  sample.txt
63a080315a862ade8e19322ae37efb859a5abfaeecdf35043d4df1e1c1fdbef1  backup-copy.txt
```
`originals/` holds one object; `backups/` holds the copy plus its `sample.txt.sha256` digest, written
by the worker in `sha256sum` format (64-char hash, two spaces, file name). Restore checks the backup
against it. To show it:
`aws s3 cp "s3://$S3_BUCKET/backups/$RUN_ID/$FILE_ID/sample.txt.sha256" - --endpoint-url http://localhost:9000`

Checkpoint: both hashes identical, catalogue `BACKED_UP`, job `VERIFIED`. Screenshot all three
together, not only the S3 listing.

---

## A4. Simulate original loss and restore it

Find the original key, delete **only** that object, and prove it is gone:

```bash
export ORIGINAL_KEY=$(aws s3api list-objects-v2 --bucket "$S3_BUCKET" \
  --endpoint-url http://localhost:9000 \
  --prefix "originals/$RUN_ID/$FILE_ID/" --query 'Contents[0].Key' --output text)
echo "$ORIGINAL_KEY"

docker compose exec api python scripts/simulate_loss.py "$ORIGINAL_KEY" | tee evidence/a4_loss.txt

aws s3api head-object --bucket "$S3_BUCKET" --key "$ORIGINAL_KEY" \
  --endpoint-url http://localhost:9000 2>&1 | tee -a evidence/a4_loss.txt || true

curl -s "http://localhost:8000/files/$FILE_ID/download/original" | tee -a evidence/a4_loss.txt; echo
```

Expected:
```
originals/cw-endterm-02/1b0b8d0b-4414-4bdb-bb69-6f40bbac6d35/sample.txt
Deleted original object for the recovery exercise: originals/cw-endterm-02/1b0b8d0b-4414-4bdb-bb69-6f40bbac6d35/sample.txt

An error occurred (404) when calling the HeadObject operation: Not Found
{"detail":"The original object is missing from storage: originals/cw-endterm-02/1b0b8d0b-4414-4bdb-bb69-6f40bbac6d35/sample.txt"}
```
The last line is the API's own download route returning 404. Versioning is on, so the delete leaves a
delete marker, but a plain `head-object` still returns 404, which is what the rubric asks for. The
backup is untouched (rerun the `aws s3 ls …/backups/…` command from A3 to show it).

Restore from the verified backup and compare byte for byte:

```bash
curl -s -X POST "http://localhost:8000/files/$FILE_ID/restore" \
  -H "X-Admin-Token: $ADMIN_TOKEN" | tee evidence/a4_restore.json; echo

curl -s -L "http://localhost:8000/files/$FILE_ID/download/restored" -o restored-copy.txt

{ sha256sum sample.txt restored-copy.txt
  cmp sample.txt restored-copy.txt && echo 'RESTORE TEST PASSED'; } | tee evidence/a4_hash_compare.txt

docker compose logs --tail=30 api | grep -E 'INGEST-OK|LOSS-DETECTED|RESTORE-COMPLETE' | tee evidence/a4_api_log.txt
```

Expected:
```
{"file_id":"1b0b8d0b-4414-4bdb-bb69-6f40bbac6d35","status":"RESTORED","restored_key":"restored/cw-endterm-02/1b0b8d0b-4414-4bdb-bb69-6f40bbac6d35/sample.txt","sha256":"63a080315a862ade8e19322ae37efb859a5abfaeecdf35043d4df1e1c1fdbef1","original_present":false,"run_id":"cw-endterm-02"}
63a080315a862ade8e19322ae37efb859a5abfaeecdf35043d4df1e1c1fdbef1  sample.txt
63a080315a862ade8e19322ae37efb859a5abfaeecdf35043d4df1e1c1fdbef1  restored-copy.txt
RESTORE TEST PASSED
api-1  | 2026-12-05 15:48:03,935 INFO ingest [INGEST-OK] file_id=1b0b8d0b-… run_id=cw-endterm-02 name=sample.txt size=43 sha256=63a08031… key=originals/cw-endterm-02/1b0b8d0b-…/sample.txt
api-1  | 2026-12-05 15:48:10,259 WARNING recovery [LOSS-DETECTED] file_id=1b0b8d0b-… missing=originals/cw-endterm-02/1b0b8d0b-…/sample.txt
api-1  | 2026-12-05 15:48:10,349 INFO recovery [RESTORE-COMPLETE] file_id=1b0b8d0b-… sha256=63a08031… original_present=False key=restored/cw-endterm-02/1b0b8d0b-…/sample.txt
```
(Log lines shortened with `…` here; yours print full IDs and hashes.) `original_present: false` is the
API confirming the original really was missing when it restored.

Evidence checklist (all in `evidence/`): upload response with file_id, RUN_ID and sha256
(`a3_upload.json`); catalogue with BACKED_UP and VERIFIED (`a3_catalogue.json`); deletion and failed
head-object (`a4_loss.txt`); restore response, matching hashes and RESTORE TEST PASSED
(`a4_restore.json`, `a4_hash_compare.txt`).

---

## A5. Endterm tests

```bash
docker compose exec api pytest -q tests/test_integration.py::test_upload_backup_loss_and_restore \
  2>&1 | tee evidence/a5_pytest_integration.txt

docker compose exec api pytest -q tests/ 2>&1 | tee evidence/a5_pytest_all.txt
```

Expected (the `DeprecationWarning` comes from boto3 itself, not this code, and is harmless):
```
.                                                                        [100%]
…
1 passed, 2 warnings in 2.60s
.............................                                            [100%]
…
29 passed, 21 warnings in 8.32s
```

The full run is 29 tests: 2 in `test_integration.py`, 13 in `test_resilience.py` (tampered backup
raises `[INTEGRITY-ALERT]` and blocks restore, tampered `.sha256` blocks restore, bucket provisioned
private on a clean volume, anonymous reads rejected, missing token, malformed multipart, missing file
field, empty file, malformed file id ×2, unknown file id, unknown copy kind), and 14 unit tests in
`test_unit_pipeline.py`. No wallet tests exist in this build, so running the whole folder is safe.

---

## 5–7 minute live demo order

1. `docker compose ps` and `curl /health` (RUN_ID visible). ~30 s
2. A3 upload, wait loop, catalogue JSON, `[BACKUP-VERIFIED]` log line. ~1.5 min
3. A3 S3 listing (original, backup, `.sha256`) and `sha256sum sample.txt backup-copy.txt`. ~1 min
4. A4 delete original, 404 head-object, 404 from the API. ~1 min
5. A4 restore, `sha256sum` + `RESTORE TEST PASSED`, `[RESTORE-COMPLETE]` log line. ~1 min
6. A5 integration test, one line. ~30 s

Rehearse once beforehand so images are built and YugabyteDB is warm; a cold
`docker compose up --build` can take several minutes.

## Reset between rehearsals

```bash
docker compose down -v          # deletes MinIO and YugabyteDB volumes: all objects and catalogue rows
rm -f sample.txt backup-copy.txt restored-copy.txt
```
Only do this before a rehearsal, never after the evidence run you plan to submit.
