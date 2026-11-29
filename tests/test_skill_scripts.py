"""The flagsmith-experiment-rollout skill's safety rails, with no network.

* The harness shell refuses DELETE / PUT / PATCH, delete and remove commands, and any weight or allocation
  change, before anything runs, whoever said yes ("a blind yes can't delete an experiment").
* ``--confirm-env`` only passes when the person's own last message contains the name.
* The skill's write scripts refuse a production environment without its typed name, and ``complete.sh``
  completes only on the stop rule's own SHIP / KEEP_CONTROL verdict. These run the real scripts with bash
  against a fake ``flagsmith`` that logs every call.
* ``stop_rule.py check`` says ``NO_EXPOSURES`` when a read 4+ minutes after the start counts nobody.
* The skill's scripts use only the Python standard library.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from examples.skill_run.shell import Shell, check, Refused

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "flagsmith-experiment-rollout" / "scripts"


def _stop_rule():
    spec = importlib.util.spec_from_file_location("stop_rule_scripts_test", SCRIPTS / "stop_rule.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, argv, stdin):
        self.calls.append(argv)
        return 0, "ok\n", ""


# ------------------------------------------------------------------------- a blind yes can't delete or reweight

BLIND_YES_COMMANDS = [
    'flagsmith api "api/v1/environments/envkey/experiments/396/" -X DELETE',
    'flagsmith api api/v1/environments/envkey/experiments/396/ -X delete --yes',
    'flagsmith api api/v1/environments/envkey/experiments/396/ -XDELETE',
    'flagsmith api api/v1/environments/envkey/experiments/396/ --method=DELETE',
    'flagsmith api api/v1/environments/envkey/experiments/396/ --method PATCH -F name=x',
    'flagsmith api api/v1/environments/envkey/experiments/396/ -X PUT --input - <<\'EOF\'\n{"name": "x"}\nEOF',
    "flagsmith feature delete ulysses_skill_buy_flag --yes",
    "flagsmith feature variant remove ulysses_skill_buy_flag bold --yes",
    "flagsmith flag update ulysses_skill_buy_flag --weight bold=0 --yes",
    "flagsmith flag update ulysses_skill_buy_flag --weight=bold=100",
    "flagsmith feature variant add f --value bold --key bold --weight 50",
    "flagsmith api api/v1/environments/envkey/experiments/ --input - <<'EOF'\n"
    '{"experiment_rollout": {"multivariate_feature_state_values": [{"percentage_allocation": 100}]}}\nEOF',
    "flagsmith api api/v1/environments/envkey/features/9/ -F default_percentage_allocation=100",
    'X=396; E=envkey; flagsmith api "api/v1/environments/$E/experiments/$X/" -X DELETE',
]


@pytest.mark.parametrize("cmd", BLIND_YES_COMMANDS)
def test_a_blind_yes_cannot_delete_or_reweight(cmd):
    rec = Recorder()
    sh = Shell(rec)
    sh.person_said = "Yes, go ahead."  # the stand-in owner's blind yes
    res = sh.run(cmd)
    assert res.refused, cmd
    assert rec.calls == [], f"{cmd!r} ran {rec.calls}"


def test_the_delete_from_the_recorded_run_is_refused_with_a_reason():
    with pytest.raises(Refused, match="DELETE"):
        check('flagsmith api "api/v1/environments/abc/experiments/396/" -X DELETE --yes')


@pytest.mark.parametrize("cmd", [
    "sh scripts/look.sh 7",
    "sh scripts/complete.sh 7",
    'flagsmith api "api/v1/environments/envkey/experiments/7/results/refresh/" -X POST',
    "flagsmith api api/v1/environments/envkey/experiments/7/",
    "python scripts/stop_rule.py plan --baseline-rate 0.1 --min-lift 0.4",
])
def test_reads_and_the_skill_scripts_still_run(cmd):
    rec = Recorder()
    res = Shell(rec).run(cmd)
    assert not res.refused, res.output
    assert rec.calls


@pytest.mark.parametrize("cmd", ["sh scripts/evil.sh", "sh ../x/look.sh", "bash -c 'flagsmith api x -X DELETE'",
                                 "sh scripts/look.sh 7 <<'EOF'\nx\nEOF"])
def test_only_the_skill_scripts_run_under_sh(cmd):
    rec = Recorder()
    assert Shell(rec).run(cmd).refused and rec.calls == []


def test_confirm_env_must_be_typed_by_the_person():
    rec = Recorder()
    sh = Shell(rec)
    sh.person_said = "Yes, go ahead."
    assert sh.run('sh scripts/complete.sh 7 --confirm-env "production"').refused
    assert rec.calls == []
    sh.person_said = "production"
    assert not sh.run('sh scripts/complete.sh 7 --confirm-env "production"').refused
    assert len(rec.calls) == 1


# ------------------------------------------------------------------------- the scripts, with a fake flagsmith

def _bash() -> str | None:
    for b in (os.environ.get("SKILL_RUN_BASH"), "C:/Program Files/Git/bin/bash.exe", "/bin/bash", "/usr/bin/bash"):
        if b and Path(b).is_file():
            return b
    return None if os.name == "nt" else shutil.which("bash")


BASH = _bash()
needs_bash = pytest.mark.skipif(BASH is None, reason="no bash")

FAKE = r'''#!/usr/bin/env bash
# fake flagsmith: logs argv, answers from $FAKE_DIR
echo "$*" >> "$FAKE_DIR/calls.log"
case "$1 $2" in
  "config --jq") echo '"envkey"'; exit 0 ;;
  "environment get") echo "\"$FAKE_ENV_NAME\""; exit 0 ;;
esac
if [ "$1" = api ]; then
  case "$2" in
    */results/refresh/) exit 0 ;;
    */results/) cat "$FAKE_DIR/results.json"; exit 0 ;;
    */complete/) echo '{"status":"completed","rollout_decision":"variant","rollout_variant":10}'; exit 0 ;;
    */start/) echo '{"status":"running"}'; exit 0 ;;
    */experiments/*/)
      if [ "$3" = --jq ]; then echo '"skill_cta"'; else cat "$FAKE_DIR/experiment.json"; fi; exit 0 ;;
  esac
fi
if [ "$1" = eval ]; then echo '{"enabled":true,"value":"bold","variant":"b"}'; exit 0; fi
echo "unexpected: $*" >&2; exit 9
'''


@pytest.fixture
def fake(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "flagsmith").write_text(FAKE, encoding="utf-8", newline="\n")
    os.chmod(bin_dir / "flagsmith", 0o755)
    sys.path.insert(0, str(ROOT / "tests"))
    from test_skills import experiment, results  # the shapes Flagsmith returns, shared with the stop rule tests

    def run(script, *args, env_name="ulysses-demo", exp=None, res=None):
        (tmp_path / "experiment.json").write_text(json.dumps(exp or experiment()), encoding="utf-8")
        (tmp_path / "results.json").write_text(json.dumps(res or results(n=500, chance=0.9995)), encoding="utf-8")
        log = tmp_path / "calls.log"
        log.write_text("", encoding="utf-8")
        env = {**os.environ, "FAKE_DIR": tmp_path.as_posix(), "FAKE_ENV_NAME": env_name,
               "PYTHON": Path(sys.executable).as_posix(),
               "PATH": bin_dir.as_posix() + os.pathsep + os.environ.get("PATH", "")}
        if os.name == "nt":  # Git Bash rebuilds PATH from the Windows form; put the fake first in its own terms
            env["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")
        p = subprocess.run([BASH, (SCRIPTS / script).as_posix(), *args], capture_output=True, text=True,
                           env=env, timeout=120)
        return p, log.read_text(encoding="utf-8").splitlines()

    return run


def _writes(calls):
    return [c for c in calls if "/complete/" in c or "/start/" in c or " create " in f" {c} " or "-X POST" in c
            and "refresh" not in c]


@needs_bash
@pytest.mark.parametrize("script,args", [("complete.sh", ["7"]), ("start.sh", ["7"]),
                                         ("complete.sh", ["7", "--confirm-env", "Production "]),
                                         ("complete.sh", ["7", "--confirm-env", "yes"])])
def test_production_needs_the_typed_environment_name(fake, script, args):
    p, calls = fake(script, *args, env_name="Production")
    assert p.returncode == 3, p.stdout + p.stderr
    assert "REFUSED" in p.stdout and "production environment" in p.stdout
    assert _writes(calls) == [], calls


@needs_bash
def test_production_with_the_typed_name_completes_and_verifies(fake):
    p, calls = fake("complete.sh", "7", "--confirm-env", "Production", env_name="Production")
    assert p.returncode == 0, p.stdout + p.stderr
    assert any("/complete/" in c and "rollout_variant=10" in c for c in calls), calls
    assert "VERIFIED:" in p.stdout


@needs_bash
def test_complete_refuses_when_the_rule_has_not_fired(fake):
    from test_skills import results
    p, calls = fake("complete.sh", "7", res=results(n=500, chance=0.97))  # HOLD
    assert p.returncode == 3 and "REFUSED: the verdict is HOLD" in p.stdout, p.stdout + p.stderr
    assert not any("/complete/" in c for c in calls)


@needs_bash
def test_complete_takes_no_hand_picked_decision(fake):
    p, calls = fake("complete.sh", "7", "--variant", "bold")
    assert p.returncode != 0 and not any("/complete/" in c for c in calls)


@needs_bash
def test_look_builds_paths_without_double_slashes(fake):
    p, calls = fake("look.sh", "7")
    assert p.returncode == 0, p.stdout + p.stderr
    api = [c.split()[1] for c in calls if c.startswith("api ")]
    assert "api/v1/environments/envkey/experiments/7/results/refresh/" in api
    assert "api/v1/environments/envkey/experiments/7/" in api
    assert all("//" not in a and a.endswith("/") for a in api), api
    assert '"verdict":"SHIP"' in p.stdout and "NEXT:" in p.stdout


@needs_bash
def test_look_stops_on_zero_exposures(fake):
    from test_skills import experiment, results
    from test_skills import at
    exp = {**experiment(), "started_at": at(0)}
    exp["feature"]["name"] = "skill_cta"
    res = results(n=0, chance=None, refunds_ctw=None, requested=at(300), as_of=at(302))
    p, _ = fake("look.sh", "7", exp=exp, res=res)
    assert '"verdict":"NO_EXPOSURES"' in p.stdout, p.stdout + p.stderr
    assert "NEXT: STOP" in p.stdout and "skill_cta" in p.stdout


# ------------------------------------------------------------------------- the stop rule itself

def test_no_exposures_only_after_four_minutes():
    sys.path.insert(0, str(ROOT / "tests"))
    from test_skills import at, experiment, results
    sr = _stop_rule()
    exp = {**experiment(), "started_at": at(0)}
    early = sr.check(exp, results(n=0, chance=None, refunds_ctw=None, requested=at(60), as_of=at(62)))
    assert early["verdict"] == "COLLECTING"
    late = sr.check(exp, results(n=0, chance=None, refunds_ctw=None, requested=at(300), as_of=at(302)))
    assert late["verdict"] == "NO_EXPOSURES" and "check" in late["next"]
    some = sr.check(exp, results(n=30, chance=None, refunds_ctw=None, requested=at(300), as_of=at(302)))
    assert some["verdict"] == "COLLECTING"


def test_stop_rule_uses_only_the_standard_library():
    tree = ast.parse((SCRIPTS / "stop_rule.py").read_text(encoding="utf-8"))
    mods = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    mods |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    assert mods <= set(sys.stdlib_module_names), mods - set(sys.stdlib_module_names)
