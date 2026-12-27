#!/bin/sh
# Loads synthetic data through the running system and checks two rules of the task:
# the data arrives, and another bank cannot read it.
# It replaces the retail data of BANK001. Usage: scripts/smoke.sh [URL]
set -eu
URL=${1:-http://localhost:8000}
PASSWORD=${DEMO_PASSWORD:-change-me-demo}
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
python3 - "$TMP" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, ".")
from tests import data
out = Path(sys.argv[1])
(out / "credits.csv").write_bytes(data.credits(100))
(out / "payments.csv").write_bytes(data.payments(100))
PY
field() { python3 -c "import json,sys; print(json.load(sys.stdin)$1)"; }
login() {
  curl -fsS "$URL/api/auth/token" -H 'Content-Type: application/json' \
    -d "{\"username\":\"$1\",\"password\":\"$PASSWORD\"}" | field '["token"]'
}
A=$(login bank001); B=$(login bank002)
for d in credits payments; do
  curl -fsS -T "$TMP/$d.csv" "$URL/api/upload?loan_type=RETAIL&dataset=$d" -H "Authorization: Bearer $A"; echo
done
RUN=$(curl -fsS "$URL/api/sync" -H "Authorization: Bearer $A" -H 'Content-Type: application/json' \
  -d '{"tenant_id":"BANK001","loan_type":"RETAIL","force":true}' | field '["id"]')
STATUS=QUEUED
for _ in $(seq 60); do
  STATUS=$(curl -fsS "$URL/api/sync/$RUN" -H "Authorization: Bearer $A" | field '["status"]')
  case $STATUS in QUEUED|RUNNING) sleep 1 ;; *) break ;; esac
done
TOTAL=$(curl -fsS "$URL/api/data?tenant_id=BANK001&loan_type=RETAIL&limit=1" -H "Authorization: Bearer $A" | field '["total"]')
OTHER=$(curl -s -o /dev/null -w '%{http_code}' "$URL/api/data?tenant_id=BANK001&loan_type=RETAIL" -H "Authorization: Bearer $B")
echo "sync=$STATUS total=$TOTAL other_bank=$OTHER"
[ "$STATUS" = SUCCEEDED ] && [ "$TOTAL" = 100 ] && [ "$OTHER" = 403 ]
