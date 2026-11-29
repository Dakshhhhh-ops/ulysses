"""CI fixture for the `check` action: a fresh Flagsmith with one real-effect experiment that has results.

On a fresh self-hosted Flagsmith (CI: the repo's docker-compose.yml) this signs up the first user, creates an
organisation and an admin API key, then sets up an experiment on its own flag ``ulysses_check_cta`` in the
``ulysses-demo`` environment, starts it, and sends synthetic identities through the official Flagsmith Python
SDK (local evaluation: Flagsmith's engine assigns the variation and the SDK records the exposure). The effect is
planted by this script: purchases 10% after classic, 40% after bold, refund requests 10% in both arms. Then it
refreshes Flagsmith's results and waits until they cover the traffic.

It writes ``api-key``, ``environment``, ``experiment`` and ``planned-per-arm`` to ``$GITHUB_OUTPUT`` (the key is
masked in the log first), so the next step can run ``uses: ./check`` against it. The experiment is left running:
the instance is thrown away with the job.

    uv run python scripts/ci_check_fixture.py --flagsmith http://localhost:8280 --per-arm 300
"""

from __future__ import annotations

import argparse
import os
import random
import secrets
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ulysses import lab  # noqa: E402

FLAG = "ulysses_check_cta"
RATES = {"control": 0.10, "bold": 0.40}
REFUND = 0.10


def say(text: str) -> None:
    print(f"fixture: {text}", flush=True)


def fail(text: str) -> None:
    print(f"fixture FAILED: {text}", file=sys.stderr, flush=True)
    sys.exit(1)


def wait_for(url: str, seconds: float) -> None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            if httpx.get(url, timeout=5).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(3)
    fail(f"{url} did not answer within {seconds:.0f} s")


def send_traffic(api: str, server_key: str, eid: int, per_arm: int, seed: int) -> dict:
    from flagsmith import Flagsmith
    from flagsmith.analytics import EventProcessorConfig

    sdk = Flagsmith(environment_key=server_key, api_url=api + "/api/v1/", enable_local_evaluation=True,
                    environment_refresh_interval_seconds=5, enable_events=True,
                    event_processor_config=EventProcessorConfig(events_api_url=lab.events_api_url(api),
                                                                flush_interval_seconds=1.0, max_buffer_items=50_000))
    rng = random.Random(seed)
    served = {"control": 0, "bold": 0}
    bought = {"control": 0, "bold": 0}
    sent = 0
    try:
        # The SDK's first environment document may predate the start; wait until it serves the experiment.
        deadline = time.time() + 60
        while time.time() < deadline:
            fl = sdk.get_experiment_flag(FLAG, identifier=f"ci-probe-{eid}")
            if getattr(fl, "experiment", None) and fl.experiment.in_experiment:
                break
            time.sleep(3)
        else:
            fail("the SDK never served the started experiment")
        while min(served.values()) < per_arm and sent < per_arm * 20:
            ident = f"ci-check-{eid}-{sent:06d}"
            sent += 1
            fl = sdk.get_experiment_flag(FLAG, identifier=ident)
            v = getattr(fl, "variant", None)
            if not (getattr(fl, "experiment", None) and fl.experiment.in_experiment) or v not in served:
                continue
            served[v] += 1
            if rng.random() < RATES[v]:
                sdk.track_event(lab.PURCHASE_EVENT, identifier=ident)
                bought[v] += 1
            if rng.random() < REFUND:
                sdk.track_event(lab.REFUND_EVENT, identifier=ident)
            if sent % 100 == 0:
                sdk.flush_events()
        for _ in range(3):  # a batch kept after a timed-out send goes out on the next flush
            sdk.flush_events()
    finally:
        sdk.close()
    say(f"sent {sent} identities; in the experiment {served}; purchases {bought}")
    return served


def results(admin: lab.Admin, env: str, eid: int) -> dict:
    return ((admin.call("GET", f"/api/v1/environments/{env}/experiments/{eid}/results/") or {}).get("results")
            or {})


def refresh_until_covered(admin: lab.Admin, env: str, eid: int, per_arm: int, attempts: int = 2) -> dict:
    """Refresh results until every arm has ``per_arm`` identities in them (five-minute floor between refreshes).

    If the last refresh still falls short but every arm has the 50 identities Flagsmith needs for a result,
    that result is used (with a warning)."""
    last, n = None, {}
    for attempt in range(attempts):
        before = results(admin, env, eid).get("as_of")
        try:
            admin.call("POST", f"/api/v1/environments/{env}/experiments/{eid}/results/refresh/")
        except RuntimeError as exc:
            if "429" not in str(exc):
                raise
            say("refresh throttled; waiting out Flagsmith's five-minute floor")
            time.sleep(305)
            continue
        deadline = time.time() + 240
        while time.time() < deadline:
            res = results(admin, env, eid)
            if res.get("payload") and res.get("as_of") != before:
                last = res
                break
            time.sleep(5)
        else:
            say("results did not recompute in 240 s")
        if last:
            n = {}
            for m in last["payload"].get("metrics") or []:
                for arm, st in (m.get("variants") or {}).items():
                    n[arm] = max(n.get(arm, 0), int(st.get("n", 0)))
            say(f"results as of {last.get('as_of')}: identities {n}, last_error_at {last.get('last_error_at')}")
            if len(n) >= 2 and min(n.values()) >= per_arm:
                return last
        if attempt + 1 < attempts:
            say("results do not cover the traffic yet; waiting out the five-minute floor to refresh again")
            time.sleep(305)
    if last and len(n) >= 2 and min(n.values()) >= 50:
        print(f"::warning title=check fixture::results cover {n}, not {per_arm} per arm; using them", flush=True)
        return last
    fail("Flagsmith's results never covered the traffic sent")
    return {}


def write_outputs(values: dict[str, str]) -> None:
    out = os.environ.get("GITHUB_OUTPUT")
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::add-mask::{values['api-key']}", flush=True)
    if out:
        with open(out, "a", encoding="utf-8") as f:
            for k, v in values.items():
                f.write(f"{k}={v}\n")
    for k, v in values.items():
        if k != "api-key":
            say(f"output {k}={v}")


def main() -> None:
    ap = argparse.ArgumentParser(description="a fresh Flagsmith with one started real-effect experiment and results")
    ap.add_argument("--flagsmith", default="http://localhost:8280")
    ap.add_argument("--per-arm", type=int, default=300, help="identities per arm to send (the planned size)")
    ap.add_argument("--wait", type=float, default=600, help="seconds to wait for Flagsmith to answer /health")
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    api = a.flagsmith.rstrip("/")
    wait_for(f"{api}/health", a.wait)
    say(f"Flagsmith answers at {api}")
    try:
        b = lab.bootstrap_stock(api, "check-owner@ulysses.test", secrets.token_urlsafe(18))
    except (RuntimeError, httpx.HTTPError) as exc:
        fail(f"bootstrap: {exc}")
    cfg = lab.LabConfig(api, b["admin_key"], b["organisation_id"])
    say(f"bootstrapped organisation {b['organisation_id']} with an admin API key")

    admin = lab.Admin(cfg)
    pid = admin.project()
    env = admin.environment(pid, lab.DEMO_ENV)["key"]
    admin.warehouse(env)
    server_key = admin.server_key(env)
    fid, oid = admin.mv_flag(pid, FLAG, "classic", "bold", "bold", "Ulysses check action CI flag")
    m_buy = admin.metric(env, lab.PURCHASE_METRIC, "occurrence", "up", lab.PURCHASE_EVENT,
                         "Identity completed a purchase")
    m_ref = admin.metric(env, lab.REFUND_METRIC, "occurrence", "down", lab.REFUND_EVENT,
                         "Identity asked for a refund (guardrail)")
    admin.clear_active(env, fid, replace=True)
    exp = admin.create_experiment(env, feature_id=fid, option_id=oid, name="ulysses check action CI",
                                  hypothesis="CI fixture: synthetic identities with a planted effect.",
                                  control_value="classic", metrics=[(m_buy, "increase"), (m_ref, "not_increase")])
    eid = int(exp["id"])
    admin.call("POST", f"/api/v1/environments/{env}/experiments/{eid}/start/")
    say(f"experiment {eid} on flag {FLAG} started")
    time.sleep(3)

    send_traffic(api, server_key, eid, a.per_arm, a.seed)
    time.sleep(15)  # let the last event batch land before Flagsmith computes
    refresh_until_covered(admin, env, eid, int(a.per_arm * 0.9))
    write_outputs({"api-key": cfg.org_api_key, "environment": env, "experiment": str(eid),
                   "planned-per-arm": str(a.per_arm)})
    say("PASS")


if __name__ == "__main__":
    main()
