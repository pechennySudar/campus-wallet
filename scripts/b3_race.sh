#!/usr/bin/env bash
# B3: last-balance race. A poor account with 100.00 sends 80.00 to two receivers at the
# same moment with two different idempotency keys. Exactly one may succeed (201), the
# other must get 409 Insufficient balance, and the final balance must be 20.00, not -60.
#
#   scripts/b3_race.sh          # output also saved to evidence/final/b3_race.txt
source "$(dirname "$0")/lib.sh"
require_running api
exec > >(tee "$EVIDENCE/b3_race.txt") 2>&1
TAG=$(date +%s)
POOR=$(create_account "poor-$RUN_ID-$TAG" 100.00)
R1=$(create_account "receiver1-$RUN_ID-$TAG" 0.00)
R2=$(create_account "receiver2-$RUN_ID-$TAG" 0.00)
log "poor=$POOR receiver1=$R1 receiver2=$R2"

send() {  # send RECEIVER KEY -> one line "KEY HTTP_CODE BODY"
  local body
  body=$(curl -sS -w ' HTTP%{http_code}' -X POST "$API_URL/transfers" \
    -H "X-Admin-Token: $ADMIN_TOKEN" -H "Idempotency-Key: $2" -H 'Content-Type: application/json' \
    -d "{\"from_account\":\"$POOR\",\"to_account\":\"$1\",\"amount\":\"80.00\"}")
  echo "$(now) $2 ${body##* } ${body% HTTP*}"
}
log "sending both requests concurrently"
send "$R1" "race-A-$RUN_ID-$TAG" > /tmp/race_a.$$ & PA=$!
send "$R2" "race-B-$RUN_ID-$TAG" > /tmp/race_b.$$ & PB=$!
wait "$PA" "$PB"
cat /tmp/race_a.$$ /tmp/race_b.$$; rm -f /tmp/race_a.$$ /tmp/race_b.$$
log "balances after the race:"
for id in "$POOR" "$R1" "$R2"; do api GET "/accounts/$id"; echo; done
log "transfers from the poor account (expect exactly 1):"
ysql "SELECT transfer_id,idempotency_key,amount,status FROM transfers WHERE from_account='$POOR';"
