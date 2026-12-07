"""Stage 1: validate an upload, hash it in 8 KB chunks, write the original, queue a backup job."""
import logging
import uuid
from pathlib import PurePosixPath, PureWindowsPath

from fastapi import UploadFile

from ..config import settings
from ..db import connect
from ..models.manifest import ChecksumDigest, ObjectKeys, ReceiptRecord
from ..storage import delete_object, put_bytes
from . import PipelineError

log = logging.getLogger("ingest")


def clean_filename(raw: str | None) -> str:
    """Keep only the last path component so a name cannot escape its S3 prefix."""
    name = PurePosixPath(PureWindowsPath(raw or "").name).name.strip()
    if not name or name in {".", ".."} or len(name) > 200:
        raise PipelineError(422, "A file name of 1-200 characters is required")
    if any(ord(c) < 32 for c in name):
        raise PipelineError(422, "File name contains control characters")
    return name


def validate_owner(owner_name: str) -> str:
    owner = (owner_name or "").strip()
    if not 1 <= len(owner) <= 60:
        raise PipelineError(422, "owner_name must contain 1-60 characters")
    return owner


async def read_chunked(upload: UploadFile, chunk_bytes: int, max_bytes: int):
    """Read the upload in fixed-size chunks; stop as soon as it exceeds max_bytes."""
    chunks, total = [], 0
    while True:
        chunk = await upload.read(chunk_bytes)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise PipelineError(413, "Maximum file size is 5 MiB")
        chunks.append(chunk)
    if total == 0:
        raise PipelineError(422, "Empty files are not allowed")
    return chunks


async def ingest_upload(upload: UploadFile, owner_name: str) -> ReceiptRecord:
    owner = validate_owner(owner_name)
    name = clean_filename(upload.filename)
    chunks = await read_chunked(upload, settings.chunk_bytes, settings.max_file_bytes)
    digest = ChecksumDigest.of_chunks(chunks)
    data = b"".join(chunks)

    file_id = uuid.uuid4()
    keys = ObjectKeys.for_file(settings.run_id, file_id, name)
    stored = put_bytes(keys.original, data, upload.content_type or "application/octet-stream")
    if stored != digest.sha256:  # both are computed locally, but keep the invariant explicit
        delete_object(keys.original)
        raise PipelineError(500, "Chunked digest and stored digest differ")

    record = ReceiptRecord(file_id=file_id, run_id=settings.run_id, owner_name=owner,
                           original_name=name, sha256=digest.sha256,
                           size_bytes=digest.size_bytes, status="UPLOADED",
                           original_key=keys.original)
    try:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO files(file_id,run_id,owner_name,original_name,"
                "file_kind,original_key,sha256,size_bytes,status) "
                "VALUES (%s,%s,%s,%s,'UPLOAD',%s,%s,%s,'UPLOADED')",
                (file_id, settings.run_id, owner, name, keys.original,
                 digest.sha256, digest.size_bytes),
            )
            cur.execute("INSERT INTO backup_jobs(job_id,file_id,status) VALUES (%s,%s,'PENDING')",
                        (uuid.uuid4(), file_id))
            conn.commit()
    except Exception:
        # Catalogue write failed: remove the orphan object so S3 and the catalogue agree.
        delete_object(keys.original)
        raise
    log.info("[INGEST-OK] file_id=%s run_id=%s name=%s size=%s sha256=%s key=%s",
             file_id, settings.run_id, name, digest.size_bytes, digest.sha256, keys.original)
    return record
