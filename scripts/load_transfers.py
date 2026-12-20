"""B6/B9 load generator: REQUEST_COUNT transfers of 1.00 with unique idempotency keys,
CONCURRENCY at a time. Prints one JSON summary line (and appends it to OUTPUT_FILE if set).

    docker compose exec -e API_URL -e ADMIN_TOKEN -e SENDER_ID -e RECEIVER_ID \
        -e REQUEST_COUNT -e CONCURRENCY api python scripts/load_transfers.py
"""
import json
import os
import statistics
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import httpx

base = os.getenv("API_URL", "http://localhost:8000")
token = os.environ["ADMIN_TOKEN"]
sender = os.environ["SENDER_ID"]
receiver = os.environ["RECEIVER_ID"]
count = int(os.getenv("REQUEST_COUNT", "50"))
workers = int(os.getenv("CONCURRENCY", "5"))
amount = os.getenv("AMOUNT", "1.00")
label = os.getenv("LABEL", f"c{workers}")
output_file = os.getenv("OUTPUT_FILE")
headers = {"X-Admin-Token": token}
client = httpx.Client(base_url=base, timeout=30,
                      limits=httpx.Limits(max_connections=workers * 2))


def one_request(_):
    key = f"load-{label}-{uuid.uuid4()}"
    started = time.perf_counter()
    try:
        response = client.post("/transfers",
                               json={"from_account": sender, "to_account": receiver,
                                     "amount": amount},
                               headers={**headers, "Idempotency-Key": key})
        status = response.status_code
    except httpx.HTTPError as exc:
        status = type(exc).__name__
    return status, (time.perf_counter() - started) * 1000


started_at = datetime.now(timezone.utc)
started = time.perf_counter()
with ThreadPoolExecutor(max_workers=workers) as pool:
    results = list(pool.map(one_request, range(count)))
elapsed = time.perf_counter() - started

latencies = sorted(r[1] for r in results)
codes = Counter(str(r[0]) for r in results)
errors = sum(n for code, n in codes.items() if code not in ("200", "201"))


def pct(p):
    return round(latencies[min(len(latencies) - 1, int(p * len(latencies)))], 2)


summary = {
    "label": label, "started_utc": started_at.isoformat(timespec="seconds"),
    "requests": count, "concurrency": workers, "seconds": round(elapsed, 2),
    "requests_per_second": round(count / elapsed, 2),
    "median_ms": round(statistics.median(latencies), 2), "p95_ms": pct(0.95),
    "p99_ms": pct(0.99), "max_ms": round(latencies[-1], 2),
    "errors": errors, "status_codes": dict(codes),
}
line = json.dumps(summary)
print(line)
if output_file:
    with open(output_file, "a") as fh:
        fh.write(line + "\n")
