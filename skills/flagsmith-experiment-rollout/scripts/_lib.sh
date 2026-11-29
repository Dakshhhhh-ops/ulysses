# Sourced by setup.sh, start.sh, look.sh and complete.sh. Not run on its own.
# Needs: the Flagsmith CLI v2 (`flagsmith`) bound to the project and environment, and Python 3.8+ (stdlib only).

set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
if [ -n "${PYTHON:-}" ]; then PY=$PYTHON
elif command -v python3 >/dev/null 2>&1 && python3 -c 'import sys' >/dev/null 2>&1; then PY=python3
else PY=python; fi
STOP_RULE="$HERE/stop_rule.py"

die() { echo "ERROR: $*" >&2; exit 1; }
unquote() { local s=$1; s=${s%$'\r'}; s=${s#\"}; s=${s%\"}; printf '%s' "$s"; }

# The environment the checkout is bound to, and its name.
E=$(unquote "$(flagsmith config --jq .environment.value)")
[ -n "$E" ] && [ "$E" != null ] || die "no environment bound: run flagsmith init --project <p> --environment <key> first"
ENV_NAME=$(unquote "$(flagsmith environment get "$E" --jq .name)")

# api_path seg... -> api/v1/environments/$E/seg/.../ : one / between parts, one at the end, never //.
api_path() {
  local p="api/v1/environments/$E" s
  for s in "$@"; do
    while [[ $s == /* ]]; do s=${s#/}; done
    while [[ $s == */ ]]; do s=${s%/}; done
    [ -n "$s" ] && p="$p/$s"
  done
  while [[ $p == *//* ]]; do p=${p//\/\//\/}; done
  printf '%s/' "$p"
}

is_production() { [[ $(printf '%s' "$ENV_NAME" | tr '[:upper:]' '[:lower:]') == *prod* ]]; }

# require_env_name <value of --confirm-env>: before any write to a production environment, the person's typed
# environment name must be passed exactly. A "yes" is not enough.
require_env_name() {
  if is_production && [ "${1:-}" != "$ENV_NAME" ]; then
    echo "REFUSED: \"$ENV_NAME\" is a production environment and nothing was written. Show the person the command" \
         "and ask them to type the environment's name. Then rerun with --confirm-env \"<the name they typed>\"." \
         "A yes is not a confirmation."
    exit 3
  fi
}

need_id() { [[ ${1:-} =~ ^[0-9]+$ ]] || die "experiment id must be a number, for example: $2 412"; }

# check X: GET the experiment and its results (whole bodies) and print the stop rule's verdict line.
check() {
  { flagsmith api "$(api_path experiments "$1")"; flagsmith api "$(api_path experiments "$1" results)"; } \
    | "$PY" "$STOP_RULE" check -
}

# field <json> <key>: one top-level value from a JSON line ("" when absent).
field() {
  printf '%s' "$1" | "$PY" -c 'import json,sys
d=json.loads(sys.stdin.read() or "{}"); v=d.get(sys.argv[1])
print("" if v is None else (json.dumps(v) if isinstance(v,(dict,list)) else v))' "$2"
}
