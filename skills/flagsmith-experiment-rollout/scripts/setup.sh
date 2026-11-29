#!/usr/bin/env bash
# Create (or reuse) the flag, its variation, the two metrics and the experiment, with the stop rule recorded in
# the hypothesis. Skips whatever already exists. Prints the experiment id and the next command.
#
#   sh scripts/setup.sh --flag checkout_cta --control classic --variant bold \
#      --primary-event purchase --guardrail-event checkout_error \
#      --baseline-rate 0.10 --min-lift 0.40 [--name <experiment name>] [--prefix <prefix for metrics>] \
#      [--hypothesis "<text>"] [--confirm-env "<environment name, typed by the person>"]
#
# The variation's key is its value. The split is 50/50 for one variation (equal shares for more is not
# supported here). Every argument is a plain name: letters, digits, _ . -
. "$(dirname "$0")/_lib.sh"

FLAG= CONTROL= VARIANT= PRIMARY= GUARD= BASE= LIFT= NAME= PREFIX= HYP= CONFIRM=
while [ $# -gt 0 ]; do
  case $1 in
    --flag) FLAG=${2:-} ;; --control) CONTROL=${2:-} ;; --variant) VARIANT=${2:-} ;;
    --primary-event) PRIMARY=${2:-} ;; --guardrail-event) GUARD=${2:-} ;;
    --baseline-rate) BASE=${2:-} ;; --min-lift) LIFT=${2:-} ;; --name) NAME=${2:-} ;; --prefix) PREFIX=${2:-} ;;
    --hypothesis) HYP=${2:-} ;; --confirm-env) CONFIRM=${2:-} ;;
    *) die "unknown argument $1 (see the top of scripts/setup.sh)" ;;
  esac
  shift 2 || die "$1 needs a value"
done
for v in FLAG CONTROL VARIANT PRIMARY GUARD BASE LIFT; do [ -n "${!v}" ] || die "missing --$(echo "$v" | tr 'A-Z_' 'a-z-')"; done
[ "$VARIANT" != control ] || die "\"control\" is reserved; pick another variation value"
NAME=${NAME:-$FLAG}
for v in "$FLAG" "$CONTROL" "$VARIANT" "$PRIMARY" "$GUARD" "$NAME" "$PREFIX"; do
  [[ -z $v || $v =~ ^[A-Za-z0-9_.-]+$ ]] || die "\"$v\": use letters, digits, _ . - only"
done
[[ $HYP != *'"'* && $HYP != *'\'* ]] || die "--hypothesis may not contain \" or \\"

require_env_name "$CONFIRM"

plan=$("$PY" "$STOP_RULE" plan --baseline-rate "$BASE" --min-lift "$LIFT" --variants 1)
N=$(field "$plan" identities_per_arm); TAG=$(field "$plan" tag)
[ -n "$TAG" ] || die "stop_rule.py plan failed: $plan"
echo "plan: $N identities per arm; tag $TAG"

# flag and variation
if FID=$(flagsmith feature get "$FLAG" --jq .id 2>/dev/null) && [[ $FID =~ ^[0-9]+$ ]]; then
  echo "flag $FLAG exists (id $FID)"
else
  flagsmith feature create "$FLAG" --value "$CONTROL" --enabled >/dev/null
  FID=$(flagsmith feature get "$FLAG" --jq .id)
  echo "created flag $FLAG (id $FID)"
fi
VID=$(unquote "$(flagsmith feature get "$FLAG" --jq "[.variants[]? | select(.key == \"$VARIANT\") | .id][0]")")
if ! [[ $VID =~ ^[0-9]+$ ]]; then
  flagsmith feature variant add "$FLAG" --value "$VARIANT" --key "$VARIANT" --weight 0 >/dev/null
  VID=$(unquote "$(flagsmith feature get "$FLAG" --jq "[.variants[]? | select(.key == \"$VARIANT\") | .id][0]")")
  echo "added variation $VARIANT (id $VID)"
else
  echo "variation $VARIANT exists (id $VID)"
fi
[[ $VID =~ ^[0-9]+$ ]] || die "could not read the variation's id"

# metrics: reuse by name, else create
metric() {  # metric <name> <event> <up|down>
  local id
  id=$(unquote "$(flagsmith api "$(api_path experiment-metrics)" \
        --jq "[(if type == \"array\" then .[] else .results[] end) | select(.name == \"$1\") | .id][0]")")
  if ! [[ $id =~ ^[0-9]+$ ]]; then
    id=$(flagsmith api "$(api_path experiment-metrics)" --jq .id --input - <<EOF
{"name": "$1", "aggregation": "occurrence", "direction": "$3", "definition": {"version": 1, "event": "$2"}}
EOF
)
  fi
  [[ $id =~ ^[0-9]+$ ]] || die "could not create metric $1"
  printf '%s' "$id"
}
MP=$(metric "${PREFIX}${PRIMARY}" "$PRIMARY" up)
MG=$(metric "${PREFIX}${GUARD}" "$GUARD" down)
echo "metrics: primary ${PREFIX}${PRIMARY} (id $MP), guardrail ${PREFIX}${GUARD} (id $MG)"

# experiment: reuse one with this name that has not ended, else create
X=$(unquote "$(flagsmith api "$(api_path experiments)" \
      --jq "[(if type == \"array\" then .[] else .results[] end) | select(.name == \"$NAME\" and .status != \"completed\") | .id][0]")")
if [[ $X =~ ^[0-9]+$ ]]; then
  echo "experiment $NAME exists (id $X)"
else
  HYP=${HYP:-"$VARIANT beats $CONTROL on $PRIMARY without raising $GUARD"}
  X=$(flagsmith api "$(api_path experiments)" --jq .id --input - <<EOF
{"feature": $FID, "name": "$NAME",
 "hypothesis": "$HYP $TAG",
 "metrics": [{"metric": $MP, "expected_direction": "increase"},
             {"metric": $MG, "expected_direction": "not_increase"}],
 "experiment_rollout": {"enabled": true, "rollout_percentage": 100,
   "feature_state_value": {"type": "string", "value": "$CONTROL"},
   "multivariate_feature_state_values": [{"multivariate_feature_option": $VID, "percentage_allocation": 50}]}}
EOF
)
  [[ $X =~ ^[0-9]+$ ]] || die "could not create the experiment"
  echo "created experiment $NAME (id $X)"
fi
echo "{\"experiment\": $X, \"flag\": \"$FLAG\", \"variation\": \"$VARIANT\", \"variation_id\": $VID, \"planned_per_arm\": $N}"
echo "NEXT: ask the person, then: sh scripts/start.sh $X"
