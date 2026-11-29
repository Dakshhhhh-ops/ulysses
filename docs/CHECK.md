# `ulysses check`: can you trust this Winning?

Flagsmith calls a variation Winning once its chance to win passes 95%. Read that once and it is fair. Read it every few minutes and ship the first time it says Winning, and a do-nothing variation ships in 13.4% of A/A experiments instead of about 5% ([STATISTICS.md](STATISTICS.md)).

`ulysses check` reads one experiment's latest results from Flagsmith and tells you, per treatment, whether that Winning crosses the boundary a Ulysses stop rule with default settings would need at the experiment's current size. There's nothing to set up first: no signing keys, no contract and no service.

## One command

```bash
export FLAGSMITH_API_KEY=<organisation API key>
uvx --from git+https://github.com/Dakshhhhh-ops/ulysses ulysses check \
  --flagsmith-url https://api.flagsmith.com --environment <environment key> \
  --experiment 385 --planned-per-arm 1088
```

Options:

- `--planned-per-arm N` is the size per arm the experiment was meant to reach. Flagsmith stores no planned size.
- `--min-lift 0.1` can replace `--planned-per-arm`. It sizes the plan from the smallest relative lift that matters and control's baseline in the same results, the way `ulysses horizon` does (power 80%, 30 looks).
- `--looks K` says how many times the results have been read and could have been acted on, this read included. The default is 1.
- `--alpha` sets the two-sided level (default 0.05).
- `--metric` picks the primary metric. By default it is the first goal metric attached, which is the one Flagsmith's dashboard uses.
- `--json` prints the report as JSON.
- The key is read from `FLAGSMITH_API_KEY`, or else `FLAGSMITH_ADMIN_KEY`. The URL can also come from `FLAGSMITH_API_URL` and the environment from `FLAGSMITH_ENVIRONMENT`.

If the planned size can't be determined, the check says so and gives no verdict for a Winning treatment. It does not guess.

## Example

These are the recorded numbers from look 3 of the real-effect experiment in `data/replay-tempted.jsonl`:

```text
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
| 3 | Flagsmith says Winning for a treatment and the boundary is not crossed |
| 4 | Nothing is Winning too early, but a guardrail crosses its breach boundary |
| 5 | Flagsmith says Winning, but the planned size is unknown, so there is no verdict |
| 1 | Error: Flagsmith could not be read, no key, or bad arguments |

To gate a rollout script, ship only on exit 0, and only when the treatment appears under `trustworthy` in `--json`.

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
