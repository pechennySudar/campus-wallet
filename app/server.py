"""FastAPI entrypoint for the endterm file catalogue (routes and response shapes follow Part C)."""
import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse

from .config import settings
from .db import connect, init_db
from .models.manifest import ReceiptRecord
from .pipeline import PipelineError
from .pipeline.ingest import ingest_upload
from .pipeline.recovery import audit_trail, restore
from .storage import ensure_bucket, is_missing, s3

log = logging.getLogger("server")
COPY_KINDS = {"original", "backup", "restored"}


@asynccontextmanager
async def lifespan(_app):
    init_db()
    if ensure_bucket():
        log.info("[BUCKET-PROVISIONED] bucket=%s (private)", settings.s3_bucket)
    yield


app = FastAPI(title="Campus Wallet File Backup and Recovery (endterm)", lifespan=lifespan)


@app.exception_handler(PipelineError)
async def pipeline_error(_request: Request, exc: PipelineError):
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


def require_admin(x_admin_token: str | None):
    if x_admin_token != settings.admin_token:
        raise HTTPException(status_code=401, detail="Valid X-Admin-Token is required")


def find_file(cur, file_id):
    cur.execute("SELECT * FROM files WHERE file_id=%s AND run_id=%s", (file_id, settings.run_id))
    row = cur.fetchone()
    if not row:
        raise HTTPException(404, "File not found")
    return row


@app.get("/health")
def health():
    try:
        with connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT 1 AS ok")
            cur.fetchone()
        s3.head_bucket(Bucket=settings.s3_bucket)
        return {"status": "ok", "run_id": settings.run_id}
    except Exception as exc:
        raise HTTPException(503, f"Dependency unavailable: {type(exc).__name__}")


@app.post("/files", status_code=201)
async def upload_file(owner_name: str = "student", file: UploadFile = File(...),
                      x_admin_token: str | None = Header(default=None)):
    require_admin(x_admin_token)
    record = await ingest_upload(file, owner_name)
    return {"file_id": str(record.file_id), "sha256": record.sha256,
            "status": record.status, "run_id": record.run_id}


@app.get("/files")
def list_files():
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM files WHERE run_id=%s ORDER BY created_at DESC",
                    (settings.run_id,))
        return [ReceiptRecord.from_row(r).public() for r in cur.fetchall()]


@app.get("/files/{file_id}")
def file_details(file_id: uuid.UUID):
    with connect() as conn, conn.cursor() as cur:
        row = find_file(cur, file_id)
        cur.execute("SELECT status,worker_id,attempts,last_error "
                    "FROM backup_jobs WHERE file_id=%s", (file_id,))
        return {"file": ReceiptRecord.from_row(row).public(), "backup_job": cur.fetchone()}


@app.get("/files/{file_id}/audit")
def file_audit(file_id: uuid.UUID):
    with connect() as conn, conn.cursor() as cur:
        find_file(cur, file_id)
    return audit_trail(file_id)


@app.get("/files/{file_id}/download/{copy_kind}")
def download_file(file_id: uuid.UUID, copy_kind: str):
    if copy_kind not in COPY_KINDS:
        raise HTTPException(422, "copy_kind must be original, backup, or restored")
    with connect() as conn, conn.cursor() as cur:
        row = find_file(cur, file_id)
    key = row[f"{copy_kind}_key"]
    if not key:
        raise HTTPException(404, f"No {copy_kind} copy is available")
    try:
        response = s3.get_object(Bucket=settings.s3_bucket, Key=key)
    except Exception as exc:
        if is_missing(exc):
            raise HTTPException(404, f"The {copy_kind} object is missing from storage: {key}")
        raise
    return StreamingResponse(
        response["Body"].iter_chunks(settings.chunk_bytes),
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{row["original_name"]}"'})


@app.post("/files/{file_id}/restore")
def restore_file(file_id: uuid.UUID, x_admin_token: str | None = Header(default=None)):
    require_admin(x_admin_token)
    return restore(file_id)
