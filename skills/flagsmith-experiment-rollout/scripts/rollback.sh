#!/usr/bin/env bash
# Put experiment X's flag back the way it was served before complete.sh, from the state complete.sh saved
# (.flagsmith-rollout/<X>-before.json). Only on the person's own request.
#   sh scripts/rollback.sh <experiment id>                                   shows the diff; writes nothing
#   sh scripts/rollback.sh <experiment id> --confirm "rollback <id>" [--confirm-env "<typed name>"]
# --confirm carries the words "rollback <id>" as the person typed them. A yes is not a confirmation.
# It restores the environment default (on/off, value, variation weights). It cannot reopen the experiment:
# a completed experiment stays completed, and its rollout override is not recreated.
. "$(dirname "$0")/_lib.sh"
X=${1:-}; need_id "$X" "sh scripts/rollback.sh"; shift
CONFIRM= CONFIRM_ENV= SET=
while [ $# -gt 0 ]; do
  case $1 in
    --confirm) CONFIRM=${2:-}; SET=1 ;;
    --confirm-env) CONFIRM_ENV=${2:-} ;;
    *) die "unknown argument $1 (the state to restore comes from the saved file, not an argument)" ;;
  esac
  shift 2 || die "$1 needs a value"
done
SNAP=$(snapshot_path "$X")
[ -f "$SNAP" ] || die "no saved state at $SNAP: complete.sh saves it when it completes experiment $X. Nothing was written"
field_of() { "$PY" -c 'import json,sys
d=json.load(open(sys.argv[1],encoding="utf-8"))
for k in sys.argv[2].split("."): d=d[k]
print(d)' "$SNAP" "$1" | tr -d '\r'; }
FLAG=$(field_of flag)
[ "$(field_of environment.key)" = "$E" ] || {
  echo "REFUSED: $SNAP was saved in environment \"$(field_of environment.name)\", not \"$ENV_NAME\"; nothing was written."
  exit 3; }
FID=$(unquote "$(flagsmith feature get "$FLAG" --jq .id)")
FS=$(featurestates_path "$FID")
plan=$(flagsmith api "$FS" | "$PY" "$FLAG_STATE" plan --snapshot "$SNAP")
printf '%s\n' "$plan" | sed '$d'
last=$(printf '%s\n' "$plan" | tail -n 1)
N=$(field "$last" changes)
if [ -z "$SET" ]; then
  echo "PREVIEW: nothing was written. The experiment stays completed either way; this changes only what the flag serves."
  echo "NEXT: only if the person asked to undo the rollout: show them this diff and ask them to type \"rollback $X\"," \
       "then: sh scripts/rollback.sh $X --confirm \"<what they typed>\"$(is_production && echo ' --confirm-env "<typed environment name>"')"
  exit 0
fi
if ! confirmed "$CONFIRM" "rollback $X"; then
  echo "REFUSED: --confirm must carry \"rollback $X\" as the person typed it; nothing was written. A yes is not a confirmation."
  exit 3
fi
require_env_name "$CONFIRM_ENV"
if [ "$N" = 0 ]; then
  echo "nothing to change: the environment default already matches the saved state"
else
  mapfile -t ARGS < <(printf '%s' "$last" | "$PY" -c 'import json,sys
for a in json.loads(sys.stdin.read())["args"]: print(a)' | tr -d '\r')
  [ "${#ARGS[@]}" -gt 0 ] || die "the saved state differs in a way the CLI cannot write; show the person the diff"
  # --yes: the CLI asks before every write and refuses without a terminal; the typed "rollback <id>" above is the ask.
  flagsmith flag update "$FLAG" "${ARGS[@]}" --yes >/dev/null
  echo "wrote: flagsmith flag update $FLAG ${ARGS[*]}"
fi
got=$(flagsmith eval "$FLAG" --identity rollback-check-1 --jq '{enabled, value, variant}')
echo "eval $FLAG for rollback-check-1: $got"
if { flagsmith api "$FS"; printf '%s\n' "$got"; } | "$PY" "$FLAG_STATE" verify --snapshot "$SNAP"; then
  echo "NEXT: report to the person and stop. Experiment $X stays completed; to test again, set up a new experiment."
else
  exit 1
fi
