"""Custom resilience tests (CLAUDE.md). Run against the live stack inside the api container:

    docker compose exec api pytest -q tests/test_resilience.py
"""
import hashlib
import os
import time
import uuid

import boto3
import httpx
import pytest
from botocore.exceptions import ClientError

from app.storage import ensure_bucket

BASE = os.getenv("API_URL", "http://localhost:8000")
TOKEN = os.environ["ADMIN_TOKEN"]
RUN_ID = os.environ["RUN_ID"]
BUCKET = os.environ["S3_BUCKET"]
ENDPOINT = os.getenv("S3_ENDPOINT_URL") or "http://localhost:9000"
HEADERS = {"X-Admin-Token": TOKEN}
client = httpx.Client(base_url=BASE, timeout=30)
s3 = boto3.client("s3", endpoint_url=ENDPOINT)

# Distinct sample receipts (small synthetic bodies with the real magic bytes).
DORM_BILL = (b"%PDF-1.4\n% dorm electricity bill, room 412, Nov 2026, "
             + RUN_ID.encode() + b"\n%%EOF\n")
ADAPTER_JPG = (b"\xff\xd8\xff\xe0\x00\x10JFIF\x00lab adapter receipt "
               + RUN_ID.encode() + b"\xff\xd9")


def upload(name, data, owner="resilience-test"):
    response = client.post(f"/files?owner_name={owner}", files={"file": (name, data)},
                           headers=HEADERS)
    assert response.status_code == 201, response.text
    return response.json()


def wait_backed_up(file_id, seconds=45):
    deadline = time.time() + seconds
    while time.time() < deadline:
        body = client.get(f"/files/{file_id}").json()
        if body["file"]["status"] == "BACKED_UP" and body["backup_job"]["status"] == "VERIFIED":
            return body
        time.sleep(1)
    pytest.fail(f"File {file_id} was not backed up in {seconds}s")


def keys(file_id, name):
    suffix = f"{RUN_ID}/{file_id}/{name}"
    return f"originals/{suffix}", f"backups/{suffix}", f"restored/{suffix}"


# 1. Tampered backup detection ------------------------------------------------

def test_tampered_backup_blocks_restore_and_raises_integrity_alert():
    name = "dorm_electricity_bill.pdf"
    uploaded = upload(name, DORM_BILL)
    file_id = uploaded["file_id"]
    wait_backed_up(file_id)
    original_key, backup_key, restored_key = keys(file_id, name)

    s3.put_object(Bucket=BUCKET, Key=backup_key, Body=DORM_BILL.replace(b"412", b"999"))
    s3.delete_object(Bucket=BUCKET, Key=original_key)

    response = client.post(f"/files/{file_id}/restore", headers=HEADERS)
    assert response.status_code == 409, response.text
    assert "integrity" in response.json()["detail"].lower()

    details = client.get(f"/files/{file_id}").json()
    assert details["file"]["status"] == "BACKED_UP"  # never marked RESTORED
    with pytest.raises(ClientError):
        s3.head_object(Bucket=BUCKET, Key=restored_key)
    audit = client.get(f"/files/{file_id}/audit").json()
    assert audit[-1]["outcome"] == "BLOCKED"
    assert audit[-1]["original_present"] is False
    assert audit[-1]["observed_sha256"] != uploaded["sha256"]


def test_tampered_sidecar_blocks_restore():
    name = "lab_adapter_receipt.jpg"
    file_id = upload(name, ADAPTER_JPG)["file_id"]
    wait_backed_up(file_id)
    _, backup_key, _ = keys(file_id, name)
    s3.put_object(Bucket=BUCKET, Key=backup_key + ".sha256", Body=b"0" * 64 + b"  x\n")
    response = client.post(f"/files/{file_id}/restore", headers=HEADERS)
    assert response.status_code == 409
    assert "sidecar" in response.json()["detail"]


def test_sidecar_written_and_lost_original_restores_byte_identical():
    name = "lab_adapter_receipt.jpg"
    uploaded = upload(name, ADAPTER_JPG)
    file_id = uploaded["file_id"]
    wait_backed_up(file_id)
    original_key, backup_key, _ = keys(file_id, name)

    sidecar = s3.get_object(Bucket=BUCKET, Key=backup_key + ".sha256")["Body"].read().decode()
    assert sidecar == f"{uploaded['sha256']}  {name}\n"
    originals = s3.list_objects_v2(Bucket=BUCKET, Prefix=f"originals/{RUN_ID}/{file_id}/")
    assert [o["Key"] for o in originals["Contents"]] == [original_key]

    s3.delete_object(Bucket=BUCKET, Key=original_key)
    assert client.get(f"/files/{file_id}/download/original").status_code == 404
    restored = client.post(f"/files/{file_id}/restore", headers=HEADERS)
    assert restored.status_code == 200, restored.text
    assert restored.json()["original_present"] is False
    body = client.get(f"/files/{file_id}/download/restored").content
    assert body == ADAPTER_JPG
    assert hashlib.sha256(body).hexdigest() == uploaded["sha256"]
    assert client.get(f"/files/{file_id}").json()["file"]["status"] == "RESTORED"


# 2. Automatic bucket provisioning ---------------------------------------------

def test_bucket_is_provisioned_private_on_a_clean_volume():
    fresh = f"cw-provision-{uuid.uuid4().hex[:12]}"
    try:
        assert ensure_bucket(fresh, s3) is True       # created from nothing
        assert ensure_bucket(fresh, s3) is False      # idempotent on restart
        s3.head_bucket(Bucket=fresh)
        with pytest.raises(ClientError) as policy:
            s3.get_bucket_policy(Bucket=fresh)
        assert policy.value.response["Error"]["Code"] == "NoSuchBucketPolicy"
        s3.put_object(Bucket=fresh, Key="probe.txt", Body=b"private")
        anonymous = httpx.get(f"{ENDPOINT}/{fresh}/probe.txt", timeout=10)
        assert anonymous.status_code == 403
    finally:
        for obj in s3.list_objects_v2(Bucket=fresh).get("Contents", []):
            s3.delete_object(Bucket=fresh, Key=obj["Key"])
        s3.delete_bucket(Bucket=fresh)


def test_configured_bucket_exists_and_rejects_anonymous_reads():
    s3.head_bucket(Bucket=BUCKET)
    assert httpx.get(f"{ENDPOINT}/{BUCKET}/", timeout=10).status_code == 403


# 3. Validation errors ----------------------------------------------------------

def test_upload_requires_admin_token():
    response = client.post("/files", files={"file": ("a.txt", b"x")})
    assert response.status_code == 401


def test_malformed_multipart_is_rejected():
    response = client.post("/files", headers={**HEADERS,
                           "Content-Type": "multipart/form-data; boundary=broken"},
                           content=b"--not-the-boundary\r\ngarbage\r\n")
    assert response.status_code in (400, 422)


def test_missing_file_field_is_rejected():
    response = client.post("/files", headers=HEADERS, data={"note": "no file here"})
    assert response.status_code == 422


def test_empty_file_is_rejected():
    response = client.post("/files", headers=HEADERS, files={"file": ("empty.txt", b"")})
    assert response.status_code == 422


@pytest.mark.parametrize("path", ["/files/not-a-uuid", "/files/not-a-uuid/download/original"])
def test_malformed_file_id_is_rejected(path):
    assert client.get(path).status_code == 422


def test_unknown_file_id_returns_404():
    missing = uuid.uuid4()
    assert client.get(f"/files/{missing}").status_code == 404
    assert client.get(f"/files/{missing}/download/original").status_code == 404
    assert client.post(f"/files/{missing}/restore", headers=HEADERS).status_code == 404


def test_unknown_copy_kind_is_rejected():
    file_id = upload("dorm_electricity_bill.pdf", DORM_BILL)["file_id"]
    assert client.get(f"/files/{file_id}/download/everything").status_code == 422
