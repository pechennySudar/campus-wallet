"""B6 availability probe: one small transfer every INTERVAL seconds for DURATION seconds.

Writes one CSV row per request (UTC time, elapsed seconds, HTTP status, latency ms) so the
report can show exactly when writes failed or slowed while a database node was down.

    docker compose exec -T -e ADMIN_TOKEN -e SENDER_ID -e RECEIVER_ID -e DURATION \
        api python scripts/probe_writes.py > evidence/final/b6_probe.csv
"""
import os
import sys
import time
import uuid
from datetime import datetime, timezone

import httpx

base = os.getenv("API_URL", "http://localhost:8000")
token = os.environ["ADMIN_TOKEN"]
sender, receiver = os.environ["SENDER_ID"], os.environ["RECEIVER_ID"]
duration = float(os.getenv("DURATION", "120"))
interval = float(os.getenv("INTERVAL", "0.5"))
label = os.getenv("LABEL", "probe")
client = httpx.Client(base_url=base, timeout=float(os.getenv("TIMEOUT", "20")))

print("utc_done,t_start_seconds,status,latency_ms,detail", flush=True)
start = time.monotonic()
while time.monotonic() - start < duration:
    t0 = time.monotonic()
    key = f"{label}-{uuid.uuid4()}"
    try:
        r = client.post("/transfers", headers={"X-Admin-Token": token, "Idempotency-Key": key},
                        json={"from_account": sender, "to_account": receiver, "amount": "0.01"})
        status, detail = r.status_code, "" if r.status_code < 300 else r.text[:80]
    except httpx.HTTPError as exc:
        status, detail = "ERR", type(exc).__name__
    latency = (time.monotonic() - t0) * 1000
    print(f"{datetime.now(timezone.utc).isoformat(timespec='milliseconds')},"
          f"{t0 - start:.2f},{status},{latency:.1f},{detail.replace(',', ';')}", flush=True)
    time.sleep(max(0.0, interval - (time.monotonic() - t0)))
sys.exit(0)
