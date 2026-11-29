"""The GitHub Action wrapper around `ulysses check`: markdown summary, step outputs, action.yml, run.sh.

The action itself only runs on GitHub. These tests cover everything short of that: the markdown and output
lines the CLI writes, that action.yml parses with the inputs and outputs the docs promise, and run.sh driven
by bash against the real CLI with Flagsmith replaced by the in-memory fake.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from ulysses import check as ck
from ulysses import check_markdown as cm
from ulysses import cli
from ulysses.flagsmith.fake import FakeFlagsmith

ROOT = Path(__file__).resolve().parents[1]
ACTION = ROOT / "check" / "action.yml"
RUN_SH = ROOT / "check" / "run.sh"
EXAMPLE = ROOT / "docs" / "examples" / "rollout-gate.yml"


def _fake(control_n=677, treat_n=681, chance=0.9739, treatment="bold") -> FakeFlagsmith:
    fs = FakeFlagsmith()
    fs.add_experiment(1, treatment=treatment, primary="purchase", guardrails=(("refunds", "not_increase", "down"),))
    fs.start("env-key", 1)
    fs.set_results(1, control_n, treat_n, chance, guardrails={"refunds": 0.5})
    return fs


def _report(**kw) -> ck.CheckReport:
    fs = _fake(**{k: kw.pop(k) for k in list(kw) if k in ("control_n", "treat_n", "chance", "treatment")})
    return ck.check(fs, "env-key", 1, **kw)


# ---- markdown and outputs ----------------------------------------------------------------------


def test_markdown_too_early_table():
    md = cm.to_markdown(_report(planned_per_arm=1088))
    assert md.startswith("### Ulysses check: ❌ Too early to trust")
    header = "| treatment | Flagsmith's chance to win | Winning? | identities (control / treatment) | of planned " \
             "| a stop rule needs | verdict |"
    assert header in md
    row = next(line for line in md.splitlines() if line.startswith("| bold "))
    cells = [c.strip() for c in row.strip("|").split("|")]
    assert cells[:5] == ["bold", "97.39%", "Winning", "677 / 681", "62%"]
    assert cells[5].startswith("99.5") and cells[6].endswith("too early")
    assert "Exit code 3" in md and "Trustworthy treatments: none" in md
    assert "Planned size: 1088 identities per arm" in md and "**Guardrails**" in md


def test_markdown_trustworthy_and_outputs():
    r = _report(control_n=1000, treat_n=1000, chance=0.9995, planned_per_arm=1000)
    assert cm.verdict(r) == "trustworthy"
    md = cm.to_markdown(r)
    assert "✅ Trustworthy" in md and "Trustworthy treatments: bold" in md
    assert cm.github_outputs(r) == ("verdict=trustworthy\nexit-code=0\ntrustworthy-treatments=bold\n"
                                    "too-early-treatments=\n")


def test_verdict_words_cover_every_exit():
    assert cm.verdict(_report(planned_per_arm=1088)) == "too-early"
    # with no plan, a reading below the 97.5% floor is too early under any plan; above it there is no verdict
    assert cm.verdict(_report()) == "too-early"
    assert cm.verdict(_report(chance=0.99)) == "no-verdict"
    assert cm.verdict(_report(chance=0.6, planned_per_arm=1088)) == "nothing-winning"
    out = cm.github_outputs(_report(planned_per_arm=1088))
    assert "verdict=too-early\nexit-code=3\n" in out and "too-early-treatments=bold\n" in out


def test_names_from_flagsmith_cannot_break_the_table_or_outputs():
    r = _report(treatment="a|b\n<script>`x`", planned_per_arm=1088)
    md = cm.to_markdown(r)
    row = next(line for line in md.splitlines() if line.startswith("| a"))
    assert row.count(" | ") == 6  # seven cells, the pipe in the name escaped
    assert "a\\|b &lt;script&gt;\\`x\\`" in row and "<script>" not in md
    for line in cm.github_outputs(r).splitlines():
        assert re.fullmatch(r"[a-z-]+=[^\n]*", line)
    assert len(cm.github_outputs(r).splitlines()) == 4


def test_cli_writes_summary_and_outputs(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(ck, "ReadOnlyFlagsmith", lambda gw: _fake())
    monkeypatch.setenv("FLAGSMITH_API_KEY", "k")
    summary, outputs = tmp_path / "summary.md", tmp_path / "out.txt"
    summary.write_text("earlier step\n", encoding="utf-8")
    with pytest.raises(SystemExit) as ex:
        cli.main(["check", "--environment", "env-key", "--experiment", "1", "--planned-per-arm", "1088",
                  "--summary-md", str(summary), "--github-output", str(outputs)])
    assert ex.value.code == 3
    text = summary.read_text(encoding="utf-8")
    assert text.startswith("earlier step\n### Ulysses check:")  # appended, not overwritten
    assert outputs.read_text(encoding="utf-8").startswith("verdict=too-early\nexit-code=3\n")
    assert "Too early to trust" in capsys.readouterr().out  # the console report is still printed


# ---- action.yml ----------------------------------------------------------------------------------


def _scalar(v: str):
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    return v


def mini_yaml(text: str):
    """Enough YAML for action.yml and the example workflow: block maps, block lists, scalars, > and | blocks.

    The repo has no YAML dependency, so this keeps the test free of one.
    """
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    assert not any("\t" in ln for ln in lines), "tabs in YAML"

    def indent(ln: str) -> int:
        return len(ln) - len(ln.lstrip(" "))

    def strip_comment(v: str) -> str:
        return re.sub(r"\s+#.*$", "", v) if not v.strip().startswith(("\"", "'")) else v

    def block(i: int, ind: int):
        if lines[i].lstrip().startswith("- "):
            out = []
            while i < len(lines) and indent(lines[i]) == ind and lines[i].lstrip().startswith("- "):
                inner = " " * (ind + 2) + lines[i].lstrip()[2:]
                lines[i] = inner
                val, i = block(i, ind + 2)
                out.append(val)
            return out, i
        out = {}
        while i < len(lines) and indent(lines[i]) == ind:
            key, _, rest = lines[i].strip().partition(":")
            rest = strip_comment(rest).strip()
            i += 1
            if rest in (">-", ">", "|", "|-"):
                body = []
                while i < len(lines) and indent(lines[i]) > ind:
                    body.append(lines[i].strip())
                    i += 1
                out[key] = (" " if rest.startswith(">") else "\n").join(body)
            elif rest:
                out[key] = _scalar(rest)
            elif i < len(lines) and indent(lines[i]) > ind:
                out[key], i = block(i, indent(lines[i]))
            elif i < len(lines) and indent(lines[i]) == ind and lines[i].lstrip().startswith("- "):
                out[key], i = block(i, ind)
            else:
                out[key] = None
        return out, i

    doc, end = block(0, 0)
    assert end == len(lines), f"unparsed from line: {lines[end]!r}"
    return doc


def _load(path: Path):
    return mini_yaml(path.read_text(encoding="utf-8"))


def test_action_yml_inputs_outputs_and_steps():
    a = _load(ACTION)
    assert a["runs"]["using"] == "composite"
    inputs = a["inputs"]
    for name in ("flagsmith-url", "environment", "experiment", "planned-per-arm", "min-lift", "looks", "alpha",
                 "fail-on"):
        assert name in inputs and inputs[name]["description"], name
    assert inputs["environment"]["required"] == "true" and inputs["experiment"]["required"] == "true"
    assert inputs["fail-on"]["default"] == "too-early,guardrail,no-verdict"
    assert inputs["looks"]["default"] == "1" and inputs["alpha"]["default"] == "0.05"
    outputs = a["outputs"]
    for name in ("verdict", "exit-code", "trustworthy-treatments"):
        assert outputs[name]["value"] == "${{ steps.check.outputs.%s }}" % name
    steps = a["runs"]["steps"]
    assert steps[0]["uses"].startswith("astral-sh/setup-uv@")
    run = steps[1]
    assert run["id"] == "check" and run["shell"] == "bash" and "run.sh" in run["run"]
    env = run["env"]
    assert env["ACTION_REPOSITORY"] == "${{ github.action_repository }}"
    assert env["ACTION_REF"] == "${{ github.action_ref }}"
    # Inputs reach the shell as environment variables only, never pasted into the script.
    assert "${{" not in run["run"]
    assert "FLAGSMITH_API_KEY" not in ACTION.read_text(encoding="utf-8").split("runs:")[1]


def test_example_workflow_gates_the_placeholder_rollout():
    w = _load(EXAMPLE)
    assert set(w["on"]) == {"workflow_dispatch", "schedule"}
    gate = w["jobs"]["gate"]["steps"][0]
    assert gate["uses"].startswith("Dakshhhhh-ops/ulysses/check@")
    assert gate["env"]["FLAGSMITH_API_KEY"] == "${{ secrets.FLAGSMITH_API_KEY }}"
    assert "not-trustworthy" in gate["with"]["fail-on"]
    roll = w["jobs"]["rollout"]
    assert roll["needs"] == "gate" and "verdict == 'trustworthy'" in roll["if"]
    assert "PLACEHOLDER" in roll["steps"][0]["name"]


# ---- run.sh under bash ---------------------------------------------------------------------------


def _bash() -> str | None:
    b = shutil.which("bash")
    if b and os.name == "nt" and "system32" in b.lower():  # WSL's launcher, not a usable bash here
        return None
    return b


def _run_sh(tmp_path, fail_on="too-early,guardrail,no-verdict", key="k", **fake):
    bash = _bash()
    if not bash:
        pytest.skip("no bash")
    tmp_path.mkdir(parents=True, exist_ok=True)
    summary, outputs = tmp_path / "summary.md", tmp_path / "out.txt"
    helper = Path(__file__).with_name("_fake_check_cli.py")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FLAGSMITH_", "GITHUB_", "IN_"))}
    env.update({
        "ULYSSES_BIN": f"{Path(sys.executable).as_posix()} {helper.as_posix()}",
        "GITHUB_STEP_SUMMARY": summary.as_posix(), "GITHUB_OUTPUT": outputs.as_posix(),
        "IN_ENVIRONMENT": "env-key", "IN_EXPERIMENT": "1", "IN_PLANNED": "1088", "IN_FAIL_ON": fail_on,
        "IN_URL": "http://flagsmith.invalid", "PYTHONPATH": str(ROOT / "src"), "PYTHONIOENCODING": "utf-8",
        **{f"FAKE_{k.upper()}": str(v) for k, v in fake.items()},
    })
    if key:
        env["FLAGSMITH_API_KEY"] = key
    p = subprocess.run([bash, RUN_SH.as_posix()], env=env, capture_output=True, text=True, encoding="utf-8",
                       timeout=120)
    out = dict(line.split("=", 1) for line in outputs.read_text(encoding="utf-8").splitlines()) \
        if outputs.exists() else {}
    md = summary.read_text(encoding="utf-8") if summary.exists() else ""
    return p, out, md


def test_run_sh_fails_on_too_early(tmp_path):
    p, out, md = _run_sh(tmp_path)
    assert p.returncode == 3, p.stdout + p.stderr
    assert out["verdict"] == "too-early" and out["exit-code"] == "3" and out["trustworthy-treatments"] == ""
    assert "Too early to trust" in md and "::error" in p.stdout


def test_run_sh_passes_when_too_early_is_not_in_fail_on(tmp_path):
    p, out, _ = _run_sh(tmp_path, fail_on="guardrail")
    assert p.returncode == 0 and out["verdict"] == "too-early" and "::warning" in p.stdout


def test_run_sh_trustworthy_and_not_trustworthy(tmp_path):
    p, out, _ = _run_sh(tmp_path, fail_on="too-early,not-trustworthy", control_n=1100, treatment_n=1100,
                        chance=0.9995)
    assert p.returncode == 0, p.stdout + p.stderr
    assert out["verdict"] == "trustworthy" and out["trustworthy-treatments"] == "bold"
    p, out, _ = _run_sh(tmp_path / "b", fail_on="too-early,not-trustworthy", chance=0.6)
    assert p.returncode == 1 and out["verdict"] == "nothing-winning"


def test_run_sh_errors_without_key_or_bad_fail_on(tmp_path):
    p, out, md = _run_sh(tmp_path, key="")
    assert p.returncode == 1 and out["verdict"] == "error" and "FLAGSMITH_API_KEY" in md
    p, out, _ = _run_sh(tmp_path / "b", fail_on="sometimes")
    assert p.returncode == 1 and out["verdict"] == "error"
