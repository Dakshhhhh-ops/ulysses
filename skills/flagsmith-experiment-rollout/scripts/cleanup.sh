#!/usr/bin/env bash
# Finish the job once experiment X's result is permanent: print the code-removal checklist (read-only), then,
# after the code change has shipped and the person types "archive <flag>", archive the flag. Archive, never delete:
# the flag, its history and the experiment stay in Flagsmith and can be unarchived.
#   sh scripts/cleanup.sh <experiment id>                                  the checklist; writes nothing
#   sh scripts/cleanup.sh <experiment id> --archive --confirm "archive <flag>" [--confirm-env "<typed name>"]
. "$(dirname "$0")/_lib.sh"
X=${1:-}; need_id "$X" "sh scripts/cleanup.sh"; shift
ARCHIVE= CONFIRM= CONFIRM_ENV=
while [ $# -gt 0 ]; do
  case $1 in
    --archive) ARCHIVE=1; shift ;;
    --confirm) CONFIRM=${2:-}; shift 2 || true ;;
    --confirm-env) CONFIRM_ENV=${2:-}; shift 2 || true ;;
    *) die "unknown argument $1 (see the top of scripts/cleanup.sh)" ;;
  esac
done
d=$(flagsmith api "$(api_path experiments "$X")" | "$PY" "$FLAG_STATE" decision)
FLAG=$(field "$d" flag); KEPT=$(field "$d" kept); STATUS=$(field "$d" status)
[ -n "$FLAG" ] || die "could not read experiment $X's flag"
if [ "$STATUS" != completed ] || [ -z "$KEPT" ]; then
  echo "REFUSED: experiment $X is $STATUS, not completed with a decision; the result is not permanent. Nothing was written."
  exit 3
fi
LOST=$(printf '%s' "$d" | "$PY" -c 'import json,sys; print(", ".join(json.loads(sys.stdin.read())["lost"]) or "none")')
cat <<EOF
decision: $(field "$d" rollout_decision); keep "$KEPT"; remove: $LOST
code-removal checklist for flag $FLAG (do it in the code with your editor, not in Flagsmith):
  1. Find every use: git grep -n "$FLAG"  (app code, tests, fixtures, SDK default or bootstrap state, config, docs).
  2. Keep the "$KEPT" path as plain code; delete the code paths for: $LOST.
  3. Remove the flag read (getExperimentFlag / getValue / isFeatureEnabled for "$FLAG") and its exposure wiring.
     Keep trackEvent calls whose event other metrics still use.
  4. Run the tests, show the person the diff, and ship it. Only then archive: archived flags are hidden, and any
     code still reading "$FLAG" should not depend on it.
EOF
if [ -z "$ARCHIVE" ]; then
  echo "NEXT: make the code change and show the diff. Once it has shipped and the person agrees, ask them to type" \
       "\"archive $FLAG\", then: sh scripts/cleanup.sh $X --archive --confirm \"<what they typed>\""
  exit 0
fi
if ! confirmed "$CONFIRM" "archive $FLAG"; then
  echo "REFUSED: --confirm must carry \"archive $FLAG\" as the person typed it; nothing was archived. A yes is not a confirmation."
  exit 3
fi
# The flag belongs to the project, so archiving it reaches every environment: any production one needs its typed name.
PRODS=$(flagsmith environment list --json | "$PY" -c 'import json,sys
d=json.loads(sys.stdin.read() or "[]"); d=d.get("results", []) if isinstance(d, dict) else d
print("\n".join(e.get("name","") for e in d if isinstance(e, dict) and "prod" in e.get("name","").lower()))')
if [ -n "$PRODS" ] && ! printf '%s\n' "$PRODS" | grep -qxF -- "$CONFIRM_ENV"; then
  echo "REFUSED: archiving $FLAG reaches every environment in the project, including production ($(echo $PRODS))." \
       "Nothing was archived. Ask the person to type the production environment's name, then rerun with" \
       "--confirm-env \"<the name they typed>\". A yes is not a confirmation."
  exit 3
fi
# `flagsmith feature get` does not return is_archived (its keys: id, name, type, default_value, enabled, variants),
# so read it from the Admin API's feature body: api/v1/projects/<project>/features/<id>/ (GET only).
FID=$(unquote "$(flagsmith feature get "$FLAG" --jq .id)")
P=$(unquote "$(flagsmith config --jq .project.value)")
[[ $FID =~ ^[0-9]+$ && $P =~ ^[0-9]+$ ]] || die "could not read the flag's or the project's id"
archived() { unquote "$(flagsmith api "$(api_v1_path projects "$P" features "$FID")" --jq .is_archived)"; }
if [ "$(archived)" = true ]; then
  echo "ARCHIVED: $FLAG was already archived; nothing written"; exit 0
fi
# --yes: the CLI asks before every write and refuses without a terminal; the typed "archive <flag>" above is the ask.
flagsmith feature update "$FLAG" --archive --yes >/dev/null
if [ "$(archived)" = true ]; then
  echo "ARCHIVED: $FLAG is archived (not deleted). Experiment $X and the flag's history stay in Flagsmith."
  echo "NEXT: report to the person. The job is done. If they ever want it back, they unarchive it in the dashboard."
else
  echo "NOT ARCHIVED: Flagsmith does not report $FLAG as archived. Show the person and stop."
  exit 1
fi
