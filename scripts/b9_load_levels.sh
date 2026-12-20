#!/usr/bin/env bash
# B9: load test at three levels (1, 5, 10 concurrent clients, 50 requests each, 1.00 each).
#
#   scripts/b9_load_levels.sh            # REQUEST_COUNT=50 by default
#
# Creates a funded sender and a receiver for this run, runs the three levels against the
# same deployment with the same worker settings, then reconciles and draws the graph.
# Output: evidence/final/b9_load.jsonl, b9_environment.txt, b9_load.svg, b9_reconcile.json
source "$(dirname "$0")/lib.sh"
require_running api
COUNT="${REQUEST_COUNT:-50}"
OUT="$EVIDENCE/b9_load.jsonl"; : > "$OUT"
{
  echo "date_utc: $(now)"; echo "RUN_ID: $RUN_ID"; echo "git: $(git rev-parse --short HEAD 2>/dev/null || echo n/a)"
  echo "host: $(uname -srm)"; echo "cpu: $(nproc) cores"; free -h | sed -n 2p | awk '{print "ram: "$2" total, "$7" available"}'
  docker --version; docker compose version
  echo "services:"; "${DC[@]}" ps --format '  {{.Service}} {{.Status}}'
  echo "WORKER_DELAY_SECONDS=${WORKER_DELAY_SECONDS:-0} LEASE_SECONDS=${LEASE_SECONDS:-15} REQUEST_COUNT=$COUNT"
} | tee "$EVIDENCE/b9_environment.txt"

TAG="$(date +%s)"
export SENDER_ID RECEIVER_ID
SENDER_ID=$(create_account "b9-sender-$TAG" 10000.00)
RECEIVER_ID=$(create_account "b9-receiver-$TAG" 0.00)
log "sender=$SENDER_ID receiver=$RECEIVER_ID"

for c in 1 5 10; do
  log "level: $c concurrent clients, $COUNT requests"
  "${DC[@]}" exec -T -e ADMIN_TOKEN -e SENDER_ID -e RECEIVER_ID -e REQUEST_COUNT="$COUNT" \
    -e CONCURRENCY="$c" -e LABEL="c$c-$TAG" api python scripts/load_transfers.py | tee -a "$OUT"
  sleep 5
done
"${DC[@]}" exec -T api python scripts/reconcile.py > "$EVIDENCE/b9_reconcile.json" || true
api GET "/accounts/$SENDER_ID"; echo
python3 scripts/plot_load.py "$OUT" "$EVIDENCE/b9_load.svg"
log "B9 done: $OUT, $EVIDENCE/b9_load.svg"
