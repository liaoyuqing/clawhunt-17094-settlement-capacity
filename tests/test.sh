#!/usr/bin/env bash
# Harbor verifier entry point: start PostgreSQL, run the hidden checks, write reward 0/1.
set -u
mkdir -p /logs/verifier
export SETTLEMENT_APP_DIR="${SETTLEMENT_APP_DIR:-/app}"
if [ -f "$SETTLEMENT_APP_DIR/scripts/start-db.sh" ]; then
  bash "$SETTLEMENT_APP_DIR/scripts/start-db.sh" > /logs/verifier/postgres.log 2>&1 || true
fi
python3 /tests/verifier.py > /logs/verifier/verify.log 2>&1
rc=$?
cat /logs/verifier/verify.log
if [ ! -f /logs/verifier/reward.txt ]; then
  if [ "$rc" -eq 0 ]; then echo 1 > /logs/verifier/reward.txt; else echo 0 > /logs/verifier/reward.txt; fi
fi
echo "verifier_exit=$rc"
exit $rc
