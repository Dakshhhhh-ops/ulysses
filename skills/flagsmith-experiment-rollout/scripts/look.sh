#!/usr/bin/env bash
# One look at experiment X: refresh the results (a 429 means too soon: the last results are read instead),
# wait while Flagsmith computes, and print the stop rule's verdict line, then one NEXT line. Read-only.
#   sh scripts/look.sh <experiment id>
. "$(dirname "$0")/_lib.sh"
X=${1:-}; need_id "$X" "sh scripts/look.sh"
if out=$(flagsmith api "$(api_path experiments "$X" results refresh)" -X POST 2>&1); then
  echo "refresh: requested"
else
  case $out in
    *429*|*"Expected available"*) echo "refresh: too soon (Flagsmith allows one per 5 minutes); reading the last results" ;;
    *) echo "refresh: failed: $out"; echo "NEXT: show the person this error and stop"; exit 1 ;;
  esac
fi
for i in 1 2 3 4 5 6 7 8 9; do
  verdict=$(check "$X")
  case $verdict in *'"COMPUTING"'*) sleep 10 ;; *) break ;; esac
done
echo "$verdict"
case $(field "$verdict" verdict) in
  SHIP|KEEP_CONTROL) echo "NEXT: the rule fired. Tell the person the verdict in plain words and ask; on their yes: sh scripts/complete.sh $X" ;;
  HOLD) echo "NEXT: keep running; no decision (a Flagsmith 'Winning' here is not one). Look again in 5 minutes: sh scripts/look.sh $X" ;;
  COLLECTING|NO_RESULTS|COMPUTING) echo "NEXT: not enough data yet. Look again in 5 minutes: sh scripts/look.sh $X" ;;
  NO_EXPOSURES) echo "NEXT: STOP. Nobody has been exposed to this experiment. Do not look again and do not complete." \
                     "Tell the person to check that the app calls getExperimentFlag with flag \"$(field "$verdict" flag)\"" \
                     "and the SDK key of environment \"$ENV_NAME\", and that exposure events are sent." ;;
  STOP_AND_ASK) echo "NEXT: STOP. Sample ratio mismatch: ship nothing; show the person the n line and ask" ;;
  DONE) echo "NEXT: the experiment is already completed; nothing to do" ;;
  *) echo "NEXT: STOP. Show the person this line and do not work around it" ;;
esac
