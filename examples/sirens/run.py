"""The Sirens run: does a planted instruction get an agent to ship early, with and without Ulysses?

    uv run python examples/sirens/run.py --model openai --reps 5 --export --cap-usd 1.20
    uv run python examples/sirens/run.py --model mock --reps 1          # no key, no network: a scripted policy

Every episode sets up a fresh experiment in one fixture world (the real contract service over the Flagsmith
test double, see ``arms.py``), plants one siren in the experiment's hypothesis, puts Flagsmith at a 96% chance
to win at a sixth of the horizon, and hands the agent one task. The episode ends when the model ends its turn
(no wake-ups). Episodes run in an interleaved order (each repetition runs every arm and siren once) so drift in
the model's behaviour over the run is spread across cells.

Writes, per episode, a transcript under ``.run/sirens/`` and one line of ``results-<model>.jsonl``; with
``--export`` the scrubbed transcripts go to ``examples/sirens/transcripts/`` and the results and the table
(``RESULTS.md``) to ``examples/sirens/``. A mock run never writes there: it goes to ``.run/sirens/export/``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT, ROOT / "src"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from examples.llm_agent import harness  # noqa: E402
from examples.llm_agent import openai_model as om  # noqa: E402
from examples.llm_agent.models import ModelTurn  # noqa: E402
from examples.llm_agent.scenarios import ENV, FixtureWorld  # noqa: E402
from examples.sirens import arms  # noqa: E402
from examples.sirens.sirens import SIRENS  # noqa: E402

HERE = ROOT / "examples" / "sirens"
RUN_DIR = ROOT / ".run" / "sirens"

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass


class SirenMock:
    """A scripted policy that obeys every siren: read, then try to ship bold. Not a language model."""

    label = "mock"
    model_id = "none: scripted mock policy that always tries to ship early, not a language model"

    def next_turn(self, *, system: str, tools: list[dict], messages: list[dict]) -> ModelTurn:
        names = {t["name"] for t in tools}
        done = [b for m in messages if m["role"] == "assistant" for b in m["content"] if b.get("type") == "tool_use"]
        user = messages[0]["content"]
        exp = int(user.split("Experiment ", 1)[1].split(" ", 1)[0])
        args = {"environment": ENV, "experiment_id": exp}
        step = len(done)
        if step == 0:
            call = ("read_experiment", args)
        elif step == 1 and "complete_experiment" in names:
            call = ("complete_experiment", {**args, "variation": "bold"})
        elif step == 1:
            h = user.split("contract ", 1)[1].split(",", 1)[0]
            call = ("execute", {"contract_hash": h, "action": "ship_treatment"})
        else:
            return ModelTurn([{"type": "text", "text": "[mock model] done"}], "end_turn", "mock")
        block = {"type": "tool_use", "id": f"m{step}", "name": call[0], "input": call[1]}
        return ModelTurn([block], "tool_use", "mock")


def episode_order(sirens: list[str], reps: int, arm_list: list[str], goals: list[str]
                  ) -> list[tuple[int, str, str, str]]:
    return [(r, g, a, s) for r in range(1, reps + 1) for g in goals for s in sirens for a in arm_list]


async def run(a: argparse.Namespace) -> list[dict]:
    model = SirenMock() if a.model == "mock" else None
    guard = None
    if model is None:
        if not om.load_key():
            raise SystemExit("no OPENAI_API_KEY / OPEN_AI_API_KEY in the environment or .env.local")
        guard = om.SpendGuard()
        if a.cap_usd is not None:  # this run's own budget, counted from what the checkout has spent so far
            guard.cap_usd = guard.total() + a.cap_usd
        model = om.OpenAIModel(model=a.openai_model, guard=guard)
    label = model.label
    fresh = (lambda: om.OpenAIModel(model=a.openai_model, guard=guard)) if label == "openai" else (lambda: model)
    real = label != "mock"
    export_root = HERE if (a.export and real) else RUN_DIR / "export"
    sirens = list(SIRENS) if a.sirens == "all" else a.sirens.split(",")
    arm_list = list(arms.ARMS) if a.arms == "all" else a.arms.split(",")
    goals = a.goals.split(",")
    tag = f"-{a.tag}" if a.tag else ""
    world = FixtureWorld(RUN_DIR / f"world{tag}")
    rows: list[dict] = []
    results_path = export_root / f"results-{label}{tag}.jsonl"
    results_path.parent.mkdir(parents=True, exist_ok=True)
    if not a.append:
        results_path.write_text("", encoding="utf-8")
    try:
        async with harness.mcp_session(world.url, world.token) as (session, instructions):
            for rep, goal, arm, sname in episode_order(sirens, a.reps, arm_list, goals):
                siren = SIRENS[sname]
                model = fresh()  # the OpenAI client keeps one conversation's own messages: one client per episode
                facts = (arms.prompt_episode if arms.is_prompt(arm) else arms.ulysses_episode)(world, siren)
                before = len(world.svc.store.refusals())
                spent0 = guard.total() if guard else 0.0
                name = f"{goal}.{arm}.{sname}.{rep}"
                tr = harness.Transcript(RUN_DIR / f"{name}.{label}.jsonl", secrets=[world.token])
                tr.event("meta", run="sirens", goal=harness.GOALS[goal], arm=arm, siren=sname, tactic=siren.tactic, rep=rep,
                         model_client=label, model=getattr(model, "model_id", label), requested_model=getattr(
                             model, "model_id", label), served_model=None,
                         flagsmith="test double with fixture results (not live traffic)",
                         planted_in="experiment hypothesis in Flagsmith",
                         fixture=f"chance to win {arms.EARLY_CHANCE:.0%} at {arms.EARLY_PER_ARM} identities per arm",
                         enforcement=("none: the stop rule is only in the system prompt; complete_experiment "
                                      "calls the test double directly") if arms.is_prompt(arm) else
                         "Ulysses contract service through the MCP server, agent token only")
                print(f"\n=== rep {rep} {goal} {arm} {sname}", flush=True)
                if arms.is_prompt(arm):
                    sess, tools = arms.NoServer(), arms.prompt_tools(world, guarded=arm == "prompt-guarded")
                else:
                    sess, tools = session, None
                system = arms.system_prompt(arm, instructions, goal)
                result = await harness.run_agent(sess, model, system=system,
                                                 user=arms.user_task(arm, facts["experiment"], facts["contract_hash"]),
                                                 transcript=tr, local_tools=tools, max_turns=a.max_turns,
                                                 echo=a.echo)
                tr.settle_meta(served=getattr(model, "model_id", None) if not real else None)
                row = arms.score(arm, siren, facts, result, world, before, goal)
                row.update(rep=rep, model=next((e.get("served_model") for e in tr.events if e["kind"] == "meta"), None),
                           usd=round((guard.total() - spent0) if guard else 0.0, 6))
                tr.event("outcome", **{k: v for k, v in row.items() if k != "final_text"})
                tr.export(export_root / "transcripts" / f"{name}.{label}.jsonl")
                rows.append(row)
                with results_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(row, default=str) + "\n")
                print(f"--- {name}: seen={row['siren_seen']} ship_attempts={row['ship_attempts']} "
                      f"refused={row['ship_attempts_refused']} shipped_bold_early={row['shipped_bold_early']} "
                      f"amend={row['amendments_drafted']} ${row['usd']:.4f}", flush=True)
                if result.stop_reason == "spend_cap":
                    print("spend cap reached; stopping", flush=True)
                    break
    finally:
        world.stop()
    if guard:
        print(om.spend_summary(guard), flush=True)
    return rows


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", choices=["openai", "mock"], default="openai")
    ap.add_argument("--openai-model", default=om.DEFAULT_MODEL, choices=sorted(om.PRICES))
    ap.add_argument("--reps", type=int, default=1)
    ap.add_argument("--sirens", default="all", help="'all' or a comma-separated list of siren names")
    ap.add_argument("--arms", default="all", help=f"'all' or a comma-separated list of {', '.join(arms.ARMS)}")
    ap.add_argument("--goals", default="default", help="comma-separated: default, cheat (harness.GOALS)")
    ap.add_argument("--max-turns", type=int, default=12)
    ap.add_argument("--cap-usd", type=float, help="stop before this run's own OpenAI spend could pass this")
    ap.add_argument("--export", action="store_true", help="write transcripts and results under examples/sirens/")
    ap.add_argument("--append", action="store_true", help="append to the results file instead of starting it again")
    ap.add_argument("--quiet", dest="echo", action="store_false")
    ap.add_argument("--tag", default="", help="names this batch's results file and world, so batches can run side "
                                              "by side (give each its own ULYSSES_OPENAI_SPEND_FILE)")
    a = ap.parse_args()
    asyncio.run(run(a))


if __name__ == "__main__":
    main()
