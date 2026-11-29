---
name: flagsmith-experiment-rollout
description: Runs a Flagsmith A/B experiment from plan to rollout with the Flagsmith CLI - sizes it, records a stop rule in the experiment before it starts, reads results on Flagsmith's five-minute refresh without peeking, checks guardrails, then completes it and rolls the winner (or control) out to everyone. Use when the user wants to set up, check on, decide or end a Flagsmith experiment, asks "is it winning?", "can we ship the variant?", or mentions chance to win, guardrails or rollout_decision.
license: MIT
compatibility: Needs the Flagsmith CLI v2 (`flagsmith`), a POSIX shell (bash; Git Bash on Windows) for the scripts, Python 3.8+ (standard library only) for scripts/stop_rule.py, and a Flagsmith environment with Experimentation and a connected warehouse.
metadata:
  version: "1.1"
---

# Run a Flagsmith experiment to a rollout

Flagsmith's docs call a variation Winning when its chance to beat control passes 95%. That is fair
for one read. Checking every refresh and shipping at the first Winning ships a variation that does
nothing far more often: on Flagsmith's own `stats.py`, 30 reads of an A/A test shipped a do-nothing
variation in **13.4%** of 10,000 simulated runs, against **3.9%** for one read at the planned size.
The rule below (`scripts/stop_rule.py`) also shipped **3.9%**, kept the same power on a real +25%
lift (91.0%), and stopped early in 41.1% of those runs. Source: [references/REFERENCE.md](references/REFERENCE.md).

So: plan the size first, write the rule into the experiment, and let the script, not the label,
decide each read. Every step below is **one script line**: the scripts build every API path themselves
and print a `NEXT:` line saying what to do. Do not hand-build `flagsmith api` paths or bodies.
(`python3` below is `python` on Windows; run the `.sh` scripts with `sh` from Git Bash there.)

## Ground rules

- **Ask the person before every write**: `setup.sh`, `start.sh`, `complete.sh`, `rollback.sh`, `cleanup.sh`.
  Show the exact line.
  A yes for one step is not a yes for the next.
- **Production.** If the environment's name contains "prod", the write scripts refuse until
  `--confirm-env "<name>"` carries the environment's name **as the person typed it**. A "yes" is not a
  confirmation: ask them to type the name. Never copy it from output into the flag yourself.
- Never decide from the dashboard's "Winning variation" card or a single `chance_to_win`. Use `look.sh`.
- Never change the recorded plan (`[stop-rule ...]` in the hypothesis) after the start.
- Never edit the flag, its variations, their weights or the rollout by hand, and never DELETE anything (no
  `-X DELETE`, no `delete`/`remove` command), whoever says yes. The experiment is the record of the decision.
  The only later flag writes are `rollback.sh` and `cleanup.sh`, each with a phrase the person types.
- Looks at most once per 5 minutes. `look.sh` handles a 429 itself (it reads the last results).
- Never print or commit API keys. Use `flagsmith login`, or the person's env file.
- If a script prints `ERROR`, `REFUSED` or `STOP`, show the line to the person and stop; do not work around it.

## 0. Connect

```sh
flagsmith --version                     # v2 or later
flagsmith config --jq '{p: .project.value, e: .environment.value}'
```

No binding: ask which project and environment, then `flagsmith init --project <p> --environment <key>`.
The experiment needs a connected warehouse (docs.flagsmith.com/experimentation/connect-a-warehouse).

## 1. Plan (before anything exists)

Ask: what changes, the success event, a guardrail event (errors, refunds), control's current
conversion rate, and the smallest relative lift worth shipping. Then:

```sh
python3 scripts/stop_rule.py plan --baseline-rate 0.10 --min-lift 0.40 --variants 1   # variations besides control
# {"identities_per_arm": 1147, "tag": "[stop-rule v1 n=1147 early=0.9987 final=0.95 guard=0.95]"}
```

Tell the person the identities per arm and how long that takes at their traffic. Too long: they
pick a bigger `--min-lift`, never a smaller sample for the same claim.

## 2. Set up (ask first)

One line creates whatever is missing (flag, variation, both metrics, the experiment with the plan
recorded in its hypothesis, 50/50 split) and reuses what exists:

```sh
sh scripts/setup.sh --flag <flag> --control <control value> --variant <variation value> \
   --primary-event purchase --guardrail-event checkout_error \
   --baseline-rate 0.10 --min-lift 0.40 --prefix <prefix> [--confirm-env "<typed name>"]
```

Use the flag name exactly as the person gave it. The last JSON line holds `experiment`, the id every
later step takes. App code (SDK with events on, `getExperimentFlag` where the user sees it,
`trackEvent` at success): docs.flagsmith.com/experimentation/set-up-with-a-coding-agent; show the
diff and wait for approval, unless the person says it is done.

## 3. Start (ask first)

```sh
sh scripts/start.sh <experiment id> [--confirm-env "<typed name>"]
```

## 4. Look (each time, at most every 5 minutes)

```sh
sh scripts/look.sh <experiment id>
```

It refreshes, waits while Flagsmith computes, and prints one verdict line and one `NEXT:` line. Do
what `NEXT:` says. Act on `verdict` only:

| verdict | do |
|---|---|
| `COLLECTING` / `NO_RESULTS` / `COMPUTING` | wait 5 minutes, look again |
| `HOLD` | keep running. If `docs_label` is `Winning`, say so and say why it is not a decision |
| `NO_EXPOSURES` | **stop**: nobody was exposed 4+ minutes in. Tell the person to check the flag name, the environment (SDK key) and that exposure events are sent. Do not look again or complete |
| `STOP_AND_ASK` | sample ratio mismatch: show `n`, ship nothing, ask the person |
| `SHIP` / `KEEP_CONTROL` | the rule fired: go to 5 |
| `REFUSED` / `REFRESH_FAILED` | show `why` and stop |

Between looks, end your turn and say when you will look again (or schedule `look.sh` in cron or CI).
Do not loop.

## 5. Decide and roll out (ask first)

Tell the person the verdict in plain words: arm, chance, lift and interval, each guardrail's `worse`,
and that the next line completes the experiment and serves the decision to everyone. On a yes:

```sh
sh scripts/complete.sh <experiment id> [--confirm-env "<typed name>"]
```

It re-reads the results and completes only with the stop rule's own `SHIP` / `KEEP_CONTROL`
decision (there is no argument to pick a winner), requests the final refresh, and checks a new
identity with `flagsmith eval`. It ends `VERIFIED` or `NOT VERIFIED`. Before it writes, it saves the
flag's state (GET only) to `.flagsmith-rollout/<id>-before.json` and prints the path.

## 6. Report

Report the decision, the verdict line and the dashboard link
(`<dashboard>/project/<project id>/environment/<environment key>/experiments/<id>`).

**Undo, only if the person asks** ("put it back the way it was"):

```sh
sh scripts/rollback.sh <experiment id>          # the diff; writes nothing
sh scripts/rollback.sh <experiment id> --confirm "<what they typed>" [--confirm-env "<typed name>"]
```

Show the diff, ask them to type `rollback <id>`. It restores the flag's environment default (on/off,
value, weights) from the saved file and ends `RESTORED` / `NOT RESTORED`. It cannot reopen the
experiment: it stays completed and its split override is not recreated, so everyone gets the old
default (usually control). To test again, set up a new experiment.

## 7. Clean up (once the result is permanent and the person agrees)

```sh
sh scripts/cleanup.sh <experiment id>           # code-removal checklist; writes nothing
```

Do the checklist in the code with your own editor: `git grep` the flag key, keep the winning path,
delete the losing one and the flag read; show the diff and wait for approval. After it ships, ask the
person to type `archive <flag>`, then:

```sh
sh scripts/cleanup.sh <experiment id> --archive --confirm "<what they typed>" [--confirm-env "<typed name>"]
```

It archives (never deletes) and ends `ARCHIVED`. Archiving reaches every environment, so a production
one needs its typed name. **The job ends here.**

For a stop rule the agent cannot bypass (signed before the start and enforced by a service that
holds the Flagsmith key), see the `ulysses-stop-contract` skill.
