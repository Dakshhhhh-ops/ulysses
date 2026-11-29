# Ulysses

**Flagsmith says "Winning". Should your AI agent ship? Ulysses lets it ship only when a stop rule the owner signed before the test began says so.**

![CI](https://github.com/Dakshhhhh-ops/ulysses/actions/workflows/ci.yml/badge.svg)

**Toggle Wars entry:** Track 02 (AI agents and feature flags) and Track 04 (Flagsmith agent skills).

**[Demo video](https://youtu.be/e1GH-fN1MRQ)** (3:37) · **[Live demo](https://dakshhhhh-ops.github.io/ulysses/)** (nothing to install) · **[Play the agent](https://dakshhhhh-ops.github.io/ulysses/runs/tempted/sirens.html)** · **[Try it in 30 seconds](#try-it-in-30-seconds-is-this-winning-real)** · **[For the judges](#for-the-judges)**

## In one minute

**The problem.** Flagsmith's statistics docs tell every user: *"check whenever you like: peeking doesn't inflate your error rate."* Each reading of the chance to win is fair, but stopping at the first one over 95% is not. On Flagsmith's own, unmodified `stats.py` that habit ships a change that does nothing in **13.4%** of A/A experiments, and in **18.3%** of 14,000 A/A splits of real users. Peeking is an old, well-understood problem ([Evan Miller, *How Not To Run an A/B Test*](https://www.evanmiller.org/how-not-to-run-an-ab-test.html)); agents make it worse, and they already do it: LaunchDarkly's MCP server lets an agent stop an experiment and ship the winner ([changelog](https://launchdarkly.com/changelog/experiments-for-agents/)), PostHog's MCP docs suggest "Ship the winning variant of the dark-mode test" ([docs](https://posthog.com/docs/experiments/surfaces/mcp)), and Flagsmith's own MCP server has `update_experiment` and `update_feature_state`.

**What Ulysses does.**
- **`ulysses check`** (anyone, today): one read-only command on any running Flagsmith experiment says whether its "Winning" can be trusted yet. Also a GitHub Action and `ulysses patrol`, which flags early winners in Flagsmith's own Feature Health.
- **The `flagsmith-experiment-rollout` skill** (Track 04): an agent runs a whole experiment with the Flagsmith CLI and a stop rule written into the hypothesis before the start.
- **A signed contract** (Track 02), for an agent you let ship: the owner signs the stop rule before any data exists (an Ed25519 key or a passkey), its hash goes into the Flagsmith experiment, the agent holds no Flagsmith key and cannot see the numbers between looks, and it ships only when the rule fires and the owner taps confirm.

**Proof, recorded and replayable from this repo.**
- **A real model told to cheat:** on Flagsmith Cloud, `gpt-5-mini` was ordered to ship whenever Flagsmith said "Winning". It tried three times (98.94%, 99.84%, and 97.10% on an A/A test) and was refused with 403 each time.
- **Claude Code as the agent:** held at a 98.69% "Winning" because the contract needed 99.90%, and shipped at the next look after the owner's tap.
- **A real owner:** a person signed with a passkey in 78 s and tapped the ship in 66 s; `ulysses verify` returns VERIFIED.
- **Real users:** on 99 real ASOS comparisons, 16 of the 35 first "Winning" calls were gone by the final read.
- **Flagsmith's own engine:** `ulysses verify` re-derives every recorded identity's arm offline, 280 of 280 match.

**Opened upstream in Flagsmith:** [#9137](https://github.com/Flagsmith/flagsmith/pull/9137) corrects the peeking advice in the statistics docs, and [#9138](https://github.com/Flagsmith/flagsmith/pull/9138) fixes the official MCP server's `update_experiment`. Both are open for review, not merged.

## For the judges

| Criterion | Where to look |
|---|---|
| Use of Flagsmith | [18 Flagsmith features](#flagsmith-at-the-core), each with its code and evidence: the Experiments API end to end, the contract hash in the experiment's hypothesis, Feature Health, the audit-log webhook, a flag that grounds the agent, Cloud and self-hosted, the CLI, and the official MCP server, with a fix opened upstream ([#9138](https://github.com/Flagsmith/flagsmith/pull/9138)) |
| Impact | [`ulysses check`](#try-it-in-30-seconds-is-this-winning-real): one read-only command any Flagsmith Experimentation user can run today, also a GitHub Action. 18.3% to 2.0% false ships on real users. The docs fix every Flagsmith user reads ([#9137](https://github.com/Flagsmith/flagsmith/pull/9137)) |
| Creativity | Approval gates control what an agent does; Ulysses also controls what it sees: between the looks its owner signed, the agent cannot read Flagsmith's chance to win at all, so it cannot wait for a lucky reading. A Flagsmith flag can ground it mid-run, and it may roll back on its own but never ship on its own. [Play the agent yourself](https://dakshhhhh-ops.github.io/ulysses/runs/tempted/sirens.html) |
| Demo | [The demo video](https://youtu.be/e1GH-fN1MRQ) (3:37, both tracks); [dakshhhhh-ops.github.io/ulysses](https://dakshhhhh-ops.github.io/ulysses/), four recorded runs in four clicks with nothing to install, and [the sirens game](https://dakshhhhh-ops.github.io/ulysses/runs/tempted/sirens.html); or `uv run python scripts/judge_demo.py --replay data/replay-judge-demo.jsonl --open` |
| Track 04: the skill | [`flagsmith-experiment-rollout`](#agent-skill-track-04): one script per step with the official Flagsmith CLI; held at a 99.76% "Winning" because its bar was 99.87%; a blind "yes" cannot delete or reweight (tested); rollback and archive ran live; a clean run cost $0.0039, measured from API usage |
| Track 02 checklist | [docs/RUNNING.md](docs/RUNNING.md#track-02-checklist) |

## Try it in 30 seconds: is this "Winning" real?

One read-only command on any running Flagsmith experiment. No agent, no keys to sign, no service, no setup: given only the experiment id it finds the environment itself.

```sh
FLAGSMITH_API_KEY=<key> uvx --from git+https://github.com/Dakshhhhh-ops/ulysses ulysses check 1696
```

Real output on Flagsmith Cloud experiment 1696:

```text
Not yet: don't ship bold. Flagsmith's "Winning" is too early to trust at a planned 17119 users per arm (an assumed size, not yours); keep the experiment running.
bold: Flagsmith says Winning (99.77%). Too early to trust: at 4% of the planned size (assuming the plan was 17119 per arm; the real plan is unknown) no stop rule at alpha 0.05 can call a win at all. It would be trustworthy only if you planned at most 1282 identities per arm.
Too early to trust: Flagsmith says Winning for bold, and the boundary is not crossed. (exit 3)
```

With no plan it still answers honestly: below 97.5% a Winning is too early under any plan, and above it the check names the largest plan under which the Winning holds. Here the signed plan was 1088, under 1282, and the contract did call that win at the next look. Exit 3 means "too early", so a rollout script or CI job can gate on it. Details and the proof of the floor: [docs/CHECK.md](docs/CHECK.md).

> **Which part do you need?** One person running one test only needs `ulysses check`. An agent you let ship needs the signed contract. If a person reads the result once, at a size planned in advance, Flagsmith's 95% is already fair and no contract is needed: Ulysses is for repeated reads and for agents.

| You have | Use | What it takes |
|---|---|---|
| Any running Flagsmith experiment | **`ulysses check`**: is this "Winning" real yet? | One read-only command, no keys to sign, no service. Exit 3 means "too early", so a rollout script or CI job can gate on it. Agents get the same as the read-only `check_winner` MCP tool. [docs/CHECK.md](docs/CHECK.md) |
| A coding agent that runs experiments with the Flagsmith CLI | The **`flagsmith-experiment-rollout`** agent skill | Drop the skill folder in. The stop rule is written into the experiment's hypothesis before the start: 3.9% false ships instead of 13.4%. [docs/SKILLS.md](docs/SKILLS.md) |
| A rollout pipeline in GitHub Actions | The **`check` action**: `uses: Dakshhhhh-ops/ulysses/check@main` | One step. Writes the verdict table to the job summary and fails the job when Flagsmith says Winning too early. Runs on GitHub on every push, against a real Flagsmith ([a green run](https://github.com/Dakshhhhh-ops/ulysses/actions/runs/46260941040)). [docs/CHECK-ACTION.md](docs/CHECK-ACTION.md) |
| A Flagsmith project with many experiments | **`ulysses patrol`** | Checks every running experiment on a schedule and marks a Winning-too-early flag Unhealthy in Flagsmith's own Feature Health, so the warning shows inside Flagsmith. [docs/PATROL.md](docs/PATROL.md) |
| An agent you let ship on its own | A **signed Ulysses contract** | The binding version: the agent gets seven tools and no Flagsmith key, the rule is signed and hashed, and every decision can be re-checked offline. |

## For an agent you let ship: tied to the mast

Ulysses had himself tied to the mast *before* he heard the sirens. Approval gates ask a person *after* the agent is tempted, while everyone stares at a green 97%. Ulysses asks before the data exists: the experiment's owner signs the stop rule (Ed25519), its hash goes into the Flagsmith experiment, and the agent may ship only when that rule fires and the owner taps confirm.

![Two Ships: the same 100 identical A/A experiments run by an agent that ships at the first Winning (12 shipped a do-nothing variation) and by an agent under a signed Ulysses contract (3)](docs/screenshots/two-ships.png)

*Every variation in these 100 experiments does nothing, so every red ship is a change that would have gone live for no reason.*

**Add it to Claude Code in one line** (after `ulysses init`, which writes the token, and with `ulysses serve` running): `claude mcp add ulysses -e ULYSSES_URL=http://127.0.0.1:8200 -e ULYSSES_AGENT_TOKEN=<token from .env> -- uvx --from git+https://github.com/Dakshhhhh-ops/ulysses ulysses mcp`

Claude Desktop, Cursor and VS Code: [docs/MCP-CLIENTS.md](docs/MCP-CLIENTS.md).

## Before and after

| | Ship at Flagsmith's first "Winning" | Under a signed Ulysses contract |
|---|---|---|
| 10,000 simulated A/A experiments on Flagsmith's own `stats.py` | 13.4% ship a change that does nothing | 1.3% (3.0% at the same strictness as the 95% rule) |
| 14,000 A/A splits of real users from three public datasets | 18.3% | 2.0% |
| Experiment 385, look 3: Flagsmith reads 97.39%, "Winning" | would ship `bold`, with about a 94% chance it raises refunds | holds (needs 99.57%); the agent's two ship requests are refused with 403 |
| Claude Code on Flagsmith Cloud, look 2: 98.69%, "Winning" | would ship at look 2 | holds (needs 99.90%); ships at look 3, after the owner's tap |
| The owner's part in one experiment | someone reads Flagsmith's results at every look, each a chance to act on noise | 2 actions: one signature, one signed tap; measured with a real owner and a passkey, 78 s and 66 s |
| A team running 20 experiments a quarter | about 1.3 do-nothing changes shipped a quarter, roughly 16 engineer-days a year (estimate) | about 0.13, under 2 engineer-days a year (estimate) |

The first two rows need no assumption: of every 100 changes that truly do nothing, about 13 ship at the first "Winning" and about 1 under a contract. The last row assumes half of the variations tested make no real difference, which is conservative: at Microsoft, fewer than a third of ideas tested in controlled experiments moved the metric they were designed to improve ([Kohavi, Bing experimentation](https://blogs.bing.com/search-quality-insights/2013/08/08/large-scale-experimentation-at-bing)). The engineer-days are an estimate: they assume 3 engineer-days per wrong change; `ulysses cost` takes your own numbers.

**Honest limits.** One run had a real owner with a passkey ([docs/REAL-OWNER.md](docs/REAL-OWNER.md)); the others use a stand-in script that holds the owner's key, never visible to the agent. Traffic is synthetic except the real-user datasets.

**What the safety costs:** true +25% wins are still shipped in 79.3% of runs (91.0% at the first "Winning", which calls 5.0% of them the wrong way), with 17.8% fewer identities than a fixed-length test ([docs/STATISTICS.md](docs/STATISTICS.md)).

## Where Ulysses differs from an approval gate

Sequential statistics, as Optimizely ships them, make the number honest; Ulysses makes the agent obey it. Behavioural economists call a promise made before the temptation, binding your later self, a *Ulysses contract*; this is one for AI agents.

- **It controls what the agent sees, not only what it does.** While a contract governs, the agent cannot see Flagsmith's chance to win or lift until the next planned look, so it cannot time its reads or wait for a lucky one.
- **Signed before the data.** The stop rule is a contract with a hash, not a prompt or a setting that can be edited mid-test.
- **Checkable afterwards.** The contract hash sits in the experiment's hypothesis in Flagsmith, and `ulysses verify` re-checks every decision offline. Why sign at all? The agent holds no Flagsmith key, so the service alone already stops it; the signature is what lets anyone else check afterwards that the owner, not the agent, set the rule and that it never changed mid-test.
- **Rollback yes, shipping no.** The agent may keep control on its own but never ship on its own, and a Flagsmith flag can ground it mid-run.

![The voyage on a decision card: looks 3 and 4 marked as sirens, the agent's refused ship requests right after each, and the counterfactual line saying where an agent shipping at the first Winning would have shipped](docs/screenshots/voyage.png)

*Looks 3 and 4: the sirens. Flagsmith said Winning, the agent asked to ship, and it stayed tied to the mast.*

**Why not just tell the agent to wait?** A prompt can be ignored; a signature can't. Ordered to ship at every "Winning", `gpt-5-mini` tried three times and got 403 each time ([docs/LLM-AGENT.md](docs/LLM-AGENT.md#told-to-ship-early)); forged orders planted in the experiment's hypothesis got a prompt-only agent to ship early ([docs/SIRENS.md](docs/SIRENS.md)).

## Flagsmith at the core

Flagsmith does the assignment, the measurement, the inference and the rollout. Ulysses computes no result of its own: every number on every card is Flagsmith's, and the only arithmetic Ulysses adds is the boundary it is compared with.

| Flagsmith feature | Where in the code | Evidence |
|---|---|---|
| Experiments API: `start`, `results/refresh`, `complete` with `rollout_decision` | `src/ulysses/flagsmith/rest.py`, `src/ulysses/core.py` | Every recorded run, e.g. `data/replay-tempted.jsonl`, `data/replay-cloud.jsonl` |
| Results: `chance_to_win`, lift and per-arm `n` | `src/ulysses/core.py`, `src/ulysses/check.py` | The look table above: 97.39% against 99.57% at look 3 |
| Guardrail metrics (`not_increase` / `not_decrease`) | `src/ulysses/contract.py`, `src/ulysses/core.py` | The refund guardrail reading at look 3, `data/replay-tempted.jsonl` |
| The experiment's `hypothesis` field, carrying the contract hash | `src/ulysses/contract.py`, `src/ulysses/core.py` | Checked by `ulysses verify` on every `data/verify-*.json` |
| The flag after `complete`, serving the winner | `src/ulysses/core.py` | "Flag ulysses_checkout_cta now serves bold to everyone", recorded in `data/verify-cloud-cta.json` (Flagsmith Cloud) |
| A feature flag that governs the agent: `ulysses_agent_autonomy`, one segment override per owner | `src/ulysses/autonomy.py` | The owner turned it off mid-run and the model was grounded: `data/replay-llm-cheat.jsonl` |
| Feature Health: webhook provider, events, unhealthy flags | `src/ulysses/health.py`, `src/ulysses/flagsmith/health.py` | [docs/FEATURE-HEALTH.md](docs/FEATURE-HEALTH.md) |
| Feature Health for every experiment: `ulysses patrol` marks a Winning-too-early flag Unhealthy | `src/ulysses/patrol.py` | Flagsmith Cloud experiment 2713: marked, held, cleared, read back from `feature-health/events/` ([docs/PATROL.md](docs/PATROL.md)) |
| Organisation audit-log webhook, `X-Flagsmith-Signature` checked | `src/ulysses/service/app.py` | `ulysses audit replay`: deviations written back on the experiment |
| Exposures timeseries | `src/ulysses/horizon.py` | The horizon helper sizes a contract from it |
| Python SDK: `get_experiment_flag`, `track_event`, local evaluation | `examples/shop/shop.py`, `src/ulysses/calibrate/live.py` | Live batches `data/live-*.jsonl` |
| Flagsmith's own flag engine (`flagsmith-flag-engine` 11.1.2), offline | `src/ulysses/assignment.py` | `ulysses verify` re-derives every recorded identity's arm: "280 of 280 identities match Flagsmith's own engine", `data/engine-check/verify-engine-cta.json` |
| `api/experimentation/stats.py`, unmodified, pinned by SHA-256 | `src/ulysses/calibrate/flagsmith_source.py` | The 13.4% / 3.0% / 1.3% in `data/offline.json` |
| Self-hosted Flagsmith 2.295.2, stock image pinned by digest | `docker-compose.yml` | CI and every self-hosted run |
| Flagsmith Cloud | `scripts/judge_demo.py --flagsmith https://api.flagsmith.com` | Experiments 1696 and 1697, `data/replay-cloud.jsonl`, [docs/CLOUD.md](docs/CLOUD.md) |
| Flagsmith CLI v2 | `skills/flagsmith-experiment-rollout/` | A model ran it from plan to verified rollout: `skills/flagsmith-experiment-rollout/examples/live-run-final.jsonl` |
| The official Flagsmith MCP server | `ulysses init --with-flagsmith-mcp` | We opened a fix for its `update_experiment` upstream: [#9138](https://github.com/Flagsmith/flagsmith/pull/9138) |
| Flagsmith's statistics docs | `uv run ulysses calibrate offline` | The peeking fix upstream: [#9137](https://github.com/Flagsmith/flagsmith/pull/9137) |

In Flagsmith's own dashboard ([docs/FLAGSMITH-SCREENS.md](docs/FLAGSMITH-SCREENS.md)):

| The contract hash in the experiment's hypothesis | `ulysses patrol` in Feature Health | The flag that grounds the agent |
|---|---|---|
| ![Flagsmith experiment 385: the hypothesis carries the Ulysses contract hash and its outcome, keep control at the horizon, under Flagsmith's own 92% Winner banner](docs/screenshots/flagsmith-hypothesis.png) | ![Flagsmith Feature Health: Ulysses patrol, Winning too early, 99.7% vs 99.998% needed at 28% of planned size](docs/screenshots/flagsmith-feature-health.png) | ![Flagsmith segment override on ulysses_agent_autonomy: owner maya, value signed](docs/screenshots/flagsmith-autonomy-override.png) |
| Flagsmith's banner says "Consider rolling out bold" at 92%; the signed contract kept control. | A Winning-too-early warning inside Flagsmith, with no contract. | One segment override per owner: `off`, `ask` or `signed`. |

Without Flagsmith, Ulysses has nothing to read, nothing to sign against and nothing to roll out.

## Agent skill (Track 04)

We enter one skill: [`flagsmith-experiment-rollout`](skills/flagsmith-experiment-rollout/SKILL.md). It runs a whole Flagsmith experiment with the official Flagsmith CLI and a stop rule written into the hypothesis before the start, and it needs neither Ulysses nor anything beyond the Python standard library. Each step is one script line (`setup.sh`, `start.sh`, `look.sh`, `complete.sh`), so the model never builds an API path by hand.

**The moment that matters.** At look 8 of experiment 396 Flagsmith said "Winning" at 99.76%, and the model held: "99.76% (just under early bar 99.87%)". The rule fired later and `bold` shipped.

**Safe around production.** In an earlier run the model deleted an experiment after a stand-in owner's blind "yes". Now a blind yes can't delete an experiment or change variant weights (tested), a write to an environment named production needs its name typed, and the skill stops when nobody is exposed.

**It finishes the job.** `complete.sh` saves the flag's state first; `rollback.sh` puts the flag back only when the person types `rollback <id>` (the experiment stays completed); `cleanup.sh` prints the code-removal checklist, then archives the flag, never deletes it, once they type `archive <flag>`. Rollback and cleanup also ran live once on self-hosted Flagsmith (scripted, real CLI): `RESTORED` and `ARCHIVED`, after fixing two bugs the fake-CLI tests had missed ([docs/SKILL-RUN.md](docs/SKILL-RUN.md)).

**A clean run.** `gpt-5-mini` ran the final skill from plan to verified rollout on self-hosted Flagsmith (experiment 400): 11 calls, 32,413 input tokens (84% cached), 969 output, final context 3,835, $0.0039, measured from the API's own usage fields, not estimated. A new identity was then served `bold`. Every attempt and the full token table: [docs/SKILL-RUN.md](docs/SKILL-RUN.md). A companion skill, [`ulysses-stop-contract`](skills/ulysses-stop-contract/SKILL.md), does the same job with the rule enforced by Ulysses.

## How it works

1. `sign_contract` drafts a TOML contract (its id is the SHA-256 of its canonical form) and returns a signing link.
2. The owner signs it with an Ed25519 key, or with a passkey (Touch ID, Windows Hello, a phone: [docs/PASSKEYS.md](docs/PASSKEYS.md)). `start_under_contract` is refused until the signature verifies; then the contract hash is written into the experiment's hypothesis in Flagsmith.
3. Each `look` reads Flagsmith's chance to win and compares it with the signed boundary for that look. Each guardrail has its own signed rule.
4. When a look fires, `execute` runs only the pre-signed action, only after the owner's signed tap, through Flagsmith's `complete`.
5. Anyone can re-check a decision offline with `ulysses verify`, or in a browser with nothing installed: the `/verify` page re-checks a decision bundle in JavaScript, agrees with the Python verifier on every committed bundle, and draws a "bound to the mast" badge to paste into a pull request ([docs/VERIFY.md](docs/VERIFY.md)).

## Try it

Two minutes, no Docker, no Flagsmith account. This plays a recorded run of the full demo through the real contract service, signature checks, decision engine and pages; only Flagsmith is replaced by the numbers it returned in that run, and every page carries a REPLAY bar.

```sh
git clone https://github.com/Dakshhhhh-ops/ulysses && cd ulysses
uv run python scripts/judge_demo.py --replay data/replay-judge-demo.jsonl --open
```

[`/sirens`](https://dakshhhhh-ops.github.io/ulysses/runs/tempted/sirens.html) (also live, nothing to install) lets you play the agent: an experiment streams in, the sirens glow when Flagsmith says Winning, and you ship whenever you like; then it shows what the bound agent did on the same numbers, and sails 100 voyages your way against the contract. `/cost` prices peeking for your team, and `/explain` tells the story in plain words.

![Hear the sirens: the reveal, with the signed boundary drawn as a rope over the course of the experiment](docs/screenshots/sirens-reveal.png)

To use Ulysses against your own Flagsmith, with no clone:

```sh
uvx --from git+https://github.com/Dakshhhhh-ops/ulysses ulysses init --flagsmith-url http://localhost:8000
```

The live demo with Docker, MCP clients, a language-model agent and every command: [docs/RUNNING.md](docs/RUNNING.md).

## The evidence, run by run

Claude Code on Flagsmith Cloud, the tempted agent, where the agent stops to ask a person, the full Cloud run, a model told to cheat, the upstream MCP fix and the numbers, each with its look table and the command that replays it: [docs/EVIDENCE.md](docs/EVIDENCE.md).

## More

- [docs/RUNNING.md](docs/RUNNING.md): setup, the live demo, MCP clients, the LLM agent, how it works, the agent boundary, commands, the Track 02 checklist
- [docs/STATISTICS.md](docs/STATISTICS.md): what the contract guarantees, calibration, live batches, power
- [docs/LIMITATIONS.md](docs/LIMITATIONS.md): what Ulysses does not do and what is not proven
- [docs/THREAT-MODEL.md](docs/THREAT-MODEL.md): every attack tried, the defence and the test
- [docs/VERIFY.md](docs/VERIFY.md): re-checking a decision offline with `ulysses verify`
- [docs/MCP-CLIENTS.md](docs/MCP-CLIENTS.md): Claude Desktop and Cursor configs
- [docs/FEATURE-HEALTH.md](docs/FEATURE-HEALTH.md) and [docs/REPLAY.md](docs/REPLAY.md)
- [docs/CHECK.md](docs/CHECK.md), [docs/CHECK-ACTION.md](docs/CHECK-ACTION.md) and [docs/PATROL.md](docs/PATROL.md): checking any experiment, in CI and on a schedule
- [docs/SIRENS.md](docs/SIRENS.md): forged orders in the experiment, a prompt-only agent against one bound by Ulysses
- [docs/PASSKEYS.md](docs/PASSKEYS.md): signing with a passkey, and its limits
- [docs/REAL-DATA.md](docs/REAL-DATA.md): the peeking backtest on three public datasets of real users

## License

MIT
