#!/usr/bin/env bash
# Start experiment X. Ask the person first.
#   sh scripts/start.sh <experiment id> [--confirm-env "<environment name, typed by the person>"]
. "$(dirname "$0")/_lib.sh"
X=${1:-}; need_id "$X" "sh scripts/start.sh"; shift
CONFIRM=
while [ $# -gt 0 ]; do
  case $1 in --confirm-env) CONFIRM=${2:-}; shift 2 || true ;; *) die "unknown argument $1" ;; esac
done
require_env_name "$CONFIRM"
flagsmith api "$(api_path experiments "$X" start)" -X POST --jq '{id, status, started_at}'
echo "NEXT: wait about 5 minutes (Flagsmith refreshes results at most every 5), then: sh scripts/look.sh $X"
