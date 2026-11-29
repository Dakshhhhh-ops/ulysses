"""One live run whose owner is a real person in their own browser. No stand-in signs for the owner.

``scripts/judge_demo.py`` starts ``scripts/human_stand_in.py`` to play the owner's two taps. This script runs
the same pieces without it: the contract service, the demo shop with simulated visitors and the scripted agent
over MCP, against an organisation you already have (``--org-key-env``, as in judge_demo). The owner, ``maya``:

1. opens the enrolment link and makes a passkey (Windows Hello, Touch ID, a phone or a security key);
2. opens the signing link the agent's draft produces and signs the contract with that passkey;
3. when the rule fires, opens the card and taps confirm with the passkey.

Only the real-effect experiment runs (one contract, one tap). The second signer ``sam`` is registered with an
encrypted key file, as in the judge demo; he signs nothing, since nothing is amended. The service is served on
``http://localhost:<port>`` (a secure context, so WebAuthn works) and the passkey is bound to that origin.

The links go to ``.run/real-owner-links.json`` as they appear. Each one waits ``--wait-minutes`` (60) for the
owner; then the run stops. At the end it writes ``.run/real-owner-timings.json`` (durations only) from the
service's store, and, from the service's access log as this script saw it, when each page was first opened.

    FLAGSMITH_ADMIN_KEY=... uv run python scripts/real_owner_run.py --flagsmith http://localhost:8000 \\
        --org-key-env FLAGSMITH_ADMIN_KEY --organisation 5 [--port 8250] [--shop-port 8251] [--bold 0.22]
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
RUN = ROOT / ".run"
STATE = RUN / "real-owner.env"
DB = ".run/real-owner.db"
LINKS = RUN / "real-owner-links.json"
PAGES = RUN / "real-owner-pages.jsonl"  # first opens of the owner's pages, local only (git-ignored)
TIMINGS = RUN / "real-owner-timings.json"
KEYS = Path.home() / ".ulysses" / "real-owner" / hashlib.sha256(str(ROOT).encode()).hexdigest()[:10]
OWNER = "maya"

spec = importlib.util.spec_from_file_location("judge_demo", ROOT / "scripts" / "judge_demo.py")
jd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(jd)
step, stop = jd.step, jd.stop

ACCESS = re.compile(r'"(GET|POST) (/(?:sign|card|enrol)/[^/?\s"]+|/human/(?:sign|confirm|enrol-passkey))[^"]*" (\d{3})')


def links_write(**kw) -> None:
    cur = json.loads(LINKS.read_text(encoding="utf-8")) if LINKS.exists() else {}
    cur.update(kw)
    LINKS.write_text(json.dumps(cur, indent=2), encoding="utf-8")


def watch_service(proc: subprocess.Popen, log) -> None:
    """Pass the service's output through and note when each owner page is requested (no query strings kept)."""
    for line in proc.stdout:  # type: ignore[union-attr]
        m = ACCESS.search(line)
        if m:
            path = m.group(2)
            if path.startswith("/enrol/"):
                path = "/enrol/<token>"
            log.write(json.dumps({"at": time.time(), "method": m.group(1), "path": path,
                                  "status": int(m.group(3))}) + "\n")
            log.flush()
        sys.stdout.write(re.sub(r"(cap|token)=[^&\s\"]+", r"\1=<redacted>", line))
        sys.stdout.flush()


def wait_for(what: str, test, minutes: float, every: float = 3.0, alive=()) -> object:
    end = time.time() + minutes * 60
    while time.time() < end:
        for p in alive:
            if p.poll() is not None:
                stop(f"a process stopped (exit {p.returncode}) while waiting for {what}")
        out = test()
        if out:
            return out
        time.sleep(every)
    stop(f"the owner did not {what} within {minutes:g} minutes")


def setup_demo(operator: dict, passphrase: str) -> dict:
    """The real-effect experiment only, and sam's key file. Maya is not registered: she enrols a passkey."""
    code = f"""
import json, os, sys, time
sys.path.insert(0, {str(ROOT / 'src')!r})
from ulysses import lab, signing
from ulysses.store import Store
cfg = lab.LabConfig.from_env()
demo = lab.setup_demo(cfg)
store = Store(os.environ['ULYSSES_DB'])
out = lab.new_demo_experiment(cfg, 'ulysses checkout cta (real owner)',
    'The bold call to action raises purchases without raising refund requests.', which='cta', replace=True,
    governed=set(), announce=lambda c: print('about to clear experiment', c['id'], '(was', c['was'] + '):', c['action']))
for c in out['cleared']:
    print(out['flag'] + ': experiment', c['id'], '(was', c['was'] + ')', c['action'])
path = signing.key_path('sam')
pw = os.environ['ULYSSES_KEY_PASSPHRASE_SAM']
kp = signing.load_keypair('sam', passphrase=pw) if path.exists() else signing.Keypair.generate()
if not path.exists():
    signing.save_keypair('sam', kp, passphrase=pw)
store.add_signer('sam', kp.public, time.time())
d = {{'environment': demo['environment_key'], 'project_id': demo['project_id'], 'experiment_id': out['experiment_id'],
     'flag': demo['flag'], 'experiments': {{'cta': {{'id': out['experiment_id'], 'flag': demo['flag'],
     'kind': 'real effect (simulated visitors)'}}}}, 'owner': {OWNER!r}, 'second_signer': 'sam'}}
open({str(RUN / 'demo.json')!r}, 'w').write(json.dumps(d, indent=2))
print('experiment', out['experiment_id'], 'created; sam registered; owner {OWNER} enrols a passkey')
"""
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                       env={**operator, "ULYSSES_KEY_PASSPHRASE_SAM": passphrase, "PYTHONPATH": str(ROOT / "src")})
    if r.returncode != 0:
        stop("demo setup failed")
    return json.loads((RUN / "demo.json").read_text())


def first_open(pages: list[dict], prefix: str, after: float) -> float | None:
    from urllib.parse import unquote

    hits = [p["at"] for p in pages if p["method"] == "GET" and unquote(p["path"]).startswith(prefix) and p["at"] >= after
            and p["status"] == 200]
    return min(hits) if hits else None


def measure(store_path: Path, enrol_issued: float) -> dict:
    """Durations only, from the store (and the access log this script kept). No clock time is written."""
    from ulysses.store import Store

    st = Store(store_path)
    pages = [json.loads(x) for x in PAGES.read_text(encoding="utf-8").splitlines()] if PAGES.exists() else []
    row = next(r for r in st.all_contracts() if r["experiment_id"])
    h = row["hash"]
    sig = st.signatures(h)["owner"]
    signer = st.signer(OWNER)
    props = st.proposals_for(h)
    p = props[-1]
    looks = [lk for lk in st.looks(row["environment"], row["experiment_id"]) if lk["contract_hash"] == h]
    counted = [lk for lk in looks if lk["counted"]]
    starts = [a for a in _actions(st, h) if a["kind"] == "start"]
    completes = [a for a in _actions(st, h) if a["kind"] == "complete"]
    enrol_open = first_open(pages, "/enrol/", enrol_issued)
    sign_open = first_open(pages, f"/sign/{h}", row["created_at"])
    card_open = first_open(pages, "/card/", p["created_at"])
    t_start = starts[0]["at"] if starts else sig["received_at"]
    t_end = completes[-1]["at"] if completes else p["updated_at"]

    def d(a, b):
        return None if a is None or b is None else round(b - a, 1)

    out = {
        "owner": OWNER,
        "owner_key_kind": signer["public_key"].split(":", 1)[0],
        "owner_actions": 3,  # enrol a passkey, sign the contract, tap confirm
        "enrol": {"link_issued_to_page_open_s": d(enrol_issued, enrol_open),
                  "page_open_to_passkey_registered_s": d(enrol_open, signer["added_at"]),
                  "link_issued_to_passkey_registered_s": d(enrol_issued, signer["added_at"])},
        "sign": {"signature_kind": sig["signature"].split(":", 1)[0],
                 "link_issued_to_page_open_s": d(row["created_at"], sign_open),
                 "page_open_to_verified_signature_s": d(sign_open, sig["received_at"]),
                 "link_issued_to_verified_signature_s": d(row["created_at"], sig["received_at"])},
        "tap": {"signature_kind": (p["confirm_signature"] or "").split(":", 1)[0],
                "link_issued_to_page_open_s": d(p["created_at"], card_open),
                "page_open_to_verified_tap_s": d(card_open, p["updated_at"] if p["state"] != "pending" else None),
                "link_issued_to_verified_tap_s": d(p["created_at"], p["updated_at"]),
                "action": p["action"], "outcome": p["outcome"], "state": p["state"]},
        "experiment": {"started_to_fired_s": d(t_start, p["created_at"]),
                       "started_to_completed_s": d(t_start, t_end),
                       "looks_total": len(looks), "looks_counted": len(counted),
                       "looks_owner_did_not_read": max(len(counted) - 1, 0)},
    }
    hands = [out["enrol"]["page_open_to_passkey_registered_s"], out["sign"]["page_open_to_verified_signature_s"],
             out["tap"]["page_open_to_verified_tap_s"]]
    out["owner_hands_on_after_enrolment_s"] = round(hands[1] + hands[2], 1) if None not in hands[1:] else None
    out["owner_hands_on_s"] = round(sum(x for x in hands if x is not None), 1) if all(
        x is not None for x in hands) else None
    return out


def _actions(st, h: str) -> list[dict]:
    import sqlite3

    with sqlite3.connect(st.path) as c:
        c.row_factory = sqlite3.Row
        return [dict(r) for r in c.execute("SELECT * FROM actions WHERE contract_hash = ? ORDER BY at", (h,))]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--flagsmith", required=True)
    ap.add_argument("--org-key-env", required=True)
    ap.add_argument("--organisation", type=int, required=True)
    ap.add_argument("--project", type=int)
    ap.add_argument("--port", type=int, default=8250)
    ap.add_argument("--shop-port", type=int, default=8251)
    ap.add_argument("--bold", type=float, default=0.22, help="purchase rate after bold (classic 0.10)")
    ap.add_argument("--visitors-per-minute", type=float, default=90)
    ap.add_argument("--wait-minutes", type=float, default=60)
    ap.add_argument("--measure-only", action="store_true", help="recompute the timings from a finished run")
    a = ap.parse_args()
    RUN.mkdir(exist_ok=True)
    if a.measure_only:
        info = json.loads(LINKS.read_text(encoding="utf-8"))
        out = measure(ROOT / DB, info["_enrol_issued"])
        TIMINGS.write_text(json.dumps(out, indent=2), encoding="utf-8")
        print(json.dumps(out, indent=2))
        return
    api = a.flagsmith.rstrip("/")
    for label, port in (("contract service", a.port), ("demo shop", a.shop_port)):
        if not jd.port_free(port):
            stop(f"port {port} for the {label} is in use")
    key = jd.resolve_org_key(a.org_key_env)
    if not key:
        stop(f"{a.org_key_env} is not set")
    if not jd.org_key_works(api, key, a.organisation):
        stop(f"the key in {a.org_key_env} cannot read organisation {a.organisation} on {api}")
    origin = f"http://localhost:{a.port}"
    # A fresh store and fresh signers every time: the passkey is enrolled into this run's store.
    shutil.rmtree(KEYS, ignore_errors=True)
    (ROOT / DB).unlink(missing_ok=True)
    for f in (LINKS, PAGES, TIMINGS, RUN / "agent-session-result.json"):
        f.unlink(missing_ok=True)
    vals = {
        "FLAGSMITH_API_URL": api, "FLAGSMITH_ORGANISATION_ID": str(a.organisation),
        "FLAGSMITH_PROJECT_ID": str(a.project) if a.project else "", "FLAGSMITH_ADMIN_KEY_ENV": a.org_key_env,
        "ULYSSES_AGENT_TOKEN": secrets.token_urlsafe(24), "ULYSSES_PUBLIC_URL": origin,
        "ULYSSES_WEBAUTHN_ORIGIN": origin, "ULYSSES_WEBHOOK_URL": "",
        "ULYSSES_WEBHOOK_SECRET": secrets.token_urlsafe(32), "ULYSSES_DB": DB,
        "ULYSSES_KEY_DIR": str(KEYS / "keys"),
        # The owner has --wait-minutes to open each link; the enrolment link lasts as long.
        "ULYSSES_ENROL_TTL_SECONDS": str(int(a.wait_minutes * 60)),
    }
    STATE.write_text("".join(f"{k}={v}\n" for k, v in vals.items()), encoding="utf-8")  # no key in it
    # This process mints the owner's links too; local_service reads the link lifetimes from the environment.
    os.environ["ULYSSES_ENROL_TTL_SECONDS"] = vals["ULYSSES_ENROL_TTL_SECONDS"]
    hidden = ("GEMINI_API_KEY", "ANTHROPIC_API_KEY", *jd.OPENAI_KEY_VARS, a.org_key_env)
    operator = {**{k: v for k, v in os.environ.items() if k not in hidden}, **vals, "FLAGSMITH_ADMIN_KEY": key}
    py = sys.executable
    step("creating demo flags and metrics (no audit webhook: nothing public to reach)")
    if subprocess.run(jd.lab_setup_command(py, STATE, True, None), cwd=ROOT,
                      env={**operator, "PYTHONPATH": str(ROOT / "src")}).returncode != 0:
        stop("ulysses lab setup failed")
    for extra in ("ULYSSES_HEALTH_WEBHOOK_URL", "ULYSSES_AUTONOMY_FLAG"):
        v = jd.read_env(STATE).get(extra)
        if v:
            vals[extra] = v
            operator[extra] = v
    step("creating the real-effect experiment and the second signer (sam, key file); no owner key")
    setup_demo(operator, secrets.token_urlsafe(16))

    procs: list[subprocess.Popen] = []
    try:
        step(f"starting the contract service on {origin} (it holds the Flagsmith admin key)")
        svc = subprocess.Popen([py, "-u", "-m", "ulysses.cli", "serve", "--host", "127.0.0.1", "--port", str(a.port)],
                               cwd=ROOT, env={**operator, "PYTHONPATH": str(ROOT / "src"), "PYTHONUNBUFFERED": "1"},
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                               errors="replace")
        procs.append(svc)
        log = PAGES.open("a", encoding="utf-8")
        threading.Thread(target=watch_service, args=(svc, log), daemon=True).start()
        jd.wait_healthy(f"http://127.0.0.1:{a.port}/healthz", 3)

        from ulysses.service.runtime import local_service
        from ulysses.store import Store

        local = local_service(origin, ROOT / DB)
        tok = local.enrol_token(OWNER)
        enrol_issued = time.time()
        enrol = f"{origin}/enrol/{tok}"
        links_write(enrol=enrol, _enrol_issued=enrol_issued)
        step(f"OWNER LINK 1 (enrol a passkey for {OWNER}): {enrol}")
        store = Store(ROOT / DB)
        wait_for("enrol a passkey", lambda: (store.signer(OWNER) or {}).get("public_key", "").startswith("webauthn:"),
                 a.wait_minutes, alive=[svc])
        step(f"{OWNER} enrolled a passkey")

        step("starting the scripted agent (Ulysses agent token only), the demo shop and simulated visitors")
        agent_env = {k: v for k, v in os.environ.items()
                     if not k.startswith(("FLAGSMITH_", "ULYSSES_KEY")) and k not in hidden}
        agent_env.update({"ULYSSES_URL": origin, "ULYSSES_AGENT_TOKEN": vals["ULYSSES_AGENT_TOKEN"],
                          "ULYSSES_DB": DB, "SHOP_PORT": str(a.shop_port), "ULYSSES_PUBLIC_URL": origin})
        agent = subprocess.Popen([py, str(ROOT / "scripts/agent_session.py"), "--experiments", "cta",
                                  "--with-traffic", "--shop-port", str(a.shop_port), "--bold", str(a.bold),
                                  "--visitors-per-minute", str(a.visitors_per_minute)], cwd=ROOT, env=agent_env)
        procs.append(agent)

        def draft():
            rows = [r for r in store.all_contracts() if r["state"] == "draft"]
            return rows[0] if rows else None

        row = wait_for("see a draft from the agent", draft, 5, alive=[svc, agent])
        h = row["hash"]
        sign = local.contract_status(h)["sign_url"]
        links_write(sign=sign)
        step(f"OWNER LINK 2 (sign the contract with the passkey): {sign}")
        wait_for("sign the contract", lambda: "owner" in store.signatures(h), a.wait_minutes, alive=[svc, agent])
        step(f"{OWNER} signed {h[:19]}; the agent starts the experiment and looks every five minutes")

        def fired():
            ps = [p for p in store.proposals_for(h) if p["state"] == "pending"]
            return ps[0] if ps else None

        p = wait_for("see the rule fire", fired, 60, every=5, alive=[svc, agent])
        card = local.link(f"/card/{p['look_id'] or p['id']}", h)
        links_write(confirm=card, outcome=p["outcome"], action=p["action"])
        step(f"OWNER LINK 3 (the rule fired: {p['outcome']} -> {p['action']}; confirm with the passkey): {card}")
        wait_for("tap confirm", lambda: next((x for x in store.proposals_for(h) if x["id"] == p["id"]),
                                             {}).get("state") != "pending", a.wait_minutes, alive=[svc, agent])
        step("the owner tapped; waiting for the agent to execute")
        rc = agent.wait(timeout=600)
        if rc != 0:
            stop("the agent session did not finish")
        time.sleep(2)
        out = measure(ROOT / DB, enrol_issued)
        TIMINGS.write_text(json.dumps(out, indent=2), encoding="utf-8")
        links_write(done=True)
        step("done; timings in .run/real-owner-timings.json")
        print(json.dumps(out, indent=2), flush=True)
    finally:
        for pr in procs:
            if pr.poll() is None:
                pr.terminate()


if __name__ == "__main__":
    main()
