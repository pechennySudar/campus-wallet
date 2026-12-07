"""Pure unit tests: no database or MinIO needed (`pytest -q tests/test_unit_pipeline.py`)."""
import hashlib
import uuid

import pytest

from app.models.manifest import ChecksumDigest, ObjectKeys
from app.pipeline import PipelineError
from app.pipeline.ingest import clean_filename, validate_owner


def test_chunked_digest_matches_one_shot_sha256():
    data = bytes(range(256)) * 200  # 51,200 bytes = 6.25 chunks of 8 KB
    digest = ChecksumDigest.of_bytes(data)
    assert digest.sha256 == hashlib.sha256(data).hexdigest()
    assert digest.size_bytes == len(data)


def test_sidecar_round_trip_uses_sha256sum_format():
    digest = ChecksumDigest.of_bytes(b"receipt")
    sidecar = digest.sidecar("dorm_electricity_bill.pdf")
    assert sidecar == f"{digest.sha256}  dorm_electricity_bill.pdf\n".encode()
    assert ChecksumDigest.parse_sidecar(sidecar) == digest.sha256


@pytest.mark.parametrize("bad", [b"", b"nothex  x\n", b"ABC" * 30])
def test_malformed_sidecar_is_rejected(bad):
    with pytest.raises(ValueError):
        ChecksumDigest.parse_sidecar(bad)


def test_object_keys_follow_lab_layout():
    file_id = uuid.UUID("11111111-2222-3333-4444-555555555555")
    keys = ObjectKeys.for_file("cw-endterm-02", file_id, "lab_adapter_receipt.jpg")
    suffix = "cw-endterm-02/11111111-2222-3333-4444-555555555555/lab_adapter_receipt.jpg"
    assert keys.original == f"originals/{suffix}"
    assert keys.backup == f"backups/{suffix}"
    assert keys.restored == f"restored/{suffix}"
    assert keys.backup_sidecar == f"backups/{suffix}.sha256"


@pytest.mark.parametrize("raw,expected", [
    ("sample.txt", "sample.txt"),
    ("../../etc/passwd", "passwd"),
    ("C:\\Users\\a\\bill.pdf", "bill.pdf"),
])
def test_clean_filename_strips_paths(raw, expected):
    assert clean_filename(raw) == expected


@pytest.mark.parametrize("raw", ["", "..", "/", "bad\x00name"])
def test_clean_filename_rejects_bad_names(raw):
    with pytest.raises(PipelineError) as err:
        clean_filename(raw)
    assert err.value.status_code == 422


def test_owner_name_length_is_validated():
    assert validate_owner(" student-a ") == "student-a"
    with pytest.raises(PipelineError):
        validate_owner("x" * 61)
