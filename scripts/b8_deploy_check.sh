#!/usr/bin/env bash
# B8: deployment evidence. Smoke-tests the deployed stack, then redeploys it
# (down + up, volumes kept) and proves catalogue and wallet data survived.
#
#   scripts/b8_deploy_check.sh             # smoke test + redeploy
#   scripts/b8_deploy_check.sh --no-redeploy
# Output: evidence/final/b8_deploy.txt
source "$(dirname "$0")/lib.sh"
require_running yb1 yb2 yb3 minio api backup-worker-1 backup-worker-2
OUT="$EVIDENCE/b8_deploy.txt"
exec > >(tee "$OUT") 2>&1

wait_until() {  # wait_until "description" command...
  local what="$1"; shift
  for _ in $(seq 1 60); do "$@" && return 0; sleep 2; done
  log "timeout: $what"; return 1
}
file_status() { api GET "/files/$1" | json_field "['file']['status']"; }
is_backed_up() { [[ "$(file_status "$1")" == BACKED_UP ]]; }
counts() { api GET /wallet/reconciliation | python3 -c "import json,sys;d=json.load(sys.stdin);print(f\"accounts={d['accounts']} transfers={d['transfers']} ledger_entries={d['ledger_entries']} total_balance={d['total_balance']} ok={d['ok']}\")";
           echo "files=$(api GET /files | python3 -c 'import json,sys;print(len(json.load(sys.stdin)))')"; }

log "B8 deployment check RUN_ID=$RUN_ID"
echo "git commit: $(git rev-parse HEAD 2>/dev/null || echo n/a)  tag: $(git describe --tags --exact-match 2>/dev/null || echo none)"
echo "compose project: $("${DC[@]}" config --format json | python3 -c 'import json,sys;print(json.load(sys.stdin)["name"])')"
docker --version; docker compose version
"${DC[@]}" ps --format 'table {{.Service}}\t{{.Image}}\t{{.Status}}'
docker volume ls --format '{{.Name}}' | grep -E '(yb[123]|minio)-data$'

log "1. health"; api GET /health; echo
log "2. transfer"
TAG=$(date +%s)
S=$(create_account "b8-sender-$TAG" 100.00); R=$(create_account "b8-receiver-$TAG" 0.00)
T=$(api POST /transfers -H 'Content-Type: application/json' -H "Idempotency-Key: b8-$TAG" \
  -d "{\"from_account\":\"$S\",\"to_account\":\"$R\",\"amount\":\"10.00\"}")
echo "$T"
TID=$(echo "$T" | json_field "['transfer_id']"); RID=$(echo "$T" | json_field "['receipt']['file_id']")
api GET "/ledger/$TID"; echo
log "3. receipt backup"
wait_until "receipt backed up" is_backed_up "$RID" && log "receipt $RID BACKED_UP"
api GET "/files/$RID"; echo
log "4. upload, lose original, restore"
SAMPLE=$(mktemp); echo "B8 smoke $RUN_ID $TAG" > "$SAMPLE"
U=$(curl -sS -X POST "$API_URL/files?owner_name=b8-smoke" -H "X-Admin-Token: $ADMIN_TOKEN" -F "file=@$SAMPLE;filename=b8_smoke.txt")
echo "$U"; FID=$(echo "$U" | json_field "['file_id']")
wait_until "upload backed up" is_backed_up "$FID" && log "upload $FID BACKED_UP"
"${DC[@]}" exec -T api python scripts/simulate_loss.py "originals/$RUN_ID/$FID/b8_smoke.txt"
api POST "/files/$FID/restore"; echo
curl -sS "$API_URL/files/$FID/download/restored" -o "$SAMPLE.restored"
sha256sum "$SAMPLE" "$SAMPLE.restored"; cmp "$SAMPLE" "$SAMPLE.restored" && log "restore byte-identical"
rm -f "$SAMPLE" "$SAMPLE.restored"

if [[ "${1:-}" != "--no-redeploy" ]]; then
  log "5. redeploy: down (volumes kept) + up"
  BEFORE=$(counts); echo "$BEFORE"
  "${DC[@]}" down
  "${DC[@]}" up -d
  wait_api && log "API healthy again"
  for _ in $(seq 1 30); do AFTER=$(counts 2>/dev/null) && [[ "$AFTER" == *ok=True* ]] && break; sleep 2; done
  echo "$AFTER"
  [[ "$BEFORE" == "$AFTER" ]] && log "REDEPLOY OK: wallet and catalogue data survived" \
                              || log "REDEPLOY MISMATCH: compare the two lines above"
  "${DC[@]}" ps --format 'table {{.Service}}\t{{.Status}}'
fi
log "B8 done: $OUT"
