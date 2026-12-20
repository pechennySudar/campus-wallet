#!/usr/bin/env bash
# B6: YugabyteDB / Raft failure experiment, with real measured results.
#
#   scripts/b6_raft_experiment.sh
#
# Needs the full cluster profile running and two funded accounts (the script creates
# its own: b6-sender with 100000.00 and b6-receiver). While a write probe sends one
# 0.01 transfer every 0.5 s, the script:
#   phase 0  baseline (20 s)                     membership + tablet leaders
#   phase 1  stop FAIL_NODE (60 s)               leaders on it move; time to move measured
#   phase 2  start it again, wait healthy (+30 s) membership recovers
#   phase 3  stop yb2 AND yb3 (40 s)             RF3 majority lost: writes must fail
#   phase 4  start yb2 + yb3, wait healthy (+60 s)
#   then     reconciliation (total balance, ledger pairs) before vs after
# FAIL_NODE defaults to whichever of yb2/yb3 holds more tablet leaders at baseline (yb2 on
# a tie), so the leader movement is actually visible; set FAIL_NODE=yb2 to force the lab's.
# Output: evidence/final/b6/ (events.log, probe.csv, leaders_*.txt, yb_servers_*.txt,
#         summary.json, reconcile_*.json)
source "$(dirname "$0")/lib.sh"
OUT="$EVIDENCE/b6"; mkdir -p "$OUT"
exec > >(tee "$OUT/events.log") 2>&1
TABLES=(accounts transfers ledger_entries files backup_jobs)

leaders() {  # leaders FILE: Raft leader of every tablet of the wallet/catalogue tables
  : > "$1"
  for t in "${TABLES[@]}"; do
    echo "## $t" >> "$1"
    yb_admin list_tablets ysql.yugabyte "$t" 0 >> "$1" 2>&1 || echo "(list_tablets failed)" >> "$1"
  done
  echo "tablet leaders per node: $(grep -oE 'yb[123]:9100' "$1" | sort | uniq -c | tr -s ' ' | tr '\n' ' ')"
}

membership() {  # membership FILE [node]
  { ysql "SELECT host,port,node_type,cloud,region,zone FROM yb_servers() ORDER BY host;" "${2:-yb1}"
    yb_admin list_all_tablet_servers; yb_admin list_all_masters; } > "$1" 2>&1 || true
  cat "$1"
}

reconcile_to() {
  "${DC[@]}" exec -T api python scripts/reconcile.py > "$1" || true
  python3 -c "import json;d=json.load(open('$1'));print('reconcile ok=',d['ok'],'total=',d['total_balance'],'transfers=',d['transfers'])" || cat "$1"
}

require_running yb1 yb2 yb3 api backup-worker-1 backup-worker-2
log "B6 RUN_ID=$RUN_ID"
docker compose version; docker --version
"${DC[@]}" exec -T yb1 bin/yugabyted status --base_dir=/home/yugabyte/yb_data > "$OUT/yugabyted_status.txt" 2>&1 || true
cat "$OUT/yugabyted_status.txt"

TAG="$(date +%s)"
SENDER_ID=$(create_account "b6-sender-$TAG" 100000.00)
RECEIVER_ID=$(create_account "b6-receiver-$TAG" 0.00)
export SENDER_ID RECEIVER_ID
log "probe accounts sender=$SENDER_ID receiver=$RECEIVER_ID"

reconcile_to "$OUT/reconcile_before.json"
membership "$OUT/yb_servers_0_baseline.txt"
leaders "$OUT/leaders_0_baseline.txt"
if [[ -z "${FAIL_NODE:-}" ]]; then
  n2=$(grep -c 'yb2:9100' "$OUT/leaders_0_baseline.txt" || true)
  n3=$(grep -c 'yb3:9100' "$OUT/leaders_0_baseline.txt" || true)
  FAIL_NODE=$([[ "$n3" -gt "$n2" ]] && echo yb3 || echo yb2)
fi
log "node to fail in phase 1: $FAIL_NODE"

log "starting write probe (one 0.01 transfer every 0.5 s)"
"${DC[@]}" exec -T -e ADMIN_TOKEN -e SENDER_ID -e RECEIVER_ID -e DURATION=900 -e TIMEOUT=30 \
  -e LABEL="b6-$TAG" api python scripts/probe_writes.py > "$OUT/probe.csv" &
PROBE=$!
sleep 20

log "PHASE 1: stop $FAIL_NODE"
"${DC[@]}" stop "$FAIL_NODE"
T_STOP=$SECONDS
for i in $(seq 1 60); do   # how long until no tablet leader is reported on FAIL_NODE
  leaders "$OUT/leaders_1_tmp.txt" >/dev/null
  if ! grep -q "$FAIL_NODE:9100" "$OUT/leaders_1_tmp.txt"; then
    log "no tablet leaders left on $FAIL_NODE after ~$((SECONDS - T_STOP)) s (1 s polling)"; break
  fi
  sleep 1
done
mv "$OUT/leaders_1_tmp.txt" "$OUT/leaders_1_${FAIL_NODE}_down.txt"
leaders "$OUT/leaders_1_${FAIL_NODE}_down.txt"
membership "$OUT/yb_servers_1_${FAIL_NODE}_down.txt"
sleep $(( 60 - (SECONDS - T_STOP) > 0 ? 60 - (SECONDS - T_STOP) : 0 ))

log "PHASE 2: start $FAIL_NODE"
"${DC[@]}" start "$FAIL_NODE"
wait_healthy "$FAIL_NODE" && log "$FAIL_NODE healthy"
sleep 30
membership "$OUT/yb_servers_2_recovered.txt"
leaders "$OUT/leaders_2_recovered.txt"

log "PHASE 3: stop yb2 AND yb3 (majority lost)"
"${DC[@]}" stop yb2 yb3
sleep 30
membership "$OUT/yb_servers_3_two_down.txt"
log "API health with two nodes down:"; curl -sS -m 20 "$API_URL/health" || true; echo

log "PHASE 4: start yb2 and yb3"
docker start "$("${DC[@]}" ps -aq yb2)" "$("${DC[@]}" ps -aq yb3)"   # both at once
wait_healthy yb2 && wait_healthy yb3 && log "yb2 and yb3 healthy"
sleep 60
membership "$OUT/yb_servers_4_recovered.txt"
leaders "$OUT/leaders_4_recovered.txt"

kill "$PROBE" 2>/dev/null || true; wait "$PROBE" 2>/dev/null || true
log "probe stopped"
reconcile_to "$OUT/reconcile_after.json"
python3 scripts/summarize_probe.py "$OUT/probe.csv" | tee "$OUT/summary.json"
log "B6 done. Phase timestamps are in this log; probe rows in probe.csv."
