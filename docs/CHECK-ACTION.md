# `ulysses check` as a rollout gate in GitHub Actions

`check/action.yml` wraps [`ulysses check`](CHECK.md) as a composite action. It reads one Flagsmith experiment's latest results (GET only), writes the verdict table to the job summary, sets step outputs, and fails the step when the verdict is one you listed in `fail-on`. Put it in front of whatever rolls a variation out, and nothing rolls out on a Winning that is too early to trust.

```yaml
- id: check
  uses: Dakshhhhh-ops/ulysses/check@main   # pin a commit SHA for a gate you rely on
  env:
    FLAGSMITH_API_KEY: ${{ secrets.FLAGSMITH_API_KEY }}
  with:
    environment: ${{ vars.FLAGSMITH_ENVIRONMENT }}
    experiment: "385"
    planned-per-arm: "1088"
```

A complete workflow, run by hand or on a schedule, with a rollout job that runs only on a trustworthy verdict, is in [examples/rollout-gate.yml](examples/rollout-gate.yml). Its rollout step is a placeholder that prints and changes nothing. Put your own rollout there.

## Inputs

| input | default | meaning |
|---|---|---|
| `environment` | required | Flagsmith environment key |
| `experiment` | required | Flagsmith experiment id |
| `flagsmith-url` | `https://api.flagsmith.com` | Flagsmith API base URL, for self-hosted Flagsmith too |
| `planned-per-arm` | empty | identities per arm the experiment was meant to reach |
| `min-lift` | empty | instead of `planned-per-arm`: smallest relative lift that matters; the size comes from control's baseline |
| `looks` | `1` | reads of these results anyone could have acted on, this one included |
| `alpha` | `0.05` | two-sided level of the stop rule |
| `metric` | empty | primary metric name; default is the first goal metric |
| `auth-scheme` | `Api-Key` | `Token` for a user token |
| `fail-on` | `too-early,guardrail,no-verdict` | verdicts that fail the step (see below) |
| `ulysses-source` | empty | override the `uvx --from` spec |
| `python-version` | `3.12` | Python that uv uses |

The key comes only from the step's `env` as `FLAGSMITH_API_KEY`. It is not an input, so it never shows up in the `with:` block or the action's inputs. `ulysses check` sends GET requests only, and its HTTP transport refuses anything else. Still, on open-source Flagsmith the key that reads experiments can also write, so keep it in a secret, and keep the job that holds it separate from the job that rolls out.

## Outputs

| output | values |
|---|---|
| `verdict` | `too-early`, `guardrail`, `no-verdict`, `trustworthy`, `nothing-winning`, or `error` |
| `exit-code` | `0`, `3`, `4`, `5` as in [CHECK.md](CHECK.md#exit-codes), or `1` on error |
| `trustworthy-treatments` | comma-separated treatments whose Winning crosses the boundary; empty if none |
| `too-early-treatments` | comma-separated treatments Flagsmith calls Winning that do not cross it |

Exit 0 covers two cases: a treatment is trustworthy, or nothing is Winning at all. `verdict` tells them apart.

## `fail-on`

A comma-separated list:

- `too-early`: Flagsmith says Winning and the boundary is not crossed (exit 3).
- `guardrail`: a guardrail crosses its breach boundary (exit 4).
- `no-verdict`: Flagsmith says Winning but there is no planned size (exit 5).
- `not-trustworthy`: no treatment crosses the boundary. This includes "nothing is Winning", so the step passes only on `verdict == trustworthy`. A gate in front of a rollout should use it, and the example does.
- `none`: never fail on a verdict. The step only reports.

An error always fails the step: no key, Flagsmith unreachable, bad arguments, unknown `fail-on` value. When a verdict is not in `fail-on` the step passes with a warning annotation. Read `outputs.verdict` before acting on it.

## Job summary

The step appends this to the run's summary page (look 3 of the recorded real-effect run in `data/replay-tempted.jsonl`):

```markdown
### Ulysses check: ❌ Too early to trust

| treatment | Flagsmith's chance to win | Winning? | identities (control / treatment) | of planned | a stop rule needs | verdict |
|---|---:|:---:|---:|---:|---:|---|
| bold | 97.39% | Winning | 677 / 681 | 62% | 99.55% | ❌ too early |
```

Below the table come one line per treatment, the guardrails, the notes (sample ratio, how the plan was sized), the summary with the exit code, and the boundary convention. Every name in it came from Flagsmith and is escaped, so a pipe or angle bracket in a name can't break the table.

The CLI writes it, so you can make the same file outside Actions:

```bash
ulysses check --environment <key> --experiment 385 --planned-per-arm 1088 \
  --summary-md summary.md --github-output outputs.txt
```

`--summary-md PATH` appends the markdown report to PATH. `--github-output PATH` appends `verdict=`, `exit-code=`, `trustworthy-treatments=` and `too-early-treatments=` lines. Both append, because GitHub collects every step's lines in one file. The console report is printed as usual (or JSON with `--json`).

## Which Ulysses it runs

The action installs Ulysses with `uvx --from git+https://github.com/<action repository>@<action ref>`, so `@main` runs main and `@<sha>` runs that commit. GitHub leaves `github.action_repository` and `github.action_ref` empty in some cases, for example `uses: ./check` from a checkout of this repo. Then the action installs from the checkout it was loaded from (`github.action_path/..`). If neither works, it installs from main and says so in a warning. `ulysses-source` overrides all of this with any `uvx --from` spec.

## Scheduled gates and `looks`

A gate on a schedule reads the results again and again, and that repeated reading is the problem `ulysses check` exists to catch. Each run is a look. Pass the number of reads that could have been acted on. The example passes `github.run_number` on scheduled runs. That is an upper bound when the workflow started after the experiment, and more looks only make the boundary stricter, so an overcount errs on the safe side. With the default `looks: 1` the boundary is the most lenient any plan gives at this size.

## What is and is not verified

- Tested in this repo (`tests/test_check_action.py`): the markdown table and its escaping, the output lines, `--summary-md` and `--github-output` on the CLI, that `action.yml` and the example workflow parse with the inputs, outputs and steps described here, and `check/run.sh` (the action's shell step) run under bash against the real CLI, with Flagsmith replaced by the in-memory fake, for too-early, trustworthy, nothing-winning, fail-on variations, a missing key and a bad `fail-on`.
- On GitHub's runners: [`.github/workflows/check-action.yml`](../.github/workflows/check-action.yml) boots the repo's docker-compose Flagsmith, runs `scripts/ci_check_fixture.py` (first user, organisation and admin key; one experiment started with a planted effect, purchases 10% after classic and 40% after bold; 300 synthetic identities per arm sent through the official Flagsmith Python SDK; Flagsmith's results refreshed), then runs the action with `uses: ./check` and `fail-on: none` and asserts its outputs. The expected verdict is `trustworthy`; anything else is a warning, `error` fails the job. It exercises `setup-uv`, the install from the checkout (`github.action_path/..`) and the outputs on Ubuntu.
- Not tested: `uvx` installing from GitHub (`uses: Dakshhhhh-ops/ulysses/check@<ref>`) and Windows runners.
- The verdict is advisory, as in [CHECK.md](CHECK.md#what-it-does-not-guarantee). A workflow can be edited, re-run, or given a different planned size after the results are in. Only a Ulysses contract signed before the data makes the stop rule binding.
