#!/usr/bin/env bash
# The body of the "Run ulysses check" step in check/action.yml. Inputs arrive as IN_* environment variables
# (never interpolated into the script), the key as FLAGSMITH_API_KEY. ULYSSES_BIN, if set, replaces the
# uvx command; the repo's tests use it to run this script against a local `uv run ulysses`.
set -uo pipefail

summary="${GITHUB_STEP_SUMMARY:-/dev/null}"
output="${GITHUB_OUTPUT:-/dev/null}"

say_error() {
  echo "::error title=ulysses check::$1"
  printf '### Ulysses check: error\n\n%s\n\n' "$1" >> "$summary"
  printf 'verdict=error\nexit-code=1\ntrustworthy-treatments=\ntoo-early-treatments=\n' >> "$output"
  exit 1
}

# Which verdicts fail the step.
fail_too_early=0; fail_guardrail=0; fail_no_verdict=0; fail_not_trustworthy=0
IFS=', ' read -r -a tokens <<< "${IN_FAIL_ON:-too-early,guardrail,no-verdict}"
for t in "${tokens[@]}"; do
  case "$t" in
    "") ;;
    too-early) fail_too_early=1 ;;
    guardrail) fail_guardrail=1 ;;
    no-verdict) fail_no_verdict=1 ;;
    not-trustworthy) fail_not_trustworthy=1 ;;
    none) ;;
    *) say_error "fail-on: unknown value '$t' (use too-early, guardrail, no-verdict, not-trustworthy or none)" ;;
  esac
done

[ -n "${IN_ENVIRONMENT:-}" ] || say_error "the environment input is empty"
[ -n "${IN_EXPERIMENT:-}" ] || say_error "the experiment input is empty"
if [ -z "${FLAGSMITH_API_KEY:-}${FLAGSMITH_ADMIN_KEY:-}" ]; then
  say_error "FLAGSMITH_API_KEY is not set: pass it to this step with env: FLAGSMITH_API_KEY: \${{ secrets.FLAGSMITH_API_KEY }}"
fi
if [ -n "${IN_PLANNED:-}" ] && [ -n "${IN_MIN_LIFT:-}" ]; then
  say_error "give planned-per-arm or min-lift, not both"
fi

# Where Ulysses comes from: the ref this action was used at, so the gate runs the code it was pinned to.
if [ -n "${ULYSSES_BIN:-}" ]; then
  read -r -a cmd <<< "$ULYSSES_BIN"
  source_desc="ULYSSES_BIN ($ULYSSES_BIN)"
else
  if [ -n "${IN_SOURCE:-}" ]; then
    src="$IN_SOURCE"
  elif [ -n "${ACTION_REPOSITORY:-}" ] && [ -n "${ACTION_REF:-}" ]; then
    src="git+https://github.com/${ACTION_REPOSITORY}@${ACTION_REF}"
  elif [ -n "${ACTION_PATH:-}" ] && [ -f "${ACTION_PATH}/../pyproject.toml" ]; then
    # `uses: ./check` from a checkout of this repo: GitHub leaves action_repository and action_ref empty.
    src="$(cd "${ACTION_PATH}/.." && pwd)"
  else
    src="git+https://github.com/Dakshhhhh-ops/ulysses@main"
    echo "::warning title=ulysses check::could not tell which ref this action runs at; installing Ulysses from main"
  fi
  cmd=(uvx --from "$src" ulysses)
  source_desc="$src"
fi
echo "Ulysses from: $source_desc"

args=(check --experiment "$IN_EXPERIMENT" --environment "$IN_ENVIRONMENT"
      --looks "${IN_LOOKS:-1}" --alpha "${IN_ALPHA:-0.05}" --auth-scheme "${IN_AUTH:-Api-Key}"
      --summary-md "$summary" --github-output "$output")
[ -n "${IN_URL:-}" ] && args+=(--flagsmith-url "$IN_URL")
[ -n "${IN_PLANNED:-}" ] && args+=(--planned-per-arm "$IN_PLANNED")
[ -n "${IN_MIN_LIFT:-}" ] && args+=(--min-lift "$IN_MIN_LIFT")
[ -n "${IN_METRIC:-}" ] && args+=(--metric "$IN_METRIC")

"${cmd[@]}" "${args[@]}"
code=$?

case "$code" in
  0)
    # Exit 0 covers both "a Winning crosses the boundary" and "nothing is Winning"; the outputs tell them apart.
    if [ "$fail_not_trustworthy" = 1 ] && ! grep -q '^verdict=trustworthy$' "$output" 2>/dev/null; then
      echo "::error title=ulysses check::no treatment crosses the boundary (fail-on: not-trustworthy)"
      exit 1
    fi
    exit 0 ;;
  3) [ "$fail_too_early" = 1 ] && { echo "::error title=ulysses check::Flagsmith says Winning, but it is too early to trust"; exit 3; } ;;
  4) [ "$fail_guardrail" = 1 ] && { echo "::error title=ulysses check::a guardrail crosses its breach boundary"; exit 4; } ;;
  5) [ "$fail_no_verdict" = 1 ] && { echo "::error title=ulysses check::Flagsmith says Winning, but there is no planned size, so no verdict"; exit 5; } ;;
  *)
    # ulysses check failed before it had a report (bad key, unreachable Flagsmith, bad arguments).
    printf '### Ulysses check: error\n\nulysses check exited %s before it had a report; see the step log.\n\n' "$code" >> "$summary"
    printf 'verdict=error\nexit-code=%s\ntrustworthy-treatments=\ntoo-early-treatments=\n' "$code" >> "$output"
    echo "::error title=ulysses check::ulysses check exited $code before it had a report; see the log above"
    exit 1 ;;
esac
if [ "$fail_not_trustworthy" = 1 ]; then
  echo "::error title=ulysses check::no treatment crosses the boundary (fail-on: not-trustworthy)"
  exit 1
fi
echo "::warning title=ulysses check::verdict exit $code is not in fail-on, so the step passes; do not roll out on it"
exit 0
