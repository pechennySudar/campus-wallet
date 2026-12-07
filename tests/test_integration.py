"""Endterm integration tests (Part C). Wallet tests belong to the final project and are omitted."""
import hashlib
import os
import time
import uuid

import boto3
import httpx
import pytest

BASE = os.getenv("API_URL", "http://localhost:8000")
TOKEN = os.environ["ADMIN_TOKEN"]
RUN_ID = os.environ["RUN_ID"]
BUCKET = os.environ["S3_BUCKET"]
HEADERS = {"X-Admin-Token": TOKEN}
client = httpx.Client(base_url=BASE, timeout=30)
s3 = boto3.client(
    "s3",
    endpoint_url=os.getenv("S3_ENDPOINT_URL") or "http://localhost:9000",
)


def wait_file(file_id, wanted, seconds=45):
    deadline = time.time() + seconds
    while time.time() < deadline:
        response = client.get(f"/files/{file_id}")
        if response.status_code == 200 and response.json()["file"]["status"] in wanted:
            return response.json()
        time.sleep(1)
    pytest.fail(f"File {file_id} did not reach {wanted}")


def test_health():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["run_id"] == RUN_ID


def test_upload_backup_loss_and_restore():
    content = f"original evidence for {RUN_ID} {uuid.uuid4()}".encode()
    response = client.post(f"/files?owner_name=pytest", files={"file": ("evidence.txt", content)},
                           headers=HEADERS)
    assert response.status_code == 201, response.text
    file_id = response.json()["file_id"]
    wait_file(file_id, {"BACKED_UP"})
    listing = s3.list_objects_v2(Bucket=BUCKET, Prefix=f"originals/{RUN_ID}/{file_id}/")
    original_key = listing["Contents"][0]["Key"]
    s3.delete_object(Bucket=BUCKET, Key=original_key)
    restored = client.post(f"/files/{file_id}/restore", headers=HEADERS)
    assert restored.status_code == 200, restored.text
    downloaded = client.get(f"/files/{file_id}/download/restored")
    assert downloaded.content == content
    assert hashlib.sha256(downloaded.content).hexdigest() == response.json()["sha256"]
