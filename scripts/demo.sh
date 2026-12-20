#!/usr/bin/env bash
# Live defense demo, one step per Enter key (about 10 minutes):
#   1 RUN_ID, commit, healthy deployment      5 lose an original, restore it
#   2 accounts + atomic transfer + ledger      6 worker crash + lease recovery
#   3 idempotent retry                         7 DB node failure + recovery
#   4 receipt, MinIO objects, hashes           8 redeploy, data survives, reconciliation
#
#   scripts/demo.sh            # all steps
#   scripts/demo.sh 4          # start at step 4 (state from earlier steps is in /tmp/cw_demo.env)
# The demo must not overwrite the committed evidence in evidence/final (step 6 runs the B5 script).
export EVIDENCE="${EVIDENCE:-/tmp/cw_demo_evidence}"
source "$(dirname "$0")/lib.sh"
START="${1:-1}"
STATE=/tmp/cw_demo.env
[[ -f "$STATE" ]] && source "$STATE"
save() { declare -p SENDER_ID RECEIVER_ID TRANSFER_ID RECEIPT_FILE_ID PAYMENT_KEY 2>/dev/null > "$STATE" || true; }
step() { echo; echo "=================== STEP $1: $2 ==================="; }
pause() { read -r -p "--- Enter to continue ---" _; }
show() { echo "\$ $*"; eval "$@"; }
pretty() { python3 -m json.tool; }

if (( START <= 1 )); then
  step 1 "RUN_ID, Git commit, healthy deployment"
  echo "RUN_ID=$RUN_ID   commit=$(git rev-parse --short HEAD) $(git describe --tags 2>/dev/null)"
  show "${DC[*]} ps --format 'table {{.Service}}\t{{.Status}}'"
  show "curl -s $API_URL/health"; echo
  show "ysql 'SELECT host,port,node_type FROM yb_servers() ORDER BY host;'"
  pause
fi

if (( START <= 2 )); then
  step 2 "Accounts and an atomic double-entry transfer"
  T=$(date +%H%M%S)
  SENDER_ID=$(create_account "Alikhan-$RUN_ID-$T" 1000.00); echo "sender   $SENDER_ID (1000.00)"
  RECEIVER_ID=$(create_account "Dana-$RUN_ID-$T" 100.00);    echo "receiver $RECEIVER_ID (100.00)"
  PAYMENT_KEY="pay-$RUN_ID-$T"
  RESP=$(api POST /transfers -H 'Content-Type: application/json' -H "Idempotency-Key: $PAYMENT_KEY" \
    -d "{\"from_account\":\"$SENDER_ID\",\"to_account\":\"$RECEIVER_ID\",\"amount\":\"25.00\"}" -w '\n%{http_code}')
  echo "HTTP $(tail -1 <<<"$RESP")"; head -1 <<<"$RESP" | pretty
  TRANSFER_ID=$(head -1 <<<"$RESP" | json_field "['transfer_id']")
  RECEIPT_FILE_ID=$(head -1 <<<"$RESP" | json_field "['receipt']['file_id']")
  save
  echo "balances:"; api GET "/accounts/$SENDER_ID"; echo; api GET "/accounts/$RECEIVER_ID"; echo
  echo "ledger (one DEBIT + one CREDIT, same transfer, same amount):"
  api GET "/ledger/$TRANSFER_ID" | pretty
  pause
fi

if (( START <= 3 )); then
  step 3 "Idempotent retry: same key, same transfer, no new money movement"
  RESP=$(api POST /transfers -H 'Content-Type: application/json' -H "Idempotency-Key: $PAYMENT_KEY" \
    -d "{\"from_account\":\"$SENDER_ID\",\"to_account\":\"$RECEIVER_ID\",\"amount\":\"25.00\"}" -w '\n%{http_code}')
  echo "HTTP $(tail -1 <<<"$RESP")  transfer_id=$(head -1 <<<"$RESP" | json_field "['transfer_id']")  (first: $TRANSFER_ID)"
  api GET "/accounts/$SENDER_ID"; echo
  ysql "SELECT count(*) AS ledger_entries FROM ledger_entries WHERE transfer_id='$TRANSFER_ID';"
  pause
fi

if (( START <= 4 )); then
  step 4 "Deterministic receipt, original + backup in MinIO, matching hashes"
  api GET "/transfers/$TRANSFER_ID" | pretty
  curl -s "$API_URL/files/$RECEIPT_FILE_ID/download/original" -o receipt-original.json
  curl -s "$API_URL/files/$RECEIPT_FILE_ID/download/backup" -o receipt-backup.json
  show "sha256sum receipt-original.json receipt-backup.json"
  show "cat receipt-original.json"
  "${DC[@]}" exec -T api python - <<PY
import boto3, os
s3 = boto3.client("s3", endpoint_url=os.environ["S3_ENDPOINT_URL"])
for prefix in ("originals/$RUN_ID/receipts/$TRANSFER_ID", "backups/$RUN_ID/$RECEIPT_FILE_ID"):
    for o in s3.list_objects_v2(Bucket=os.environ["S3_BUCKET"], Prefix=prefix).get("Contents", []):
        print(o["Key"], o["Size"])
PY
  pause
fi

if (( START <= 5 )); then
  step 5 "Lose the original receipt and restore it from the verified backup"
  show "${DC[*]} exec -T api python scripts/simulate_loss.py originals/$RUN_ID/receipts/$TRANSFER_ID.json < /dev/null"
  echo "original now:"; curl -s "$API_URL/files/$RECEIPT_FILE_ID/download/original"; echo
  api POST "/files/$RECEIPT_FILE_ID/restore" | pretty
  curl -s "$API_URL/files/$RECEIPT_FILE_ID/download/restored" -o receipt-restored.json
  show "sha256sum receipt-original.json receipt-restored.json"
  cmp receipt-original.json receipt-restored.json && echo "RESTORE BYTE-IDENTICAL"
  pause
fi

if (( START <= 6 )); then
  step 6 "Worker crash mid-job and lease recovery (about 40 s)"
  scripts/b5_lease_recovery.sh | grep -E "RUNNING, owner|killed|poll|VERIFIED again|BACKUP-(CLAIMED|VERIFIED)" | uniq
  pause
fi

if (( START <= 7 )); then
  step 7 "Database node failure and recovery"
  yb_admin list_tablets ysql.yugabyte ledger_entries 0
  # Stop the node that leads the ledger tablet (yb2 or yb3), so leadership has to move.
  VICTIM=$(yb_admin list_tablets ysql.yugabyte ledger_entries 0 | grep -oE 'yb[23]:9100' | head -1 | cut -d: -f1 || true)
  VICTIM=${VICTIM:-yb2}
  show "${DC[*]} stop $VICTIM"
  for i in 1 2 3; do
    api POST /transfers -H 'Content-Type: application/json' -H "Idempotency-Key: demo-$VICTIM-down-$(date +%s%N)" \
      -d "{\"from_account\":\"$SENDER_ID\",\"to_account\":\"$RECEIVER_ID\",\"amount\":\"1.00\"}" \
      --max-time 40 -o /dev/null -w "transfer with $VICTIM down: HTTP %{http_code} in %{time_total}s\n" \
      || echo "transfer with $VICTIM down: no answer within 40 s"
  done
  echo "ledger tablet leader now:"; yb_admin list_tablets ysql.yugabyte ledger_entries 0
  show "${DC[*]} start $VICTIM"; wait_healthy "$VICTIM" && echo "$VICTIM healthy again"
  pause
fi

if (( START <= 8 )); then
  step 8 "Redeploy: down + up, volumes kept, data survives"
  BEFORE=$(api GET /wallet/reconciliation); echo "$BEFORE"
  show "${DC[*]} down"
  show "${DC[*]} up -d"
  wait_api; sleep 3
  api GET "/accounts/$SENDER_ID"; echo
  api GET /wallet/reconciliation | pretty
fi
echo; echo "Demo finished."
