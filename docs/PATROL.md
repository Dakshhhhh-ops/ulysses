# `ulysses patrol`: the warning inside Flagsmith, for every experiment

`ulysses check` tells you, for one experiment, whether Flagsmith's Winning crosses the boundary a stop rule needs at the experiment's size. The answer stays in your terminal. `ulysses patrol` takes it to the place people decide: Flagsmith's own dashboard. It walks every running or paused experiment in a project, runs the same check on each, and when Flagsmith says Winning but the boundary is not crossed, it marks that experiment's flag **Unhealthy** through Flagsmith's Feature Health. The reason reads, for example:

> **Ulysses patrol: Winning too early: 99.7% vs 99.998% needed at 28% of planned size**
> Flagsmith says 'bold' is Winning on 'ulysses_purchase' (chance to win 99.7%), but a stop rule at alpha 0.05 needs 99.998% at 300 of 1,088 identities per arm. Experiment 2713 (ulysses patrol demo). ...

When the Winning becomes trustworthy, stops being a Winning, or the experiment is completed or deleted, patrol marks the flag Healthy again. No contract, no signing and no service are needed. The experiments do not have to be governed by Ulysses.

## Run it

```bash
export FLAGSMITH_API_KEY=<organisation admin API key>
uv run ulysses patrol --flagsmith-url https://api.flagsmith.com --project <project id> \
    --planned-per-arm 1088 --once           # one pass; exit 3 if anything is Winning too early
uv run ulysses patrol --project <id> --plan plans.toml --every 15m   # keep going
```

Options:

- `--project` (or `FLAGSMITH_PROJECT_ID`): the project to walk. Every environment in it is patrolled unless `--environment <key, name or id>` names one.
- `--once` (the default) or `--every 15m` (`90s`, `1h`; at least a minute). In a loop, a failed pass (Flagsmith unreachable) is printed and the next pass runs on time.
- The planned size: `--planned-per-arm N` for every experiment, `--min-lift 0.1` to size each one from its control baseline as `ulysses check --min-lift` does, or `--plan plans.toml` per experiment (below). `--looks`, `--alpha` and `--power` mean what they mean for `ulysses check`.
- `--dry-run`: decide and print, report nothing and create nothing.
- `--health-webhook-url`: the project's Feature Health Webhook provider URL. By default patrol reads it from Flagsmith and, if the project has no Webhook provider, creates one (`--no-create-provider` to refuse that).
- `--json` prints each pass as one JSON line. `--docs-url` changes the link shown with the alert.

Exit codes with `--once`: 0 nothing is Winning too early, 3 at least one experiment is Winning too early (whether its alert was new or already standing), 1 an error (for example a report Flagsmith refused).

## No planned size, no verdict

Flagsmith stores no planned size, and the boundary depends on the fraction of it reached. Without one, `check` gives "no verdict" for a Winning and patrol does nothing for that experiment: it marks nothing, and it leaves any earlier patrol alert on that flag as it is. Patrol never guesses a size. Without any size option it prints a note saying every Winning will get no verdict.

Sizes per experiment go in a small TOML file. An experiment id wins over a flag name, which wins over `[default]`, which wins over the command line:

```toml
[default]
min_lift = 0.10            # size every experiment from its control baseline and a 10% lift

[flag.ulysses_checkout_cta]
planned_per_arm = 2000

[experiment.385]
planned_per_arm = 1088
looks = 3                  # also allowed: alpha, power, metric, skip

[experiment.390]
skip = true                # not patrolled
```

`skip` is not inherited, so `[default] skip = true` plus some `[experiment.<id>]` tables patrols only those experiments. That is how the Cloud run below left other people's experiments in the same project alone.

## How it stays quiet (no spam, no state file)

Patrol keeps no state of its own. The state is Flagsmith's: `GET /api/v1/projects/<p>/feature-health/events/` returns the latest event per provider, environment and feature.

- A patrol alert is a Webhook event whose first title starts with `Ulysses patrol`.
- The reason is built only from Flagsmith's numbers (identities, chance to win, the boundary from them), with no clock. Patrol reports Unhealthy only when the flag's latest Webhook event in that environment is not already the same patrol alert, word for word. Rerunning on the same results sends nothing. Patrol never refreshes results, so the alert changes only when someone else's refresh changes Flagsmith's numbers: at most one report per refresh, and with `--every 15m` at most one per experiment every 15 minutes.
- Healthy is reported only over a standing patrol alert.
- Webhook events carry no external id, so every caller of a project's Webhook provider shares one latest-event slot per flag and environment, including the Ulysses service's own guardrail and deviation alerts (`health.py`). Patrol never writes over another caller's standing Unhealthy event ("held back" in the output), and never clears one. Alerts from other providers, such as Grafana, sit in their own slots and are not touched.
- A report that cannot be delivered is tried three times. It is not queued: the next pass sees that Flagsmith still lacks the alert and sends it then.

Events are scoped to the experiment's environment, by environment name, as Flagsmith's Webhook payload takes it.

## What it can and cannot write

The admin key reaches Flagsmith only through `PatrolTransport`, which sends GET requests and one kind of POST: creating the project's Feature Health provider (`/api/v1/projects/<p>/feature-health/providers/`). Every other write is refused before it leaves the process, so patrol cannot refresh results or start, pause, complete, re-weight or edit an experiment (`tests/test_patrol.py::test_transport_refuses_every_write_but_the_provider`). Feature Health events go to the provider's signed webhook URL without the admin key, as in `health.py`. The verdict is advisory, as with `check`: Flagsmith shows the flag Unhealthy, and nothing stops anyone from shipping it anyway.

## Scope

Patrol warns about one thing: a Winning that does not cross the boundary. Guardrail breaches and sample-ratio mismatches are what `check` and the contract service report. Patrol takes each read as the first and only look (`--looks 1`), the most lenient boundary at that size, so its warnings never rest on looks it had to assume. If people have acted on earlier reads, a larger `looks` in the plan makes the boundary stricter. Paused experiments are patrolled like running ones, since a paused experiment can still be shipped.

## Verified on Flagsmith Cloud

One run on Flagsmith Cloud (`https://api.flagsmith.com`, free plan), in the organisation used for [CLOUD.md](CLOUD.md). `scripts/patrol_cloud_demo.py` played the experiment owner. It created the flag `ulysses_patrol_cta` and experiment 2713 (purchase goal metric), started it, sent synthetic identities through the Python SDK (purchase 10% after classic, 18% after bold), and pressed refresh. Patrol only read and reported. The plans file held `[default] skip = true` and `[experiment.2713] planned_per_arm = 1088`, so the two experiments another run had going in the same environment were listed as skipped and never marked.

| Step | Flagsmith's numbers | Patrol | Latest Webhook event, read back from `GET /projects/56955/feature-health/events/` |
|---|---|---|---|
| 300 / 329 identities | bold 99.71% chance to win, Winning | `marked Unhealthy`, exit 3 | `UNHEALTHY` on feature `ulysses_patrol_cta`, environment `ulysses-demo`: "Ulysses patrol: Winning too early: 99.7% vs 99.998% needed at 28% of planned size" |
| same results, run again | unchanged | `alert already standing`, nothing sent | the same event |
| 800 / 843 identities | crosses the boundary at 74% of 1,088 | `cleared (Healthy)`, exit 0; the next pass sent nothing | `HEALTHY`, "Ulysses patrol: cleared", "Experiment 2713: Flagsmith's Winning now crosses the boundary: bold crosses the boundary." |
| same results, plan raised to 5,000 per arm | 99.997% at 16% of the plan | `marked Unhealthy` ("99.997% vs 99.999998% needed") | `UNHEALTHY` |
| experiment completed (by the demo script, keeping control) | completed | `ended`, `cleared (Healthy)`; the next pass lists nothing for it | `HEALTHY`, "Experiment 2713: Flagsmith shows it completed, no longer running." |

That run used an earlier wording of the trustworthy line. The current one gives the numbers: "Flagsmith's Winning for 'bold' is now trustworthy: 99.95% against 99.1% needed at 74% of planned size." (from the tests, not Cloud)

**Not verified: how Flagsmith's dashboard shows it.** The Cloud organisation is reached with an organisation API key only, and that key cannot sign in to the dashboard, so there is no screenshot of the Unhealthy tag on Cloud. On self-hosted Flagsmith the dashboard hides Feature Health unless its own `feature_health` flag is on ([FEATURE-HEALTH.md](FEATURE-HEALTH.md#seeing-it-in-the-dashboard)). What is verified is what Flagsmith stored and returns from its API: the events above, on the right feature and environment.

Reproduce:

```bash
uv run python scripts/patrol_cloud_demo.py setup --project <id> --organisation <id> --per-arm 300
uv run ulysses patrol --flagsmith-url https://api.flagsmith.com --project <id> --plan plans.toml --once
uv run python scripts/patrol_cloud_demo.py traffic --per-arm 800
uv run ulysses patrol --flagsmith-url https://api.flagsmith.com --project <id> --plan plans.toml --once
uv run python scripts/patrol_cloud_demo.py complete
```

The demo script reads the key from the variable named by `--org-key-env` (default `FLAGSMITH_CLOUD_ADMIN_KEY`), in the environment or the git-ignored `.env.local`, and keeps its state in `.run/patrol-cloud.json`.

## Tests

`tests/test_patrol.py` runs patrol over the fake Flagsmith, the in-memory double whose Feature Health webhook and latest-event endpoint follow Flagsmith's source. It covers marking, word-for-word idempotence across fresh `Patrol` objects, one update per new results, clearing on trustworthy, on not-Winning, on completed and on deleted experiments, no verdict without a size (and leaving a standing alert alone), holding back over another caller's alert, Grafana slots, dry run, an unreachable webhook retried by the next pass, no experiment writes, environment filtering, several treatments, the plans file, the interval parser, the percentage wording, the write-refusing transport, the loop and the CLI.
