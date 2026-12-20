"""Summarise a probe_writes.py CSV into availability windows (pure stdlib).

    python3 scripts/summarize_probe.py evidence/final/b6_one_node_probe.csv
Prints: total requests, successes, failures, each run of consecutive failures (window_seconds =
start of the first failing request to the end of the last one) and success latency.
unavailability window) and latency percentiles before/during/after the window.
"""
import csv
import json
import statistics
import sys

rows = list(csv.DictReader(open(sys.argv[1])))
ok = [r for r in rows if r["status"] in ("200", "201")]
bad = [r for r in rows if r not in ok]
windows, current = [], []
for r in rows:
    if r in bad:
        current.append(r)
    elif current:
        windows.append(current)
        current = []
if current:
    windows.append(current)


def lat(rs):
    values = sorted(float(r["latency_ms"]) for r in rs)
    if not values:
        return None
    return {"n": len(values), "median_ms": round(statistics.median(values), 1),
            "p95_ms": round(values[min(len(values) - 1, int(0.95 * len(values)))], 1),
            "max_ms": round(values[-1], 1)}


summary = {"file": sys.argv[1], "requests": len(rows), "ok": len(ok), "failed": len(bad),
           "status_codes": {s: sum(1 for r in rows if r["status"] == s)
                            for s in sorted({r["status"] for r in rows})},
           "latency_ok": lat(ok), "slow_ok_over_1s": sum(1 for r in ok
                                                         if float(r["latency_ms"]) > 1000),
           "failure_windows": [{"from_utc": w[0]["utc_done"], "to_utc": w[-1]["utc_done"],
                                "requests": len(w),
                                "window_seconds": round(float(w[-1]["t_start_seconds"])
                                                 - float(w[0]["t_start_seconds"])
                                                 + float(w[-1]["latency_ms"]) / 1000, 1)}
                               for w in windows]}
print(json.dumps(summary, indent=2))
