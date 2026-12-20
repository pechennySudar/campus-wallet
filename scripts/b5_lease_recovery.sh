#!/usr/bin/env bash
# B5: kill the worker that holds a backup job mid-job and show the other worker reclaims it.
#
#   scripts/b5_lease_recovery.sh
#
# 1. recreates both workers with WORKER_DELAY_SECONDS=10 (LEASE_SECONDS from .env, 15)
# 2. uploads a file and waits until its job is RUNNING
# 3. kills the worker that owns the job (docker compose kill = crash, no clean shutdown)
# 4. polls backup_jobs until the other worker has VERIFIED it (attempts = 2)
# 5. restarts the killed worker and puts WORKER_DELAY_SECONDS back to 0
# Everything is logged with UTC timestamps to evidence/final/b5_lease_recovery.txt
source "$(dirname "$0")/lib.sh"
require_running yb1 api backup-worker-1 backup-worker-2
OUT="$EVIDENCE/b5_lease_recovery.txt"
exec > >(tee "$OUT") 2>&1

DELAY="${B5_DELAY:-10}"
log "B5 lease recovery RUN_ID=$RUN_ID LEASE_SECONDS=${LEASE_SECONDS:-15} WORKER_DELAY_SECONDS=$DELAY"
WORKER_DELAY_SECONDS=$DELAY "${DC[@]}" up -d --force-recreate backup-worker-1 backup-worker-2
sleep 8

SAMPLE="$(mktemp)"; echo "B5 lease recovery sample $RUN_ID $(now)" > "$SAMPLE"
FILE_ID=$(curl -sS -X POST "$API_URL/files?owner_name=b5-lease" -H "X-Admin-Token: $ADMIN_TOKEN" \
  -F "file=@$SAMPLE;filename=b5_lease_sample.txt" | json_field "['file_id']")
log "uploaded file_id=$FILE_ID"

JOB_SQL="SELECT job_id,status,worker_id,attempts,lease_until,now() AS db_now FROM backup_jobs WHERE file_id='$FILE_ID';"
OWNER=""
for _ in $(seq 1 60); do
  ROW=$(ysql "$JOB_SQL" | sed -n 3p)
  if [[ "$ROW" == *RUNNING* ]]; then
    OWNER=$(echo "$ROW" | awk -F'|' '{gsub(/ /,"",$3); print $3}')
    break
  fi
  sleep 0.5
done
[[ -n "$OWNER" ]] || { log "job never reached RUNNING"; exit 1; }
log "job is RUNNING, owner=$OWNER"
ysql "$JOB_SQL"

VICTIM="backup-$OWNER"   # worker-1 -> backup-worker-1
KILLED_AT=$(date +%s.%N)
"${DC[@]}" kill "$VICTIM"
log "killed $VICTIM (simulated crash mid-job)"

FINAL=""
for _ in $(seq 1 120); do
  ROW=$(ysql "$JOB_SQL" | sed -n 3p)
  log "poll: $ROW"
  if [[ "$ROW" == *VERIFIED* ]]; then FINAL="$ROW"; break; fi
  sleep 2
done
RECOVERED_AT=$(date +%s.%N)
[[ -n "$FINAL" ]] || { log "job was not recovered"; exit 1; }
log "job VERIFIED again after $(python3 -c "print(round($RECOVERED_AT-$KILLED_AT,1))") s (poll granularity 2 s)"
ysql "$JOB_SQL"
curl -sS "$API_URL/files/$FILE_ID"; echo

SURVIVOR=$([[ "$OWNER" == worker-1 ]] && echo backup-worker-2 || echo backup-worker-1)
log "survivor logs:"
"${DC[@]}" logs --no-log-prefix --tail=200 "$SURVIVOR" | grep -E "$FILE_ID" || true
log "killed worker logs:"
"${DC[@]}" logs --no-log-prefix --tail=200 "$VICTIM" | grep -E "$FILE_ID" || true

log "restoring normal settings (WORKER_DELAY_SECONDS=0) and restarting $VICTIM"
WORKER_DELAY_SECONDS=0 "${DC[@]}" up -d --force-recreate backup-worker-1 backup-worker-2
rm -f "$SAMPLE"
log "B5 done: evidence in $OUT"
