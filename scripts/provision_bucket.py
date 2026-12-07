"""Create $S3_BUCKET if it does not exist and keep it private (no bucket policy).

The API and the worker already do this on start. Run it by hand with:
    docker compose run --rm api python scripts/provision_bucket.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings  # noqa: E402
from app.storage import ensure_bucket  # noqa: E402

created = ensure_bucket()
print(f"bucket={settings.s3_bucket} created={created} access=private")
