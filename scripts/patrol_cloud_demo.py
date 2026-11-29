"""Stage an experiment for `ulysses patrol` on a real Flagsmith (Cloud or self-hosted). Setup tooling only.

This plays the experiment owner, not patrol: it creates the flag ``ulysses_patrol_cta`` (control "classic",
variation "bold") and an experiment on it with the purchase goal metric, starts it, sends synthetic
identities through Flagsmith's Python SDK (purchase 10% after classic, 18% after bold by default), and asks
Flagsmith to recompute the results, the way the dashboard's refresh button does. Patrol itself never
does any of that.

    uv run python scripts/patrol_cloud_demo.py setup   --per-arm 300   # create, start, traffic, refresh
    uv run python scripts/patrol_cloud_demo.py traffic --per-arm 800   # more identities, refresh again
    uv run python scripts/patrol_cloud_demo.py complete                # end it, keeping control

Key: ``--org-key-env`` names the variable holding an organisation admin API key, read from the environment
or the git-ignored ``.env.local`` / ``.env``; it is never printed. State: ``.run/patrol-cloud.json``.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ulysses import lab  # noqa: E402

STATE = ROOT / ".run" / "patrol-cloud.json"
FLAG = "ulysses_patrol_cta"


def _key(var: str) -> str:
    if os.environ.get(var):
        return os.environ[var]
    for f in (ROOT / ".env.local", ROOT / ".env"):
        if f.exists():
            for line in f.read_text(encoding="utf-8").splitlines():
                k, sep, v = line.partition("=")
                if sep and k.strip() == var:
                    return v.strip()
    raise SystemExit(f"{var} is not set (environment, .env.local or .env)")


def _state() -> dict:
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def _save(d: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(d, indent=2))


def _admin(a) -> tuple[lab.Admin, dict]:
    st = _state()
    cfg = lab.LabConfig(a.flagsmith.rstrip("/"), _key(a.org_key_env), a.organisation or st.get("organisation", 0),
                        a.project or st.get("project_id"))
    return lab.Admin(cfg), st


def _wait_results(admin: lab.Admin, env: str, exp: int, before: str | None, timeout: float = 240) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = admin.call("GET", f"/api/v1/environments/{env}/experiments/{exp}/results/")
        res = (r or {}).get("results") or {}
        if res.get("payload") and res.get("as_of") != before:
            return res
        time.sleep(5)
    raise SystemExit("Flagsmith did not recompute the results in time; run `traffic --per-arm 0` to refresh again")


def _traffic(admin: lab.Admin, st: dict, per_arm: int, p_classic: float, p_bold: float, seed: int) -> None:
    from flagsmith import Flagsmith
    from flagsmith.analytics import EventProcessorConfig

    sdk = Flagsmith(environment_key=st["server_key"], api_url=admin.cfg.api_url + "/api/v1/",
                    enable_local_evaluation=True, environment_refresh_interval_seconds=30, enable_events=True,
                    event_processor_config=EventProcessorConfig(events_api_url=lab.events_api_url(admin.cfg.api_url),
                                                                flush_interval_seconds=1.0, max_buffer_items=50_000))
    time.sleep(3)
    rng = random.Random(seed + st.get("sent", 0))
    served = st.setdefault("served", {"control": 0, "bold": 0})
    guard = 0
    while min(served.values()) < per_arm and guard < per_arm * 20:
        ident = f"patrol-{st['experiment_id']}-{st.get('sent', 0):06d}"
        st["sent"] = st.get("sent", 0) + 1
        guard += 1
        fl = sdk.get_experiment_flag(FLAG, identifier=ident)
        v = getattr(fl, "variant", None)
        if not (getattr(fl, "experiment", None) and fl.experiment.in_experiment) or v not in served:
            continue
        served[v] += 1
        if rng.random() < (p_bold if v == "bold" else p_classic):
            sdk.track_event(lab.PURCHASE_EVENT, identifier=ident)
        if st["sent"] % 200 == 0:
            sdk.flush_events()
    for _ in range(3):
        sdk.flush_events()
    print(f"served so far: {served}")
    time.sleep(10)


def _refresh(admin: lab.Admin, st: dict) -> None:
    env, exp = st["environment_key"], st["experiment_id"]
    before = ((admin.call("GET", f"/api/v1/environments/{env}/experiments/{exp}/results/") or {}).get("results")
              or {}).get("as_of")
    for i in range(8):
        try:
            admin.call("POST", f"/api/v1/environments/{env}/experiments/{exp}/results/refresh/")
            break
        except RuntimeError as exc:
            if "429" not in str(exc):
                raise
            print("refresh throttled (Flagsmith allows one per 5 minutes); waiting 60s")
            time.sleep(60)
    res = _wait_results(admin, env, exp, before)
    for m in res["payload"].get("metrics") or []:
        for arm, v in (m.get("variants") or {}).items():
            print(f"metric {m.get('metric_id')} {arm}: n={v.get('n')} sum={v.get('sum')}")
        for arm, inf in (m.get("inferences") or {}).items():
            print(f"metric {m.get('metric_id')} {arm}: chance_to_win={inf.get('chance_to_win')}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["setup", "traffic", "complete"])
    ap.add_argument("--flagsmith", default="https://api.flagsmith.com")
    ap.add_argument("--org-key-env", default="FLAGSMITH_CLOUD_ADMIN_KEY")
    ap.add_argument("--organisation", type=int)
    ap.add_argument("--project", type=int)
    ap.add_argument("--environment", default=lab.DEMO_ENV, help="environment name (created if missing)")
    ap.add_argument("--per-arm", type=int, default=300)
    ap.add_argument("--classic", type=float, default=0.10)
    ap.add_argument("--bold", type=float, default=0.18)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    admin, st = _admin(a)
    if a.step == "setup":
        pid = admin.project()
        env = admin.environment(pid, a.environment)
        admin.warehouse(env["key"])
        fid, oid = admin.mv_flag(pid, FLAG, "classic", "bold", "bold",
                                 "Ulysses patrol demo: a checkout call-to-action under experiment")
        m_buy = admin.metric(env["key"], lab.PURCHASE_METRIC, "occurrence", "up", lab.PURCHASE_EVENT,
                             "Identity completed a purchase")
        admin.clear_active(env["key"], fid, replace=True)
        e = admin.create_experiment(env["key"], feature_id=fid, option_id=oid, name="ulysses patrol demo",
                                    hypothesis="Bold raises purchases. Synthetic identities (patrol demo).",
                                    control_value="classic", metrics=[(m_buy, "increase")])
        admin.call("POST", f"/api/v1/environments/{env['key']}/experiments/{e['id']}/start/")
        st = {"organisation": admin.cfg.organisation_id, "project_id": pid, "environment_key": env["key"],
              "environment_id": env["id"], "server_key": admin.server_key(env["key"]), "feature_id": fid,
              "experiment_id": int(e["id"]), "sent": 0}
        _save(st)
        print(f"project {pid}, environment {a.environment}, flag {FLAG}, experiment {e['id']} running")
        time.sleep(5)
    if a.step in ("setup", "traffic"):
        if a.per_arm:
            _traffic(admin, st, a.per_arm, a.classic, a.bold, a.seed)
            _save(st)
        _refresh(admin, st)
    if a.step == "complete":
        admin.call("POST", f"/api/v1/environments/{st['environment_key']}/experiments/{st['experiment_id']}/complete/",
                   json={"rollout_decision": "control"})
        print(f"experiment {st['experiment_id']} completed, control kept")


if __name__ == "__main__":
    main()
