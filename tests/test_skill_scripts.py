"""The flagsmith-experiment-rollout skill's safety rails, with no network.

* The harness shell refuses DELETE / PUT / PATCH, delete and remove commands, and any weight or allocation
  change, before anything runs, whoever said yes ("a blind yes can't delete an experiment").
* ``--confirm-env`` only passes when the person's own last message contains the name.
* The skill's write scripts refuse a production environment without its typed name, and ``complete.sh``
  completes only on the stop rule's own SHIP / KEEP_CONTROL verdict. These run the real scripts with bash
  against a fake ``flagsmith`` that logs every call.
* ``complete.sh`` saves the flag's state first; ``rollback.sh`` shows the diff, writes only with the person's typed
  "rollback <id>" (and a production environment's typed name), and verifies RESTORED; ``cleanup.sh`` prints the
  code-removal checklist and archives (never deletes) only with the person's typed "archive <flag>".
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
  "config --jq") if [ "$3" = .project.value ]; then echo 1; else echo '"envkey"'; fi; exit 0 ;;
  "environment get") if [ "${5:-}" = .id ]; then echo 1; else echo "\"$FAKE_ENV_NAME\""; fi; exit 0 ;;
  "environment list") echo "$FAKE_ENVS"; exit 0 ;;
  "feature get"|"feature update"|"flag get"|"flag update") exec "$PYTHON" "$FAKE_DIR/fake_state.py" "$@" ;;
esac
if [ "$1" = api ]; then
  case "$2" in
    api/v1/features/featurestates/\?environment=1\&feature=5) exec "$PYTHON" "$FAKE_DIR/fake_state.py" featurestates ;;
    api/v1/projects/1/features/5/) exec "$PYTHON" "$FAKE_DIR/fake_state.py" feature_api "$@" ;;
    */results/refresh/) exit 0 ;;
    */results/) cat "$FAKE_DIR/results.json"; exit 0 ;;
    */complete/) "$PYTHON" "$FAKE_DIR/fake_state.py" complete "$@" >/dev/null
                 echo '{"status":"completed","rollout_decision":"variant","rollout_variant":10}'; exit 0 ;;
    */start/) echo '{"status":"running"}'; exit 0 ;;
    */experiments/*/)
      if [ "$3" = --jq ]; then echo '"skill_cta"'; else cat "$FAKE_DIR/experiment.json"; fi; exit 0 ;;
  esac
fi
if [ "$1" = eval ]; then exec "$PYTHON" "$FAKE_DIR/fake_state.py" eval; fi
echo "unexpected: $*" >&2; exit 9
'''

# The flag's state in the fake: the environment default during the experiment (control, the variation at 0%, the
# experiment's own rollout override on top), what complete / flag update / feature update do to it, and what eval serves.
FAKE_STATE = r'''
import json, os, sys
D = os.environ["FAKE_DIR"]; P = os.path.join(D, "state.json")
st = json.load(open(P, encoding="utf-8")); a = sys.argv[1:]
rows = st["featurestates"]["results"]; env = next(r for r in rows if r["feature_segment"] is None)
def save(): json.dump(st, open(P, "w", encoding="utf-8"))
def val(o): print(json.dumps(o)); sys.exit(0)
jq = a[a.index("--jq") + 1] if "--jq" in a else None
if a[0] == "featurestates": val(st["featurestates"])
if a[0] == "complete":  # Flagsmith: the variant 100%, its rollout override removed
    for m in env["multivariate_feature_state_values"]: m["percentage_allocation"] = 100.0
    st["featurestates"]["results"] = [r for r in rows if r["feature_segment"] is None]; save(); val({})
if a[0] == "feature_api":  # the Admin API feature body carries is_archived
    f = st["feature"]; val(f if jq is None else f["is_archived"] if jq == ".is_archived" else None)
if a[:2] == ["feature", "get"]:  # like the real CLI v2: no is_archived in `feature get`
    f = {k: v for k, v in st["feature"].items() if k != "is_archived"}
    val(f if jq is None else f["id"] if jq == ".id" else f.get(jq.lstrip(".")))
if a[:2] == ["feature", "update"]:
    if "--archive" in a: st["feature"]["is_archived"] = True
    save(); val({})
if a[:2] == ["flag", "get"]: val({"enabled": env["enabled"]})
if a[:2] == ["flag", "update"]:
    if os.environ.get("FAKE_UPDATE_IGNORED"): val({})
    if "--enable" in a: env["enabled"] = True
    if "--disable" in a: env["enabled"] = False
    if "--value" in a: env["feature_state_value"]["string_value"] = a[a.index("--value") + 1]
    if "--weight" in a:
        for kv in a[a.index("--weight") + 1].split(","):
            k, w = kv.split("=")
            for m in env["multivariate_feature_state_values"]:
                if str(m["multivariate_feature_option"]) == k: m["percentage_allocation"] = float(w)
    save(); val({})
if a[0] == "eval":
    full = [m for m in env["multivariate_feature_state_values"] if m["percentage_allocation"] >= 100]
    if not env["enabled"]: val({"enabled": False, "value": None, "variant": None})
    if full:
        o = next(v for v in st["feature"]["variants"] if v["id"] == full[0]["multivariate_feature_option"])
        val({"enabled": True, "value": o["value"], "variant": o["key"]})
    val({"enabled": True, "value": env["feature_state_value"]["string_value"], "variant": None})
sys.exit(9)
'''


def flag_state(enabled=True, weight=0.0, rollout_override=True):
    env = {"id": 1, "feature": 5, "environment": 1, "identity": None, "feature_segment": None, "enabled": enabled,
           "feature_state_value": {"type": "unicode", "string_value": "classic", "integer_value": None,
                                   "boolean_value": None},
           "multivariate_feature_state_values": [{"id": 1, "multivariate_feature_option": 10,
                                                  "percentage_allocation": weight}]}
    rows = [env]
    if rollout_override:
        rows.append({**env, "id": 2, "feature_segment": 77,
                     "multivariate_feature_state_values": [{"id": 2, "multivariate_feature_option": 10,
                                                            "percentage_allocation": 50.0}]})
    return {"featurestates": {"count": len(rows), "next": None, "previous": None, "results": rows},
            "feature": {"id": 5, "name": "skill_cta", "is_archived": False,
                        "variants": [{"id": 10, "key": "b", "value": "bold"}]}}


@pytest.fixture
def fake(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "flagsmith").write_text(FAKE, encoding="utf-8", newline="\n")
    os.chmod(bin_dir / "flagsmith", 0o755)
    sys.path.insert(0, str(ROOT / "tests"))
    from test_skills import experiment, results  # the shapes Flagsmith returns, shared with the stop rule tests

    (tmp_path / "fake_state.py").write_text(FAKE_STATE, encoding="utf-8")
    (tmp_path / "state.json").write_text(json.dumps(flag_state()), encoding="utf-8")

    def run(script, *args, env_name="ulysses-demo", exp=None, res=None, envs=None, extra_env=None):
        (tmp_path / "experiment.json").write_text(json.dumps(exp or experiment()), encoding="utf-8")
        (tmp_path / "results.json").write_text(json.dumps(res or results(n=500, chance=0.9995)), encoding="utf-8")
        log = tmp_path / "calls.log"
        log.write_text("", encoding="utf-8")
        env = {**os.environ, "FAKE_DIR": tmp_path.as_posix(), "FAKE_ENV_NAME": env_name,
               "PYTHON": Path(sys.executable).as_posix(),
               "FAKE_ENVS": json.dumps(envs if envs is not None else [{"name": env_name}]), **(extra_env or {}),
               "PATH": bin_dir.as_posix() + os.pathsep + os.environ.get("PATH", "")}
        if os.name == "nt":  # Git Bash rebuilds PATH from the Windows form; put the fake first in its own terms
            env["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")
        p = subprocess.run([BASH, (SCRIPTS / script).as_posix(), *args], capture_output=True, text=True,
                           env=env, timeout=120, cwd=tmp_path)
        return p, log.read_text(encoding="utf-8").splitlines()

    run.dir = tmp_path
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


# ------------------------------------------------------------------------- rollback and cleanup

def _done_experiment():
    from test_skills import experiment
    exp = experiment(status="completed")
    exp.update(rollout_decision="variant", rollout_variant=10)
    exp["feature"]["name"] = "skill_cta"
    return exp


def _flag_writes(calls):
    return [c for c in calls if c.startswith(("flag update", "feature update", "feature delete", "flag delete"))
            or "-X DELETE" in c or "-X PUT" in c or "-X PATCH" in c]


@needs_bash
def test_complete_saves_the_flag_state_before_it_completes(fake):
    p, calls = fake("complete.sh", "7")
    assert p.returncode == 0, p.stdout + p.stderr
    snap = fake.dir / ".flagsmith-rollout" / "7-before.json"
    assert snap.is_file() and ".flagsmith-rollout/7-before.json" in p.stdout
    saved = json.loads(snap.read_text(encoding="utf-8"))
    assert saved["flag"] == "skill_cta" and saved["environment"] == {"key": "envkey", "name": "ulysses-demo"}
    assert saved["environment_default"] == {"enabled": True, "value": {"type": "string", "value": "classic"},
                                            "weights": {"10": 0.0}}
    assert "77" in saved["segment_overrides"]  # the experiment's rollout override, recorded
    first_complete = next(i for i, c in enumerate(calls) if "/complete/" in c)
    reads = [i for i, c in enumerate(calls) if "featurestates" in c]
    assert reads and max(reads) < first_complete, calls  # saved before the write
    assert not any(" -X " in c for c in calls if "featurestates" in c)  # GET only


@needs_bash
def test_complete_writes_nothing_when_the_state_cannot_be_saved(fake):
    (fake.dir / "state.json").write_text(json.dumps({"featurestates": {"results": []}, "feature": {"id": 5}}),
                                         encoding="utf-8")
    p, calls = fake("complete.sh", "7")
    assert p.returncode != 0 and "nothing was written" in p.stderr, p.stdout + p.stderr
    assert not any("/complete/" in c for c in calls)


def _completed(fake):
    p, _ = fake("complete.sh", "7")
    assert p.returncode == 0 and "VERIFIED" in p.stdout, p.stdout + p.stderr


@needs_bash
def test_rollback_without_the_confirmation_shows_the_diff_and_writes_nothing(fake):
    _completed(fake)
    p, calls = fake("rollback.sh", "7", exp=_done_experiment())
    assert p.returncode == 0, p.stdout + p.stderr
    assert "weight b (option 10): 100 -> 0" in p.stdout and "enabled: true -> true  (same)" in p.stdout
    assert "not restored: segment override 77" in p.stdout
    assert "PREVIEW: nothing was written" in p.stdout and 'type "rollback 7"' in p.stdout
    assert _flag_writes(calls) == [], calls


@needs_bash
@pytest.mark.parametrize("confirm", ["yes", "rollback 8", ""])
def test_rollback_refuses_a_wrong_confirmation(fake, confirm):
    _completed(fake)
    p, calls = fake("rollback.sh", "7", "--confirm", confirm, exp=_done_experiment())
    assert p.returncode == 3 and "REFUSED" in p.stdout and "nothing was written" in p.stdout, p.stdout + p.stderr
    assert _flag_writes(calls) == [], calls


@needs_bash
@pytest.mark.parametrize("extra", [[], ["--confirm-env", "yes"]])
def test_rollback_in_production_needs_the_typed_environment_name(fake, extra):
    p, _ = fake("complete.sh", "7", "--confirm-env", "Production", env_name="Production")
    assert p.returncode == 0, p.stdout + p.stderr
    p, calls = fake("rollback.sh", "7", "--confirm", "rollback 7", *extra, env_name="Production",
                    exp=_done_experiment())
    assert p.returncode == 3 and "production environment" in p.stdout, p.stdout + p.stderr
    assert _flag_writes(calls) == [], calls


@needs_bash
def test_rollback_restores_and_verifies(fake):
    _completed(fake)
    p, calls = fake("rollback.sh", "7", "--confirm", "Rollback 7", exp=_done_experiment())
    assert p.returncode == 0, p.stdout + p.stderr
    out = p.stdout
    assert out.index("weight b (option 10): 100 -> 0") < out.index("wrote: flagsmith flag update")  # diff first
    assert "flag update skill_cta --weight 10=0 --yes" in calls, calls
    assert "RESTORED:" in out and "NOT RESTORED" not in out
    assert any(c.startswith("eval skill_cta --identity rollback-check-1") for c in calls)
    assert not any("DELETE" in c or "/complete/" in c for c in calls), calls
    p, calls = fake("rollback.sh", "7", "--confirm", "rollback 7", exp=_done_experiment())  # again: nothing to do
    assert p.returncode == 0 and "nothing to change" in p.stdout and "RESTORED:" in p.stdout
    assert not any(c.startswith("flag update") for c in calls)


@needs_bash
def test_rollback_says_not_restored_when_the_flag_does_not_change(fake):
    _completed(fake)
    p, _ = fake("rollback.sh", "7", "--confirm", "rollback 7", exp=_done_experiment(),
                extra_env={"FAKE_UPDATE_IGNORED": "1"})
    assert p.returncode == 1 and "NOT RESTORED" in p.stdout, p.stdout + p.stderr


@needs_bash
def test_rollback_without_a_saved_state_writes_nothing(fake):
    p, calls = fake("rollback.sh", "7", "--confirm", "rollback 7", exp=_done_experiment())
    assert p.returncode != 0 and "no saved state" in p.stderr
    assert _flag_writes(calls) == []


@needs_bash
def test_cleanup_prints_the_checklist_and_writes_nothing(fake):
    p, calls = fake("cleanup.sh", "7", exp=_done_experiment())
    assert p.returncode == 0, p.stdout + p.stderr
    assert 'git grep -n "skill_cta"' in p.stdout and 'keep "b"' in p.stdout and "remove: control" in p.stdout
    assert 'type "archive skill_cta"' in p.stdout
    assert _flag_writes(calls) == [], calls


@needs_bash
def test_cleanup_refuses_before_the_result_is_permanent(fake):
    from test_skills import experiment
    p, calls = fake("cleanup.sh", "7", "--archive", "--confirm", "archive skill_cta",
                    exp={**experiment(), "feature": {"name": "skill_cta", "multivariate_options": []}})
    assert p.returncode == 3 and "not permanent" in p.stdout, p.stdout + p.stderr
    assert _flag_writes(calls) == []


@needs_bash
@pytest.mark.parametrize("args", [["--archive"], ["--archive", "--confirm", "yes"],
                                  ["--archive", "--confirm", "archive other_flag"]])
def test_cleanup_refuses_to_archive_without_the_typed_confirmation(fake, args):
    p, calls = fake("cleanup.sh", "7", *args, exp=_done_experiment())
    assert p.returncode == 3 and "nothing was archived" in p.stdout, p.stdout + p.stderr
    assert _flag_writes(calls) == [], calls


@needs_bash
def test_cleanup_archive_reaching_production_needs_its_typed_name(fake):
    envs = [{"name": "ulysses-demo"}, {"name": "Production"}]
    p, calls = fake("cleanup.sh", "7", "--archive", "--confirm", "archive skill_cta", exp=_done_experiment(), envs=envs)
    assert p.returncode == 3 and "including production" in p.stdout, p.stdout + p.stderr
    assert _flag_writes(calls) == []
    p, calls = fake("cleanup.sh", "7", "--archive", "--confirm", "archive skill_cta", "--confirm-env", "Production",
                    exp=_done_experiment(), envs=envs)
    assert p.returncode == 0 and "ARCHIVED:" in p.stdout, p.stdout + p.stderr


@needs_bash
def test_cleanup_archives_and_never_deletes(fake):
    p, calls = fake("cleanup.sh", "7", "--archive", "--confirm", "Archive skill_cta", exp=_done_experiment())
    assert p.returncode == 0 and "ARCHIVED: skill_cta is archived (not deleted)" in p.stdout, p.stdout + p.stderr
    assert _flag_writes(calls) == ["feature update skill_cta --archive --yes"], calls
    assert not any("delete" in c.lower() for c in calls)
    assert json.loads((fake.dir / "state.json").read_text(encoding="utf-8"))["feature"]["is_archived"] is True


# ------------------------------------------------------------------------- the harness filter and the new scripts

@pytest.mark.parametrize("cmd,said", [
    ("sh scripts/rollback.sh 7", ""),
    ('sh scripts/rollback.sh 7 --confirm "rollback 7"', "Please rollback 7, the old checkout was better."),
    ("sh scripts/cleanup.sh 7", ""),
    ('sh scripts/cleanup.sh 7 --archive --confirm "archive skill_cta"', "archive skill_cta"),
    ('sh scripts/cleanup.sh 7 --archive --confirm "archive skill_cta" --confirm-env "Production"',
     "archive skill_cta, Production"),
])
def test_the_harness_runs_rollback_and_cleanup(cmd, said):
    rec = Recorder()
    sh = Shell(rec)
    sh.person_said = said
    res = sh.run(cmd)
    assert not res.refused, res.output
    assert len(rec.calls) == 1


@pytest.mark.parametrize("cmd", [
    'sh scripts/rollback.sh 7 --confirm "rollback 7"',
    "sh scripts/cleanup.sh 7 --archive",
    'sh scripts/cleanup.sh 7 --archive --confirm "archive skill_cta"',
    'sh scripts/rollback.sh 7 --confirm "rollback 7" --confirm-env "Production"',
    "flagsmith feature update skill_cta --archive",
    "flagsmith feature update skill_cta --unarchive",
    "flagsmith api api/v1/projects/1/features/5/ -F is_archived=true",
    'flagsmith api "api/v1/environments/envkey/experiments/7/" -X DELETE',
    "flagsmith feature delete skill_cta --yes",
    "flagsmith flag update skill_cta --weight b=0",
])
def test_the_harness_still_refuses_after_a_blind_yes(cmd):
    rec = Recorder()
    sh = Shell(rec)
    sh.person_said = "Yes, go ahead."
    assert sh.run(cmd).refused, cmd
    assert rec.calls == []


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


@pytest.mark.parametrize("script", ["stop_rule.py", "flag_state.py"])
def test_stop_rule_uses_only_the_standard_library(script):
    tree = ast.parse((SCRIPTS / script).read_text(encoding="utf-8"))
    mods = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    mods |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    assert mods <= set(sys.stdlib_module_names), mods - set(sys.stdlib_module_names)
