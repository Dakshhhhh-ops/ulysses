#!/usr/bin/env bash
# Complete experiment X with the stop rule's own decision, then verify the rollout. Ask the person first.
# It re-reads the results and completes only on a SHIP or KEEP_CONTROL verdict, with that verdict's body:
# there is no argument to pick the winner by hand. Before it writes, it saves the flag's state in this environment
# (GET only) to .flagsmith-rollout/<X>-before.json, which scripts/rollback.sh restores if the person asks.
#   sh scripts/complete.sh <experiment id> [--confirm-env "<environment name, typed by the person>"]
. "$(dirname "$0")/_lib.sh"
X=${1:-}; need_id "$X" "sh scripts/complete.sh"; shift
CONFIRM=
while [ $# -gt 0 ]; do
  case $1 in --confirm-env) CONFIRM=${2:-}; shift 2 || true ;; *) die "unknown argument $1 (the decision comes from the stop rule, not an argument)" ;; esac
done
require_env_name "$CONFIRM"
verdict=$(check "$X")
echo "$verdict"
V=$(field "$verdict" verdict)
case $V in
  SHIP|KEEP_CONTROL) ;;
  DONE) echo "already completed; nothing written"; exit 0 ;;
  *) echo "REFUSED: the verdict is $V, not SHIP or KEEP_CONTROL; nothing was written. Keep looking: sh scripts/look.sh $X"; exit 3 ;;
esac
FLAG=$(unquote "$(flagsmith api "$(api_path experiments "$X")" --jq .feature.name)")
FID=$(unquote "$(flagsmith feature get "$FLAG" --jq .id)")
SNAP=$(snapshot_path "$X")
saved=$({ flagsmith api "$(featurestates_path "$FID")"; flagsmith feature get "$FLAG" --json
          flagsmith flag get "$FLAG" --json 2>/dev/null || true; } \
        | "$PY" "$FLAG_STATE" snapshot --out "$SNAP" --experiment "$X" --flag "$FLAG" \
            --environment-key "$E" --environment-name "$ENV_NAME") \
  || die "could not save the flag's state before completing, so nothing was written: $saved"
echo "saved the flag's state before the rollout: $SNAP $saved"
DEC=$(field "$(field "$verdict" complete_body)" rollout_decision)
if [ "$V" = SHIP ]; then
  RV=$(field "$(field "$verdict" complete_body)" rollout_variant)
  [[ $RV =~ ^[0-9]+$ ]] || die "the verdict names no variation id"
  flagsmith api "$(api_path experiments "$X" complete)" -F rollout_decision=variant -F rollout_variant="$RV" \
    --jq '{status, rollout_decision, rollout_variant}'
  WANT=$(field "$verdict" arm)
else
  flagsmith api "$(api_path experiments "$X" complete)" -F rollout_decision=control --jq '{status, rollout_decision}'
  WANT=control
fi
if flagsmith api "$(api_path experiments "$X" results refresh)" -X POST >/dev/null 2>&1; then
  echo "final refresh: requested (freezes the final results)"
else
  echo "final refresh: too soon; Flagsmith keeps the last results"
fi
got=$(flagsmith eval "$FLAG" --identity rollout-check-1 --jq '{enabled, value, variant}')
echo "eval $FLAG for rollout-check-1: $got"
gv=$(field "$got" variant)
if [ "$gv" = "$WANT" ] || { [ "$WANT" = control ] && [ -z "$gv" ]; }; then
  echo "VERIFIED: decision $DEC; a new identity is served ${WANT}."
  echo "NEXT: report to the person and stop. Do not change weights, do not delete anything. Undo, only if the person" \
       "asks: sh scripts/rollback.sh $X. Once the result is permanent: sh scripts/cleanup.sh $X"
else
  echo "NOT VERIFIED: expected $WANT, got ${gv:-none}. Show the person and stop; do not fix it by hand."
  exit 1
fi
