"""B7: print the wallet reconciliation for RUN_ID as JSON; exit code 1 if it fails.

    docker compose exec api python scripts/reconcile.py
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.pipeline.reconcile import reconcile  # noqa: E402

result = reconcile()
print(json.dumps(result, indent=2))
sys.exit(0 if result["ok"] else 1)
