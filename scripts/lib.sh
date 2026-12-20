# Shared helpers for the experiment scripts. Source it from the repository root.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
[[ -f .env ]] || { echo "ERROR: .env is missing (cp .env.example .env and edit it)" >&2; exit 1; }
set -a; source .env; set +a
API_URL="${API_URL:-http://localhost:8000}"
EVIDENCE="${EVIDENCE:-evidence/final}"
mkdir -p "$EVIDENCE"
DC=(docker compose --profile cluster)

require_running() {  # require_running SERVICE... - stop early with a clear message
  for svc in "$@"; do
    [[ -n "$("${DC[@]}" ps --status running -q "$svc" 2>/dev/null)" ]] || {
      echo "ERROR: service $svc is not running in compose project '$("${DC[@]}" config --format json 2>/dev/null | python3 -c 'import json,sys;print(json.load(sys.stdin)["name"])' 2>/dev/null)'." >&2
      echo "Start the stack first: docker compose --profile cluster up -d --build" >&2
      exit 1; }
  done
}

now() { date -u +%Y-%m-%dT%H:%M:%S.%3NZ; }
log() { echo "[$(now)] $*"; }

# ysql "SQL" [node]  - run SQL through a node that is up (default yb1).
# Bounded by `timeout` so a lost quorum cannot hang the script.
ysql() {
  local node="${2:-yb1}"
  timeout --foreground "${YSQL_TIMEOUT:-30}" "${DC[@]}" exec -T -e PGCONNECT_TIMEOUT=10 "$node" \
    bin/ysqlsh -h "$node" -U yugabyte -d yugabyte -v ON_ERROR_STOP=1 \
    -c "SET statement_timeout='20s';" -c "$1" < /dev/null | grep -v '^SET$'
}

# yb_admin ARGS... - yb-admin through yb1 against all three masters.
yb_admin() {
  timeout --foreground 40 "${DC[@]}" exec -T yb1 bin/yb-admin --timeout_ms 15000 \
    --master_addresses yb1:7100,yb2:7100,yb3:7100 "$@"
}

api() {  # api METHOD PATH [curl args...]
  local method="$1" path="$2"; shift 2
  curl -sS -X "$method" "$API_URL$path" -H "X-Admin-Token: $ADMIN_TOKEN" "$@"
}

json_field() { python3 -c "import json,sys; print(json.load(sys.stdin)$1)"; }

create_account() {  # create_account NAME BALANCE -> prints account_id
  api POST /accounts -H 'Content-Type: application/json' \
    -d "{\"owner_name\":\"$1\",\"initial_balance\":\"$2\"}" | json_field "['account_id']"
}

wait_healthy() {  # wait_healthy SERVICE [timeout_s]
  local svc="$1" limit="${2:-180}" start=$SECONDS
  until [[ "$(docker inspect -f '{{.State.Health.Status}}' "$("${DC[@]}" ps -q "$svc")" 2>/dev/null)" == healthy ]]; do
    (( SECONDS - start > limit )) && { log "timeout waiting for $svc"; return 1; }
    sleep 2
  done
}

wait_api() {
  local start=$SECONDS
  until curl -sf "$API_URL/health" >/dev/null; do
    (( SECONDS - start > 180 )) && { log "API not healthy"; return 1; }
    sleep 2
  done
}
