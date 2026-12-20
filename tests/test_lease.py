"""B5 lease rules, checked directly against the database (run inside the api container).

    docker compose exec api pytest -q tests/test_lease.py

The real two-worker crash experiment is scripts/b5_lease_recovery.sh; these tests prove
the two SQL conditions behind it: an expired lease is reclaimed, and a stale worker
cannot complete a job it no longer owns.
"""
import os
import time
import uuid

import pytest

from app.config import settings
from app.db import connect
from app.models.manifest import ChecksumDigest, ObjectKeys
from app.pipeline.replicator import complete_job
from app.storage import put_bytes

RUN_ID = os.environ["RUN_ID"]


def make_job(status, worker_id, lease_seconds, attempts=1):
    """Catalogue an uploaded file whose backup job is owned by worker_id."""
    file_id, job_id = uuid.uuid4(), uuid.uuid4()
    data = f"lease test {uuid.uuid4()}".encode()
    keys = ObjectKeys.for_file(RUN_ID, file_id, "lease.txt")
    digest = ChecksumDigest.of_bytes(data)
    put_bytes(keys.original, data)
    with connect() as conn, conn.cursor() as cur:
        cur.execute("INSERT INTO files(file_id,run_id,owner_name,original_name,file_kind,"
                    "original_key,sha256,size_bytes,status) VALUES "
                    "(%s,%s,'lease-test','lease.txt','UPLOAD',%s,%s,%s,'UPLOADED')",
                    (file_id, RUN_ID, keys.original, digest.sha256, digest.size_bytes))
        cur.execute("INSERT INTO backup_jobs(job_id,file_id,status,worker_id,attempts,lease_until)"
                    " VALUES (%s,%s,%s,%s,%s,now()+(%s || ' seconds')::interval)",
                    (job_id, file_id, status, worker_id, attempts, str(lease_seconds)))
        conn.commit()
    return job_id, file_id, keys


def job(job_id):
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM backup_jobs WHERE job_id=%s", (job_id,))
        return cur.fetchone()


def wait_status(job_id, wanted, seconds=60):
    deadline = time.time() + seconds
    while time.time() < deadline:
        row = job(job_id)
        if row["status"] == wanted:
            return row
        time.sleep(1)
    pytest.fail(f"job {job_id} did not reach {wanted}: {job(job_id)}")


def test_expired_lease_of_a_dead_worker_is_reclaimed_by_a_live_worker():
    job_id, _, _ = make_job("RUNNING", "crashed-worker", lease_seconds=-1)
    row = wait_status(job_id, "VERIFIED")
    assert row["worker_id"] in {"worker-1", "worker-2"}
    assert row["attempts"] == 2


def test_live_lease_is_not_stolen():
    job_id, _, _ = make_job("RUNNING", "busy-worker", lease_seconds=6)
    time.sleep(3)
    row = job(job_id)
    assert row["status"] == "RUNNING" and row["worker_id"] == "busy-worker"
    row = wait_status(job_id, "VERIFIED", seconds=60)  # reclaimed only after expiry
    assert row["attempts"] == 2


def test_stale_worker_cannot_complete_a_job_it_no_longer_owns():
    job_id, file_id, keys = make_job("RUNNING", "new-owner", lease_seconds=4)
    assert complete_job(job_id, "stale-worker", file_id, keys.backup) is False
    row = job(job_id)
    assert row["status"] == "RUNNING" and row["worker_id"] == "new-owner"
    wait_status(job_id, "VERIFIED")  # the lease expires and a real worker finishes it
