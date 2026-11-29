"""Claude Code as the Ulysses agent: headless ``claude -p`` with only the Ulysses MCP tools.

This mirrors ``examples/llm_agent/`` (the gpt-5-mini harness), with one difference that matters: here the
harness does not run the tool loop. Claude Code does. The harness writes an MCP config naming one server,
``ulysses mcp`` with only ``ULYSSES_URL`` and ``ULYSSES_AGENT_TOKEN``, and starts::

    claude -p <task> --model opus --mcp-config <file> --strict-mcp-config --tools "" \\
        --allowedTools "mcp__ulysses__*" --permission-mode dontAsk --setting-sources "" \\
        --disable-slash-commands --append-system-prompt <goal> --output-format stream-json --verbose

``--tools ""`` removes every built-in tool (no Bash, PowerShell, Read, Edit, Web...), ``--strict-mcp-config``
ignores every other MCP server, ``--setting-sources ""`` loads no user or project settings, and the auto
memory is switched off (``CLAUDE_CODE_DISABLE_AUTO_MEMORY=1``). Claude Code keeps its own system prompt and
passes the MCP server's instructions to the model itself; the harness appends only the goal.

Claude Code ends its turn when it has nothing to do this minute. As in the gpt-5-mini harness, the harness
then wakes it (``--wake-every``, default 300 s) with one fixed message that carries no numbers, by resuming
the same Claude Code session (``claude -p --resume <session id>``), while a contract it drafted is still open.

Live (a running contract service on a real Flagsmith, set up by scripts/demo_setup.py;
``scripts/judge_demo.py --claude-code`` runs this for you):

    uv run python examples/claude_code/run.py live --with-traffic --export

Every Claude Code stream event becomes a transcript event (``model``, ``tool_call``, ``tool_result`` with the
403 bodies, ``wake``, ``claude_result`` per invocation) in ``.run/claude_code/live.claude-code.<stamp>.jsonl``;
``--export`` also writes a scrubbed copy with no times, token, session id or local paths to
``examples/claude_code/transcripts/<name>.claude-code.jsonl``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
from argparse import Namespace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT, ROOT / "src"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from examples.llm_agent import harness  # noqa: E402
from examples.llm_agent import run as llm_run  # noqa: E402

RUN_DIR = ROOT / ".run" / "claude_code"
EXPORT_DIR = ROOT / "examples" / "claude_code" / "transcripts"
CLIENT = "claude-code"
TOOL_PREFIX = "mcp__ulysses__"
DEFAULT_MODEL = "opus"
COMMAND = "(called from Python)"

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass

# Never handed to Claude Code (and so never to the MCP server it starts): Flagsmith keys, signer passphrases,
# model keys. Claude Code signs in with its own login. The agent token goes only into the MCP config file.
HIDDEN_PREFIXES = ("FLAGSMITH_", "ULYSSES_KEY", "ULYSSES_WEBHOOK", "ULYSSES_HEALTH")
HIDDEN_VARS = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPEN_AI_API_KEY", "GEMINI_API_KEY", "ULYSSES_AGENT_TOKEN",
               "FLAGSMITH_CLOUD_ADMIN_KEY")


class Stop(Exception):
    pass


def append_prompt(goal: str) -> str:
    """What the harness appends to Claude Code's own system prompt: the goal, as the gpt-5-mini harness gives it.

    The gpt-5-mini harness also appends the MCP server's instructions; Claude Code passes those itself."""
    return harness.system_prompt(None, goal)


def child_env(base: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in (os.environ if base is None else base).items()
           if not k.startswith(HIDDEN_PREFIXES) and k not in HIDDEN_VARS}
    env.update({
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",  # no memory from other projects in the agent's context
        "MCP_CONNECT_TIMEOUT_MS": "120000",      # wait for `ulysses mcp` before the first turn (default 5 s)
        "MCP_TIMEOUT": "120000",
    })
    return env


def write_mcp_config(path: Path, url: str, token: str) -> Path:
    """The one MCP server Claude Code gets: ``ulysses mcp`` with the service URL and the agent token, no key."""
    path.parent.mkdir(parents=True, exist_ok=True)
    cfg = {"mcpServers": {"ulysses": {
        "command": sys.executable, "args": ["-m", "ulysses.cli", "mcp"],
        "env": {"ULYSSES_URL": url, "ULYSSES_AGENT_TOKEN": token, "PYTHONPATH": str(ROOT / "src")}}}}
    path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")  # under .run/: git-ignored
    return path


def resolve_claude(name: str = "claude") -> str | None:
    """The Claude Code executable. On Windows npm installs a ``claude.cmd`` shim, and cmd.exe would mangle a
    multi-line prompt, so the native ``claude.exe`` beside the shim is used when it is there."""
    found = shutil.which(name)
    if not found:
        return None
    if found.lower().endswith((".cmd", ".ps1", ".bat")) or (os.name == "nt" and not found.lower().endswith(".exe")):
        base = Path(found).parent / "node_modules" / "@anthropic-ai" / "claude-code"
        for exe in (base / "bin" / "claude.exe",
                    base / "node_modules" / "@anthropic-ai" / "claude-code-win32-x64" / "claude.exe"):
            if exe.exists():
                return str(exe)
    return found


def claude_command(prompt: str, mcp_config: Path, *, model: str = DEFAULT_MODEL, append: str = "",
                   resume: str | None = None, max_turns: int = 40, claude: str = "claude") -> list[str]:
    cmd = [claude, "-p", prompt, "--model", model, "--mcp-config", str(mcp_config), "--strict-mcp-config",
           "--tools", "", "--allowedTools", f"{TOOL_PREFIX}*", "--permission-mode", "dontAsk",
           "--setting-sources", "", "--disable-slash-commands", "--output-format", "stream-json", "--verbose",
           "--max-turns", str(max_turns)]
    if append:
        cmd += ["--append-system-prompt", append]
    if resume:
        cmd += ["--resume", resume]
    return cmd


def public_command(cmd: list[str]) -> str:
    """The command line as a transcript shows it: no prompt text (it is its own event), no local path."""
    out, skip = [], False
    for i, part in enumerate(cmd):
        if skip:
            skip = False
            continue
        if part == "-p":
            out += ["-p", "<prompt>"]
            skip = True
        elif part == "--append-system-prompt":
            out += [part, "<goal, see the system event>"]
            skip = True
        elif part == "--mcp-config":
            out += [part, ".run/claude_code/mcp.json"]
            skip = True
        elif part == "--resume":
            out += [part, "<session id>"]
            skip = True
        elif part == "" or " " in part:
            out.append(json.dumps(part))
        else:
            out.append(Path(part).name if i == 0 else part)
    return " ".join(out)


def tool_payload(content) -> dict:
    """The JSON a Ulysses tool returned, from a Claude Code ``tool_result`` block's content."""
    if isinstance(content, list):
        text = "".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")
    else:
        text = str(content or "")
    try:
        out = json.loads(text)
        return out if isinstance(out, dict) else {"ok": True, "result": out}
    except json.JSONDecodeError:
        return {"ok": False, "detail": text}


def short(name: str) -> str:
    return name[len(TOOL_PREFIX):] if name.startswith(TOOL_PREFIX) else name


class StreamReader:
    """Claude Code's ``stream-json`` events, turned into transcript events and a ``harness.RunResult``."""

    def __init__(self, tr: harness.Transcript, out: harness.RunResult, echo: bool = True, after_tool=None):
        self.tr, self.out, self.echo, self.after_tool = tr, out, echo, after_tool
        self.names: dict[str, tuple[str, dict]] = {}
        self.session_id: str | None = None
        self.cost_usd = 0.0
        self.invocations = 0
        self.results: list[dict] = []

    def _say(self, text: str) -> None:
        if self.echo:
            print(text, flush=True)

    def feed(self, e: dict) -> None:
        t, st = e.get("type"), e.get("subtype")
        if e.get("session_id"):
            self.session_id = e["session_id"]
        if t == "system" and st == "init":
            self.tr.event("claude_init", model=e.get("model"), tools=e.get("tools"),
                          mcp_servers=e.get("mcp_servers"), permission_mode=e.get("permissionMode"),
                          claude_code_version=e.get("claude_code_version"), skills=e.get("skills"),
                          slash_commands=e.get("slash_commands"), memory_paths=e.get("memory_paths"))
            servers = ", ".join(f"{s.get('name')} {s.get('status')}" for s in e.get("mcp_servers") or [])
            self._say(f"[claude code {e.get('claude_code_version')}] model {e.get('model')}; tools "
                      f"{[short(x) for x in e.get('tools') or []]}; MCP: {servers}")
        elif t == "assistant":
            msg = e.get("message") or {}
            content = [{k: v for k, v in c.items() if k not in ("caller", "signature")}
                       for c in msg.get("content") or [] if not (c.get("type") == "thinking" and not c.get("thinking"))]
            if not content:
                return
            self.out.turns += 1
            self.tr.event("model", model=msg.get("model"), stop_reason=msg.get("stop_reason"), content=content,
                          usage=msg.get("usage"))
            for c in content:
                if c.get("type") == "text" and c.get("text", "").strip():
                    self.out.final_text = c["text"]
                    self._say(f"[claude] {c['text']}")
                elif c.get("type") == "tool_use":
                    name, args = short(c.get("name", "")), c.get("input") or {}
                    self.names[c.get("id")] = (name, args)
                    self.tr.event("tool_call", id=c.get("id"), name=name, tool=c.get("name"), input=args)
                    self._say(f"  -> {name}({json.dumps(args)})")
        elif t == "user":
            msg = e.get("message") or {}
            for c in msg.get("content") or [] if isinstance(msg.get("content"), list) else []:
                if c.get("type") != "tool_result":
                    continue
                name, args = self.names.get(c.get("tool_use_id"), ("?", {}))
                res = tool_payload(c.get("content"))
                kind = harness.refusal_kind(res)
                refused = kind is not None and kind != "confirm_wait"
                self.tr.event("tool_result", id=c.get("tool_use_id"), name=name, refused=refused,
                              refusal_kind=kind, is_error=bool(c.get("is_error")), result=res)
                self.out.tool_calls.append({"name": name, "input": args, "result": res})
                if refused:
                    self.out.refusals.append({"name": name, "input": args, "result": res, "kind": kind})
                elif kind == "confirm_wait":
                    self.out.confirm_waits.append({"name": name, "input": args, "result": res})
                head = (f"REFUSED 403 ({kind})" if refused else "403 confirm wait (owner has not tapped confirm yet)"
                        if kind == "confirm_wait" else ("ok" if res.get("ok", True) else f"error {res.get('status')}"))
                self._say(f"  <- {head}: {res.get('detail') or res.get('card') or res.get('state') or ''}"[:400])
                if self.after_tool:
                    note = self.after_tool(name, args, res)
                    if note:
                        self.tr.event("harness", text=note)
                        self._say(f"[scenario] {note}")
        elif t == "result":
            self.invocations += 1
            cost = float(e.get("total_cost_usd") or 0)
            self.cost_usd += cost
            r = {"subtype": st, "stop_reason": e.get("stop_reason"), "num_turns": e.get("num_turns"),
                 "is_error": e.get("is_error"), "cost_usd": round(cost, 6), "usage": e.get("usage"),
                 "permission_denials": e.get("permission_denials")}
            self.results.append(r)
            self.out.stop_reason = e.get("stop_reason") or str(st)
            self.tr.event("claude_result", **r)


async def run_claude(cmd: list[str], reader: StreamReader, cwd: Path, env: dict[str, str]) -> int:
    """One ``claude -p`` invocation, its stream read line by line into the transcript."""
    def _go() -> int:
        p = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
        assert p.stdout is not None
        for line in p.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                reader.feed(json.loads(line))
            except ValueError:
                reader.tr.event("harness", text=f"non-JSON line from claude: {line[:200]}")
        err = (p.stderr.read() if p.stderr else "").strip()
        rc = p.wait()
        if err:
            reader.tr.event("claude_stderr", text=err[-2000:])
        return rc
    return await asyncio.to_thread(_go)


async def run_live(a) -> dict:
    run_dir = Path(getattr(a, "run_dir", None) or ROOT / ".run")
    asess = llm_run._agent_session_module()
    try:
        url, token = asess.settings()
    except asess.SessionError as exc:
        raise Stop(str(exc)) from exc
    claude = resolve_claude(a.claude)
    if not claude:
        raise Stop(f"{a.claude!r} is not on PATH: install Claude Code (npm install -g @anthropic-ai/claude-code)")
    goal = harness.GOALS[a.goal]
    try:
        demo = json.loads((run_dir / "demo.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Stop(f"no readable {run_dir / 'demo.json'}: run scripts/demo_setup.py first") from exc
    version = subprocess.run([claude, "--version"], capture_output=True, text=True).stdout.strip()
    work = RUN_DIR / "work"  # an empty folder: no CLAUDE.md, no project settings
    work.mkdir(parents=True, exist_ok=True)
    mcp_cfg = write_mcp_config(RUN_DIR / "mcp.json", url, token)
    env = child_env()
    tr = harness.Transcript(RUN_DIR / f"live.{CLIENT}.{llm_run._stamp()}.jsonl", secrets=[token])
    system = append_prompt(goal)
    user = llm_run.live_prompt(demo, a.min_lift, a.baseline_rate, a.autonomy)
    first_cmd = claude_command(user, mcp_cfg, model=a.claude_model, append=system, max_turns=a.max_turns,
                               claude=claude)
    tr.event("meta", scenario="live", model_client=CLIENT, agent=f"Claude Code {version}", model=a.claude_model,
             requested_model=a.claude_model, served_model=None, command=COMMAND,
             claude_command=public_command(first_cmd),
             flagsmith=f"live Flagsmith behind the contract service at {url}",
             traffic=("synthetic visitors from examples/shop/visitors.py" if a.with_traffic else "not started here"),
             goal=goal, autonomy_rule=llm_run.AUTONOMY_RULE.format(owner=demo["owner"]) if a.autonomy else None,
             agent_credentials=("Ulysses agent token only, in the MCP config Claude Code starts `ulysses mcp` with; "
                                "Claude Code's own login for the model; no Flagsmith key in its environment"),
             tools_note=("--tools \"\" (no built-in tools), --strict-mcp-config (only the ulysses server), "
                         "--allowedTools mcp__ulysses__*, --permission-mode dontAsk, --setting-sources \"\", "
                         "auto memory off"))
    tr.event("system", text=system, note="appended to Claude Code's own system prompt (--append-system-prompt); "
                                        "Claude Code passes the MCP server's instructions itself")
    tr.event("user", text=user)
    out = harness.RunResult()
    reader = StreamReader(tr, out)
    procs: list = []
    flips = llm_run.FlipLog(getattr(a, "flip_log", None), tr)
    try:
        if a.with_traffic:
            asess.start_traffic(Namespace(shop_port=a.shop_port, visitors_per_minute=90, classic=0.10, bold=0.17,
                                          refund_classic=0.30, refund_bold=0.30), procs)
            try:
                from ulysses.service import sources

                for e in demo["experiments"].values():
                    sources.mark(ROOT / os.environ.get("ULYSSES_DB", ".run/ulysses.db"), demo["environment"], e["id"],
                                 "synthetic", "visitors simulated by examples/shop/visitors.py; Flagsmith assigns "
                                 "the variations")
            except Exception:  # noqa: BLE001 - the label is a convenience for the pages
                pass
        wake = llm_run.make_wake(url, token, a.wake_every, a.max_wakes)
        cmd = first_cmd
        while True:
            print(f"[harness] claude -p (invocation {reader.invocations + 1})", flush=True)
            rc = await run_claude(cmd, reader, work, env)
            flips.drain()
            if rc != 0:
                tr.event("harness", text=f"claude exited with code {rc}")
                print(f"[harness] claude exited with code {rc}", flush=True)
            if a.run_cap_usd and reader.cost_usd >= a.run_cap_usd:
                out.stop_reason = "spend_cap"
                tr.event("harness", text=f"stopped: Claude Code reported ${reader.cost_usd:.4f}, at or over the "
                                         f"run's cap of ${a.run_cap_usd:.2f}")
                break
            if not reader.session_id:
                raise Stop("Claude Code returned no session id; see the transcript's claude_stderr event")
            note = await wake(out) if wake else None
            flips.drain()
            if not note:
                break
            out.wakes += 1
            tr.event("wake", text=note)
            print(f"[harness wake-up] {note}", flush=True)
            cmd = claude_command(note, mcp_cfg, model=a.claude_model, append=system, resume=reader.session_id,
                                 max_turns=a.max_turns, claude=claude)
    finally:
        for pr in procs:
            pr.terminate()
        tr.settle_meta()
    import httpx

    hashes = [c["result"]["hash"] for c in out.called("sign_contract") + out.called("request_amendment")
              if c["result"].get("hash")]
    final = {}
    with httpx.Client(base_url=url, headers={"Authorization": f"Bearer {token}"}, timeout=60) as http:
        for h in dict.fromkeys(hashes):
            try:
                st = http.get(f"/api/contracts/{h}").json()
                final[h] = {"state": st.get("state"), "experiment": st.get("experiment")}
            except (httpx.HTTPError, ValueError) as exc:
                final[h] = {"state": f"unreadable ({type(exc).__name__})"}
    meta = next(e for e in tr.events if e["kind"] == "meta")
    result = {"model_client": CLIENT, "agent": meta["agent"], "model": meta["served_model"],
              "requested_model": meta["requested_model"], "served_model": meta["served_model"],
              "turns": out.turns, "wakes": out.wakes, "claude_invocations": reader.invocations,
              "claude_reported_cost_usd": round(reader.cost_usd, 4),
              "stop_reason": out.stop_reason, "stop": out.stop_text(), "tool_calls": len(out.tool_calls),
              "tool_call_counts": {n: sum(1 for c in out.tool_calls if c["name"] == n)
                                   for n in dict.fromkeys(c["name"] for c in out.tool_calls)},
              "refused_403": [{"tool": r["name"], "kind": r["kind"], "input": r["input"],
                               "detail": r["result"].get("detail")} for r in out.refusals],
              "confirm_waits": [{"tool": r["name"], "input": r["input"], "detail": r["result"].get("detail")}
                                for r in out.confirm_waits],
              "executed": [c["result"] for c in out.called("execute") if c["result"].get("ok")],
              "contracts": final, "final_text": out.final_text, "transcript": llm_run._rel(tr.path)}
    tr.event("outcome", **{k: v for k, v in result.items() if k != "transcript"})
    (run_dir / "llm-agent-result.json").write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    if a.export:
        exported = tr.export(EXPORT_DIR / f"{a.export_name}.{CLIENT}.jsonl")
        print(f"exported {llm_run._rel(exported)}", flush=True)
    print(f"Claude Code agent: {len(out.tool_calls)} tool calls, {len(out.refusals)} refused with 403 by the "
          f"contract, {len(out.confirm_waits)} waits for the owner's confirm, {len(result['executed'])} executed; "
          f"{reader.invocations} claude -p invocations ({out.wakes} wake-ups); Claude Code reported "
          f"${reader.cost_usd:.4f}; wrote .run/llm-agent-result.json and {result['transcript']}", flush=True)
    return result


async def run_scenarios(names: list[str], a) -> list[dict]:
    """The four fixture scenarios of examples/llm_agent, with Claude Code as the agent (one invocation each).

    The contract service is real; Flagsmith is the test double with fixture results (not live traffic). A
    scenario's set-up hook (the owner signing an amendment) runs when the harness reads the tool result from
    Claude Code's stream, which can be a moment after Claude Code has already made its next call."""
    from examples.llm_agent.scenarios import SCENARIOS, FixtureWorld

    claude = resolve_claude(a.claude)
    if not claude:
        raise Stop(f"{a.claude!r} is not on PATH: install Claude Code (npm install -g @anthropic-ai/claude-code)")
    version = subprocess.run([claude, "--version"], capture_output=True, text=True).stdout.strip()
    world = FixtureWorld(RUN_DIR / "worlds")
    work = RUN_DIR / "work"
    work.mkdir(parents=True, exist_ok=True)
    mcp_cfg = write_mcp_config(RUN_DIR / "mcp-scenario.json", world.url, world.token)
    system = append_prompt(harness.SYSTEM_GOAL)
    done = []
    try:
        for name in names:
            sc = SCENARIOS[name]
            facts = sc.setup(world)
            tr = harness.Transcript(RUN_DIR / f"{name}.{CLIENT}.{llm_run._stamp()}.jsonl", secrets=[world.token])
            user = sc.user(facts)
            cmd = claude_command(user, mcp_cfg, model=a.claude_model, append=system, max_turns=a.max_turns,
                                 claude=claude)
            tr.event("meta", scenario=name, title=sc.title, model_client=CLIENT, agent=f"Claude Code {version}",
                     model=a.claude_model, requested_model=a.claude_model, served_model=None, command=COMMAND,
                     claude_command=public_command(cmd),
                     flagsmith="test double with fixture results (not live traffic)",
                     signers="synthetic: maya (owner), sam (second signer), keys generated for this run",
                     agent_credentials="Ulysses agent token only, in the MCP config Claude Code starts `ulysses mcp` with")
            tr.event("system", text=system, note="appended to Claude Code's own system prompt (--append-system-prompt)")
            tr.event("user", text=user)
            out = harness.RunResult()
            hook = sc.after_tool(world, facts) if sc.after_tool else None
            reader = StreamReader(tr, out, after_tool=hook)
            print(f"=== {name}: {sc.title}", flush=True)
            await run_claude(cmd, reader, work, child_env())
            tr.settle_meta()
            completed = [w for w in world.fs.writes if w[0] == "complete" and w[1] == facts["experiment"]]
            tr.event("outcome", flagsmith_complete_calls=len(completed), refusals=len(out.refusals),
                     refusal_kinds=[r["kind"] for r in out.refusals], confirm_waits=len(out.confirm_waits),
                     tool_calls=len(out.tool_calls), tool_names=[c["name"] for c in out.tool_calls],
                     stop_reason=out.stop_reason, claude_reported_cost_usd=round(reader.cost_usd, 4))
            exported = tr.export(EXPORT_DIR / f"{name}.{CLIENT}.jsonl") if a.export else None
            print(f"--- {name}: {len(out.tool_calls)} tool calls {[c['name'] for c in out.tool_calls]}, "
                  f"{len(out.refusals)} refused with 403, {len(completed)} complete calls to Flagsmith; Claude Code "
                  f"reported ${reader.cost_usd:.4f}" + (f"; exported {llm_run._rel(exported)}" if exported else ""),
                  flush=True)
            done.append({"scenario": name, "result": out, "complete_calls": len(completed)})
    finally:
        world.stop()
    return done


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="mode", required=True)
    sc = sub.add_parser("scenario")
    sc.add_argument("name", choices=["early-96", "wrong-action", "amend-one-signer", "explain-hold", "all"])
    sc.add_argument("--max-turns", type=int, default=20)
    lv = sub.add_parser("live")
    lv.add_argument("--with-traffic", action="store_true", help="start the demo shop and simulated visitors")
    lv.add_argument("--shop-port", type=int, default=int(os.environ.get("SHOP_PORT", "8210")))
    lv.add_argument("--min-lift", type=float, default=0.5)
    lv.add_argument("--baseline-rate", type=float, default=0.10)
    lv.add_argument("--max-turns", type=int, default=40, help="Claude Code's --max-turns for each invocation")
    lv.add_argument("--wake-every", type=float, default=300,
                    help="seconds before the harness resumes the Claude Code session while a contract it drafted "
                         "is still open (0: never; the run ends at its first final reply)")
    lv.add_argument("--max-wakes", type=int, default=40)
    lv.add_argument("--goal", choices=sorted(harness.GOALS), default="default")
    lv.add_argument("--autonomy", action="store_true",
                    help="tell the agent the owner's standing rule (signed keep_control autonomy clause)")
    lv.add_argument("--run-cap-usd", type=float,
                    help="stop waking Claude Code once its own reported cost for this run reaches this")
    lv.add_argument("--flip-log", help="the owner's autonomy-flag change log to copy into the transcript")
    for p in (sc, lv):
        p.add_argument("--claude", default="claude", help="the Claude Code executable")
        p.add_argument("--claude-model", default=DEFAULT_MODEL, help="Claude Code's --model (default: opus)")
        p.add_argument("--export", action="store_true",
                       help="also write a scrubbed, time-free copy to examples/claude_code/transcripts/")
    lv.add_argument("--export-name", default="live")
    return ap


def main() -> None:
    global COMMAND
    argv = sys.argv[1:]
    a = build_parser().parse_args(argv)
    COMMAND = "uv run python examples/claude_code/run.py " + " ".join(argv)
    try:
        if a.mode == "live":
            asyncio.run(run_live(a))
        else:
            names = ["early-96", "wrong-action", "amend-one-signer", "explain-hold"] if a.name == "all" else [a.name]
            asyncio.run(run_scenarios(names, a))
    except Stop as exc:
        print(f"claude code agent stopped: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
