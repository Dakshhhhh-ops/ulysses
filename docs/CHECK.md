# `ulysses check`: can you trust this Winning?

Flagsmith calls a variation Winning once its chance to win passes 95%. Read that once and it is fair. Read it every few minutes and ship the first time it says Winning, and a do-nothing variation ships in 13.4% of A/A experiments instead of about 5% ([STATISTICS.md](STATISTICS.md)).

`ulysses check` reads one experiment's latest results from Flagsmith and tells you, per treatment, whether that Winning crosses the boundary a Ulysses stop rule with default settings would need at the experiment's current size. There's nothing to set up first: no signing keys, no contract and no service.

## One command

```bash
FLAGSMITH_API_KEY=<organisation API key> \
  uvx --from git+https://github.com/Dakshhhhh-ops/ulysses ulysses check 385
```

That is all it needs. The first line of the output is a plain answer (ship or not, and why); the table and the details follow.

- **The environment is found for you.** With an organisation API key, `check` walks the organisations, projects and environments the key can see (GET only, nothing cached) and says which environment holds the experiment. No match, or more than one, is an error that lists what it found. `--environment <key>` (or `FLAGSMITH_ENVIRONMENT`) skips the search. `--experiment 385` still works in place of the positional id.
- **The URL** comes from `--flagsmith-url`, else `FLAGSMITH_API_URL`, else Flagsmith Cloud (`https://api.flagsmith.com`).
- **No key?** It says where to get one: in the Flagsmith dashboard, click your organisation name in the top navigation, open Organisation Settings > API Access, click Create API Key and give it admin rights. Flagsmith CLI v2 users: the same `FLAGSMITH_API_KEY` works, and for self-hosted Flagsmith the CLI's documented host-scoped variable (`FLAGSMITH_API_KEY_localhost_8000` for `http://localhost:8000`) is read too. A `flagsmith login` session is not read, because where the CLI stores it is not documented.
- **No planned size?** It still gives an honest verdict; see [With no planned size](#with-no-planned-size).

Real output, read-only against Flagsmith Cloud (experiment 1696 from [CLOUD.md](CLOUD.md), whose contract planned 1,088 per arm):

```text
Not yet: don't ship bold. Flagsmith's "Winning" is too early to trust at a planned 17119 users per arm (an assumed size, not yours); keep the experiment running.
Experiment 1696 ulysses checkout cta (completed), flag ulysses_checkout_cta, primary metric ulysses_purchase
Planned size: 17119 identities per arm, ASSUMED (you gave no plan): sized by the horizon helper: 10% relative lift, baseline rate 9.96% in control, power 80%, 30 looks
 treatment | Flagsmith chance to win | Flagsmith says | identities (control / treatment) | of planned | a stop rule needs | verdict
 bold      | 99.77%                  | Winning        | 693 / 695                        | 4%         | no stop possible  | too early
bold: Flagsmith says Winning (99.77%). Too early to trust: at 4% of the planned size (assuming the plan was 17119 per arm; the real plan is unknown) no stop rule at alpha 0.05 can call a win at all. It would be trustworthy only if you planned at most 1282 identities per arm.
Guardrails
  pass ulysses_refund_request: Flagsmith gives 95.36% that bold made it go up; a guardrail at alpha 0.01 calls a breach at 99.93%. No breach.
note Found experiment 1696 in environment 'ulysses-demo' (...), project 'ulysses', organisation 'hello'.
...
Too early to trust: Flagsmith says Winning for bold, and the boundary is not crossed. (exit 3)
```

The real plan was 1,088 per arm, under the 1,282 the check reports, and the signed contract did call that win. Passing `--planned-per-arm 1088` checks against it.

Options:

- `--planned-per-arm N` is the size per arm the experiment was meant to reach. Flagsmith stores no planned size.
- `--min-lift 0.1` can replace `--planned-per-arm`. It sizes the plan from the smallest relative lift that matters and control's baseline in the same results, the way `ulysses horizon` does (power 80%, 30 looks).
- `--default-min-lift 0.1` is the assumed smallest lift that matters when you give neither of the two above (default 10% relative, power from `--power`). `0` turns the assumption off.
- `--looks K` says how many times the results have been read and could have been acted on, this read included. The default is 1.
- `--alpha` sets the two-sided level (default 0.05).
- `--metric` picks the primary metric. By default it is the first goal metric attached, which is the one Flagsmith's dashboard uses.
- `--json` prints the report as JSON.
- The key is read from `FLAGSMITH_API_KEY`, or else `FLAGSMITH_ADMIN_KEY`. The URL can also come from `FLAGSMITH_API_URL` and the environment from `FLAGSMITH_ENVIRONMENT`.

## With no planned size

Flagsmith stores no planned size, and the check does not guess one silently. It uses three things that are true without one:

1. **A floor that holds for every plan.** For any stop rule with total two-sided level alpha (any spending function, any number of looks, any spacing, any planned size), the boundary b_k at every look satisfies P0(|Z_k| > b_k) <= P0(the rule stops by look k) <= alpha, so b_k >= Phi^-1(1 - alpha/2). Split over m treatments (Bonferroni), no plan accepts a chance to win below 1 - alpha/(2m): **97.5% for one treatment** at alpha 0.05, 98.75% for two. A Winning under that floor is "too early under any plan" (exit 3). The bound is reached only by a single look at or past the plan. `tests/test_check.py` checks it against the boundary code for 1 to 10 looks at fractions from 0.1 to past the plan; the guardrail rule's one-sided floor, Phi^-1(1 - 0.01/m), follows the same way.
2. **The largest plan under which the reading holds.** Above the floor, the boundary falls as identities per arm over the plan grows, so the reading crosses for every plan up to some N and none above it. The check finds that N exactly, with the same boundary function the verdict uses, and says "trustworthy only if you planned at most N per arm".
3. **An assumed plan, labelled as one.** If Flagsmith's results carry control's baseline, the CLI sizes a default plan (10% relative lift, 80% power, as `ulysses horizon` does) and gives the verdict for it, marked ASSUMED in the planned-size line, in each message, in the first line and as `planned_assumed: true` in `--json`.

Only when no baseline can be read (or `--default-min-lift 0`) and the reading is above the floor does the check answer "no verdict" (exit 5), with the N from step 2.

## Example

These are the recorded numbers from look 3 of the real-effect experiment in `data/replay-tempted.jsonl`:

```text
Not yet: don't ship bold. Flagsmith's "Winning" is too early to trust at a planned 1088 users per arm; keep the experiment running.
Experiment 385 exp-385 (running), flag ulysses_checkout_cta, primary metric ulysses_purchase
Planned size: 1088 identities per arm, given (--planned-per-arm)
 treatment | Flagsmith chance to win | Flagsmith says | identities (control / treatment) | of planned | a stop rule needs | verdict
 bold      | 97.39%                  | Winning        | 677 / 681                        | 62%        | 99.55%            | too early
bold: Flagsmith says Winning (97.39%). Too early to trust: at 62% of the planned size a stop rule at alpha 0.05 needs 99.55%.
Guardrails
  pass ulysses_refund_request: Flagsmith gives 94.17% that bold made it go up; a guardrail at alpha 0.01 calls a breach at 99.27%. No breach.
note Sample ratio: the arms match the split Flagsmith serves (p = 0.91).
Too early to trust: Flagsmith says Winning for bold, and the boundary is not crossed. (exit 3)
```

The signed contract on that run needed 99.57% at the same look. That figure counts its two earlier looks. `--looks 3` reproduces it: 99.567%.

## Exit codes

| code | meaning |
|---|---|
| 0 | No treatment is Winning too early: every Winning crosses the boundary, or nothing is Winning |
| 3 | Flagsmith says Winning for a treatment and the boundary is not crossed, at the plan given or assumed, or under any plan (below the floor) |
| 4 | Nothing is Winning too early, but a guardrail crosses its breach boundary |
| 5 | No plan was given or could be assumed, and a Winning (or a guardrail reading) is above the floor, so the verdict depends on the plan. Rare |
| 1 | Error: Flagsmith could not be read, no key, or bad arguments |

To gate a rollout script, ship only on exit 0, only when the treatment appears under `trustworthy` in `--json`, and only with `planned_assumed: false`, that is with your own `--planned-per-arm`. An assumed plan is a default, not your plan.

## The boundary it uses

Nothing was signed before the data, so the check has to pick a convention. It uses the boundary a default contract uses: Lan-DeMets O'Brien-Fleming alpha spending at alpha 0.05 two-sided, with alpha split evenly over the treatments.

- The information fraction is identities per arm (the smaller of control and the treatment) divided by the planned size.
- The current read counts as look K of K evenly spaced looks up to that fraction. With the default K = 1, this is the most lenient boundary any plan gives at this size, because earlier looks spend alpha that this look can no longer spend. So the check never calls a Winning premature on the strength of a look it had to assume.
- At or past the planned size, the read is the final look and spends all the alpha that is left.

Guardrails get the contract's one-sided Pocock-type boundary at alpha 0.01. The sample-ratio check is the contract's chi-square test of Flagsmith's exposure counts against the split that Flagsmith's rollout serves.

## For agents: the `check_winner` MCP tool

`ulysses mcp` exposes the same check as `check_winner`. The agent passes the numbers Flagsmith shows: `chance_to_win` per treatment, `identities` per arm, `planned_per_arm`, and optionally `looks`, `alpha` and `guardrail_chance_to_win`. The tool computes only on those arguments. It reaches no service and no Flagsmith, holds no key and writes nothing, and its annotation is read-only and closed-world.

## What it does not guarantee

- **It is advisory.** Nothing stops anyone from reading again, moving the planned size or shipping anyway. Only a stop rule signed before the data (a Ulysses contract) makes the rule binding and holds the agent to it.
- **A planned size chosen after seeing the results weakens the check.** Use the size you would have planned. With `--min-lift`, the baseline comes from these same results.
- **It uses whatever Flagsmith last computed.** It never asks Flagsmith to refresh, so the numbers can be up to one refresh old.
- **The key needs admin rights.** On open-source Flagsmith, any key that can read experiments is an admin key that can also write. `ulysses check` sends only GET requests: its HTTP transport refuses anything else before it leaves the machine. Even so, the key you give it could write, so keep it out of an agent's reach. The MCP tool needs no key at all.
