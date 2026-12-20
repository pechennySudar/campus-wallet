"""Data structures shared by the pipeline stages.

ReceiptRecord     one row of the file catalogue (an upload or a wallet receipt)
ChecksumDigest    a SHA-256 digest plus the size it covers, and its .sha256 sidecar form
RecoveryAuditEntry one restore attempt, successful or blocked
ObjectKeys        the three S3 keys of a file; all live in ONE bucket ($S3_BUCKET)
"""
from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Iterable, Optional
from uuid import UUID

CHUNK_BYTES = 8 * 1024


@dataclass(frozen=True)
class ChecksumDigest:
    sha256: str
    size_bytes: int

    @classmethod
    def of_chunks(cls, chunks: Iterable[bytes]) -> "ChecksumDigest":
        """Hash a stream chunk by chunk so a file is never hashed in one call."""
        hasher, size = hashlib.sha256(), 0
        for chunk in chunks:
            hasher.update(chunk)
            size += len(chunk)
        return cls(hasher.hexdigest(), size)

    @classmethod
    def of_bytes(cls, data: bytes, chunk_bytes: int = CHUNK_BYTES) -> "ChecksumDigest":
        return cls.of_chunks(data[i:i + chunk_bytes] for i in range(0, len(data), chunk_bytes))

    def sidecar(self, name: str) -> bytes:
        """Same format as `sha256sum`, so `sha256sum -c` can check a downloaded copy."""
        return f"{self.sha256}  {name}\n".encode()

    @staticmethod
    def parse_sidecar(data: bytes) -> str:
        text = data.decode("ascii", errors="replace").strip()
        digest = text.split()[0] if text else ""
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError("Malformed .sha256 sidecar")
        return digest


@dataclass(frozen=True)
class ObjectKeys:
    original: str
    backup: str
    restored: str

    @property
    def backup_sidecar(self) -> str:
        return self.backup + ".sha256"

    @classmethod
    def for_file(cls, run_id: str, file_id: UUID | str, name: str) -> "ObjectKeys":
        suffix = f"{run_id}/{file_id}/{name}"
        return cls(f"originals/{suffix}", f"backups/{suffix}", f"restored/{suffix}")


@dataclass
class ReceiptRecord:
    file_id: UUID
    run_id: str
    owner_name: str
    original_name: str
    sha256: Optional[str]
    size_bytes: Optional[int]
    status: str
    file_kind: str = "UPLOAD"
    transfer_id: Optional[UUID] = None
    original_key: Optional[str] = None
    backup_key: Optional[str] = None
    restored_key: Optional[str] = None

    @classmethod
    def from_row(cls, row: dict) -> "ReceiptRecord":
        names = cls.__dataclass_fields__.keys()
        return cls(**{k: row.get(k) for k in names})

    @property
    def keys(self) -> ObjectKeys:
        return ObjectKeys.for_file(self.run_id, self.file_id, self.original_name)

    def public(self) -> dict:
        return {
            "file_id": str(self.file_id),
            "run_id": self.run_id,
            "owner_name": self.owner_name,
            "original_name": self.original_name,
            "file_kind": self.file_kind,
            "transfer_id": str(self.transfer_id) if self.transfer_id else None,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "status": self.status,
        }


@dataclass
class RecoveryAuditEntry:
    file_id: UUID
    run_id: str
    outcome: str  # RESTORED or BLOCKED
    original_present: bool
    expected_sha256: str
    observed_sha256: Optional[str] = None
    detail: Optional[str] = None
    created_at: Optional[datetime] = field(default=None)

    def public(self) -> dict:
        data = asdict(self)
        data["file_id"] = str(self.file_id)
        data["created_at"] = self.created_at.isoformat() if self.created_at else None
        return data
