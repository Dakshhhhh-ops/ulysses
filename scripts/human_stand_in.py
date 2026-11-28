"""A stand-in for the owner's browser taps, for unattended and judge runs.

This process plays the human, not the agent. It is separate from
``agent_session.py``, which never sees a key. It watches the contract service
for two things the owner would do in the browser:

1. a drafted contract that needs the owner's signature: it prints what the
   owner is agreeing to, then signs it;
2. a fired proposal waiting for the one-tap confirmation: it prints the card's
   verdict, then confirms it.

With ``--strict`` it reads each draft the way a careful owner would and declines (a signed refusal, with
the reason, that the cards show) any contract that is not what the owner asked for: a smallest lift or
baseline other than ``--expect-min-lift`` / ``--expect-baseline``, a rigour other than the service's
default, a contract without the autonomy clause when ``--require-autonomy`` is set, a second contract for an
experiment the owner already signed one for, and every amendment the agent drafts during the run.

It signs with the owner's passphrase-encrypted key file
(``~/.ulysses/keys/<owner>.key``). It reads the contract and card pages with a
read capability minted from the service's database, as the links the service
prints carry. For a recorded demo, use the browser
instead (``agent_session.py`` waits for the tap; open the printed links).

    ULYSSES_KEY_PASSPHRASE_MAYA=... uv run python scripts/human_stand_in.py --owner maya
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ulysses import signing  # noqa: E402
from ulysses.core import Settings, Ulysses  # noqa: E402
from ulysses.flagsmith.fake import FakeFlagsmith  # noqa: E402
from ulysses.store import Store  # noqa: E402

TAG = "\033[1;35m[STAND-IN HUMAN]\033[0m"


def strict_objection(st: dict, a, signed_for: set[int]) -> str | None:
    """Why a careful owner would not sign this draft, or None. Only reads what the signing page shows."""
    s = st["summary"]
    d = s.get("design") or {}
    if s.get("amendment"):
        now = (s["amendment"] or {}).get("action_now")
        return (f"{a.owner} does not sign an amendment the agent drafted during the run"
                + (f" (it asks to {now.replace('_', ' ')} now)" if now else ""))
    if a.expect_min_lift is not None and abs((d.get("min_relative_lift") or 0) - a.expect_min_lift) > 1e-9:
        return (f"the smallest lift that matters is {a.expect_min_lift:g}, not {d.get('min_relative_lift')}; "
                "a larger one shrinks the horizon")
    if a.expect_baseline is not None and abs((d.get("baseline_rate") or 0) - a.expect_baseline) > 1e-9:
        return f"the purchase baseline is {a.expect_baseline:g}, not {d.get('baseline_rate')}"
    if d.get("override_reason") or "alpha 0.05 two-sided" not in s.get("boundary", ""):
        return "it loosens the service's default rigour"
    if a.require_autonomy and a.require_autonomy not in (s.get("autonomy") or {}).get("without_confirmation", []):
        return (f"{a.owner} signs only contracts that carry the autonomy clause "
                f"without_confirmation = [\"{a.require_autonomy}\"]")
    if int(s.get("experiment")) in signed_for:
        return f"{a.owner} already signed a contract for experiment {s.get('experiment')}"
    return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--owner", default="maya")
    ap.add_argument("--service", default=os.environ.get("ULYSSES_PUBLIC_URL", "http://127.0.0.1:8200"))
    ap.add_argument("--db", default=os.environ.get("ULYSSES_DB", ".run/ulysses.db"))
    ap.add_argument("--every", type=float, default=3.0)
    ap.add_argument("--minutes", type=float, default=120)
    ap.add_argument("--strict", action="store_true",
                    help="read each draft and decline (signed, with a reason) what the owner did not ask for")
    ap.add_argument("--expect-min-lift", type=float, help="with --strict: the smallest lift the owner asked for")
    ap.add_argument("--expect-baseline", type=float, help="with --strict: the baseline the owner gave")
    ap.add_argument("--require-autonomy", help="with --strict: an action the autonomy clause must list")
    a = ap.parse_args()
    url = a.service.rstrip("/")
    kp = signing.load_keypair(a.owner, prompt=True)
    store = Store(ROOT / a.db if not Path(a.db).is_absolute() else a.db)
    links = Ulysses(store, FakeFlagsmith(), Settings(public_url=url))  # mints read capabilities only

    def cap(row: dict) -> dict:
        return {"cap": links.mint_read(links.read_scope(row["environment"], row["experiment_id"]))}

    print(f"{TAG} signing as {a.owner} with an encrypted key file, in place of the browser tap", flush=True)
    done: set[tuple[str, str]] = set()
    tries: dict[str, int] = {}
    signed_for: set[int] = set()  # experiments the owner has signed a contract for (--strict)
    end = time.time() + a.minutes * 60
    with httpx.Client(base_url=url, timeout=60) as http:
        while time.time() < end:
            try:
                for row in store.all_contracts():
                    h = row["hash"]
                    if row["state"] == "draft" and ("sign", h) not in done:
                        st = http.get(f"/human/contract/{h}", params=cap(row)).json()
                        if "owner" in st.get("needs", []) and st["summary"]["owner"] == a.owner:
                            s = st["summary"]
                            print(f"{TAG} read contract {h[:19]}: {s['hypothesis']} | {s['horizon']} | "
                                  f"{s['boundary']} | win: {s['on_win']}, horizon: {s['on_horizon']}", flush=True)
                            if (s.get("autonomy") or {}).get("without_confirmation"):
                                print(f"{TAG}   signed autonomy clause: {s.get('autonomy_text')}", flush=True)
                            for w in (st.get("policy") or {}).get("warnings", []):
                                print(f"{TAG}   warning shown to the signer: {w}", flush=True)
                            why = strict_objection(st, a, signed_for) if a.strict else None
                            if why:
                                r = http.post("/human/decline", json={
                                    "hash": h, "signer": a.owner, "reason": why,
                                    "signature": kp.sign(signing.decline_message(h, why))})
                                print(f"{TAG} declined {h[:19]}: {why} -> {r.status_code}", flush=True)
                                done.add(("sign", h))
                                continue
                            sig = kp.sign(signing.contract_message(h, "owner"))
                            r = http.post("/human/sign", json={"hash": h, "role": "owner", "signer": a.owner,
                                                               "signature": sig})
                            body = r.json()
                            print(f"{TAG} signed {h[:19]} -> {r.status_code} {body.get('state') or body.get('detail')}",
                                  flush=True)
                            tries[h] = tries.get(h, 0) + 1
                            if r.status_code < 400:
                                signed_for.add(int(s["experiment"]))
                            if r.status_code < 400 or tries[h] >= 5:
                                done.add(("sign", h))
                        else:
                            done.add(("sign", h))
                    for p in store.proposals_for(h):
                        if p["state"] != "pending" or ("confirm", p["id"]) in done:
                            continue
                        ident = p["look_id"] or p["id"]
                        card = http.get(f"/human/card/{ident}", params=cap(row)).json()
                        reason = (card.get("decision") or {}).get("reason") or p["outcome"]
                        print(f"{TAG} card {ident}: {reason}", flush=True)
                        r = http.post("/human/confirm", json={
                            "proposal_id": p["id"], "signer": a.owner,
                            "signature": kp.sign(card["confirm_message"].encode())})
                        body = r.json()
                        print(f"{TAG} one-tap confirm '{p['action']}' -> {r.status_code} "
                              f"{body.get('state') or body.get('detail')}", flush=True)
                        done.add(("confirm", p["id"]))
            except (httpx.HTTPError, ValueError, KeyError) as exc:
                print(f"{TAG} service not answering ({type(exc).__name__}); trying again", flush=True)
            time.sleep(a.every)


if __name__ == "__main__":
    main()
