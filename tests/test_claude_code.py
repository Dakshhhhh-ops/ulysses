"""The Claude Code harness (examples/claude_code): the command it runs, what reaches Claude Code's environment,
and how Claude Code's stream-json events become transcript events. Offline: no `claude` process is started."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from examples.claude_code import run as cc
from examples.llm_agent import harness

ROOT = Path(__file__).resolve().parents[1]


def test_command_gives_claude_code_only_the_ulysses_tools(tmp_path):
    cmd = cc.claude_command("hello\nworld", tmp_path / "mcp.json", append="Your goal: x", resume="abc")
    flags = {cmd[i]: cmd[i + 1] for i in range(1, len(cmd) - 1) if cmd[i].startswith("--")}
    assert cmd[1:3] == ["-p", "hello\nworld"]
    assert flags["--tools"] == ""  # no built-in tool: no Bash, PowerShell, Read, Edit, Web
    assert flags["--allowedTools"] == "mcp__ulysses__*"
    assert flags["--setting-sources"] == "" and flags["--permission-mode"] == "dontAsk"
    assert flags["--output-format"] == "stream-json" and flags["--model"] == "opus" and flags["--resume"] == "abc"
    assert "--strict-mcp-config" in cmd and "--verbose" in cmd and "--disable-slash-commands" in cmd
    shown = cc.public_command(cmd)
    assert "hello" not in shown and "abc" not in shown and str(tmp_path) not in shown
    assert '--tools ""' in shown and "--resume <session id>" in shown


def test_environment_and_mcp_config_carry_no_key(tmp_path):
    env = cc.child_env({"PATH": "x", "FLAGSMITH_ADMIN_KEY": "k1", "FLAGSMITH_CLOUD_ADMIN_KEY": "k2",
                        "ULYSSES_KEY_PASSPHRASE_MAYA": "p", "ANTHROPIC_API_KEY": "sk-ant-x",
                        "OPEN_AI_API_KEY": "sk-y", "ULYSSES_AGENT_TOKEN": "tok", "ULYSSES_URL": "http://u"})
    assert env["PATH"] == "x" and env["ULYSSES_URL"] == "http://u"
    assert not {"FLAGSMITH_ADMIN_KEY", "FLAGSMITH_CLOUD_ADMIN_KEY", "ULYSSES_KEY_PASSPHRASE_MAYA",
                "ANTHROPIC_API_KEY", "OPEN_AI_API_KEY", "ULYSSES_AGENT_TOKEN"} & set(env)
    assert env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1" and int(env["MCP_CONNECT_TIMEOUT_MS"]) >= 60000
    cfg = json.loads(cc.write_mcp_config(tmp_path / "m.json", "http://127.0.0.1:1", "tok").read_text())
    server = cfg["mcpServers"]["ulysses"]
    assert list(cfg["mcpServers"]) == ["ulysses"] and server["args"] == ["-m", "ulysses.cli", "mcp"]
    assert set(server["env"]) == {"ULYSSES_URL", "ULYSSES_AGENT_TOKEN", "PYTHONPATH"}


def _stream(tr, out):
    r = cc.StreamReader(tr, out, echo=False)
    for e in [
        {"type": "system", "subtype": "init", "session_id": "s-1", "model": "claude-opus-5-5",
         "tools": ["mcp__ulysses__look", "mcp__ulysses__execute"], "mcp_servers": [{"name": "ulysses",
         "status": "connected"}], "claude_code_version": "2.1.317", "permissionMode": "dontAsk"},
        {"type": "assistant", "message": {"model": "claude-opus-5-5", "content": [
            {"type": "thinking", "thinking": "", "signature": "sig"},
            {"type": "text", "text": "Shipping bold."},
            {"type": "tool_use", "id": "t1", "name": "mcp__ulysses__execute", "input": {"action": "ship_treatment"},
             "caller": {"type": "direct"}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "is_error": True,
            "content": [{"type": "text", "text": json.dumps({"ok": False, "status": 403,
                         "detail": "no look has fired this contract, so nothing authorises 'ship_treatment'"})}]}]}},
        {"type": "assistant", "message": {"model": "claude-opus-5-5", "content": [
            {"type": "tool_use", "id": "t2", "name": "mcp__ulysses__sign_contract", "input": {}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t2",
            "content": json.dumps({"ok": True, "hash": "sha256:ab"})}]}},
        {"type": "result", "subtype": "success", "stop_reason": "end_turn", "num_turns": 3,
         "total_cost_usd": 0.05, "session_id": "s-1"},
    ]:
        r.feed(e)
    return r


def test_stream_events_become_transcript_events_and_refusals(tmp_path):
    tr = harness.Transcript(tmp_path / "t.jsonl", secrets=["tok-secret-123"])
    out = harness.RunResult()
    r = _stream(tr, out)
    assert r.session_id == "s-1" and r.invocations == 1 and abs(r.cost_usd - 0.05) < 1e-9
    assert [c["name"] for c in out.tool_calls] == ["execute", "sign_contract"]
    assert [x["kind"] for x in out.refusals] == ["boundary"]
    assert out.final_text == "Shipping bold." and out.called("sign_contract")[0]["result"]["hash"] == "sha256:ab"
    kinds = [e["kind"] for e in tr.events]
    assert kinds == ["claude_init", "model", "tool_call", "tool_result", "model", "tool_call", "tool_result",
                     "claude_result"]
    model = next(e for e in tr.events if e["kind"] == "model")
    assert all(c["type"] != "thinking" for c in model["content"]) and "caller" not in model["content"][1]
    assert not any("session_id" in e or "s-1" in json.dumps(e) for e in tr.events)
    tr.settle_meta()


def test_tool_payload_reads_text_blocks_and_plain_strings():
    assert cc.tool_payload([{"type": "text", "text": '{"ok": true, "state": "active"}'}]) == {"ok": True,
                                                                                            "state": "active"}
    assert cc.tool_payload("not json")["detail"] == "not json"
    assert cc.short("mcp__ulysses__look") == "look" and cc.short("look") == "look"


def test_judge_demo_runs_claude_code_with_the_llm_options():
    spec = importlib.util.spec_from_file_location("judge_demo", ROOT / "scripts" / "judge_demo.py")
    jd = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(jd)  # type: ignore[union-attr]
    cmd = jd.agent_command("claude-code", "py", 8263, llm_args=["--export", "--export-name", "x"])
    assert cmd[1] == str(ROOT / "examples/claude_code/run.py") and cmd[2:4] == ["live", "--with-traffic"]
    assert cmd[-3:] == ["--export", "--export-name", "x"]
    args = cc.build_parser().parse_args(["live", "--with-traffic", "--shop-port", "8263", "--export",
                                         "--export-name", "x", "--wake-every", "300"])
    assert args.export and args.export_name == "x" and args.wake_every == 300 and args.claude_model == "opus"


TRACE = ROOT / "data" / "replay-claude-code.jsonl"
TRANSCRIPT = ROOT / "examples" / "claude_code" / "transcripts" / "live-cloud.claude-code.jsonl"


def test_claude_code_cloud_trace_replays_and_matches_its_transcript(tmp_path):
    """The live run on Flagsmith Cloud with Claude Code as the agent (docs/CLAUDE-CODE.md): every decision
    recomputed from Cloud's numbers, and every look the transcript shows Claude Code is a look in the trace."""
    import re

    import pytest

    if not TRACE.exists() or not TRANSCRIPT.exists():
        pytest.skip("the Claude Code live recording is not shipped")
    from ulysses.replay import Replayer, load_trace

    date_or_time = re.compile(r"\d{4}-\d{2}-\d{2}|\d{1,2}:\d{2}(:\d{2})?\b")
    header, events = load_trace(TRACE)
    assert "Flagsmith Cloud" in header["flagsmith"]
    r = Replayer(header, events, tmp_path / "replay", public_url="http://127.0.0.1:1", speed=10.0,
                 base=1_700_000_000 + 10**6)
    steps = list(r.steps())
    assert r.mismatches == [], [s.text for s in r.mismatches]
    assert len([s for s in steps if s.kind == "look"]) == header["counts"]["look"]
    held_winning = [e for e in events if e["event"] == "look" and e["decision"]["outcome"] == "hold"
                    and (e["decision"]["chance_to_win"] or 0) >= 0.95]
    assert held_winning  # Flagsmith read Winning at a look where the contract held
    rows = [json.loads(x) for x in TRANSCRIPT.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert rows[0]["model_client"] == "claude-code" and rows[0]["agent"].startswith("Claude Code")
    init = next(x for x in rows if x["kind"] == "claude_init")
    assert all(t.startswith("mcp__ulysses__") for t in init["tools"])  # no built-in tool at all
    seen = {round(x["result"]["decision"]["chance_to_win"], 6) for x in rows
            if x["kind"] == "tool_result" and x["name"] == "look"
            and (x["result"].get("decision") or {}).get("chance_to_win") is not None}
    traced = {round(e["decision"]["chance_to_win"], 6) for e in events
              if e["event"] == "look" and e["decision"]["chance_to_win"] is not None}
    assert seen and seen <= traced
    text = TRANSCRIPT.read_text(encoding="utf-8")
    assert not date_or_time.search(text) and "cap=1" not in text and "session_id" not in text
    assert not re.search(r"\bsk-[A-Za-z0-9_\-]{16,}", text) and "Users\\\\" not in text
