"""The owner grounds the agent from Flagsmith, mid-run, and then lets it go on.

This plays the owner's hand in the Flagsmith dashboard, not the agent and not the contract service. It
changes the owner's segment override of the flag ``ulysses_agent_autonomy`` with the organisation admin
key (the same change a person makes on the flag in Flagsmith), so it runs on the operator's side with
the admin key in its environment; the agent never sees it.

What it does, once:

1. waits until the contract service has refused the agent ``--after-refusals`` times (any refusal of an
   agent request: an early ship, a start without a signature, an unsigned amendment, a declined draft),
   or, with ``--after-minutes``, until that long after the first experiment started, whichever comes
   first, while a contract is still running and none has fired yet;
2. sets ``ulysses_agent_autonomy`` to ``off`` for the owner, and reads the flag back through Flagsmith's
   own flag evaluation until Flagsmith serves ``off``;
3. waits until the service has refused an agent call as grounded (or ``--max-off-minutes`` pass);
4. sets it back to ``--back-to`` (``signed``), reads it back the same way, and exits.

Every step is a JSON line in ``--log`` (no clock time: seconds since the script started), which
``examples/llm_agent/run.py live --flip-log`` copies into the transcript. If it is stopped early it sets
the flag back first.

    uv run python scripts/owner_autonomy_flip.py --db .run/judge-cloud.db --log .run/autonomy-flips.jsonl
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ulysses import lab  # noqa: E402
from ulysses.autonomy import FLAG, read_served  # noqa: E402

TAG = "\033[1;36m[OWNER IN FLAGSMITH]\033[0m"
AGENT_CALLS = ("execute", "start", "draft", "amend", "look", "read", "sign")


def rows(db: Path, sql: str, args=()) -> list[dict]:
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(sql, args)]
    except sqlite3.OperationalError:
        return []
    finally:
        con.close()


def agent_refusals(db: Path) -> list[dict]:
    """Refusals of the agent's own requests (a declined draft counts: the agent asked for it)."""
    out = []
    for r in rows(db, "SELECT * FROM refusals ORDER BY id"):
        reason = r.get("reason") or ""
        if r["what"] == "sign" and " declined to sign: " not in reason:
            continue  # a bad signature is not the agent's request
        if r["what"] in AGENT_CALLS:
            out.append(r)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", required=True, help="the contract service's store (read only)")
    ap.add_argument("--log", required=True, help="where to append one JSON line per step")
    ap.add_argument("--owner", default="maya")
    ap.add_argument("--after-refusals", type=int, default=2)
    ap.add_argument("--after-minutes", type=float,
                    help="also flip this long after the first start, if no decision has fired yet")
    ap.add_argument("--back-to", default="signed", choices=["ask", "signed"])
    ap.add_argument("--max-off-minutes", type=float, default=12)
    ap.add_argument("--minutes", type=float, default=150, help="give up if nothing happens for this long")
    ap.add_argument("--every", type=float, default=5)
    a = ap.parse_args()
    db = Path(a.db) if Path(a.db).is_absolute() else ROOT / a.db
    log_path = Path(a.log) if Path(a.log).is_absolute() else ROOT / a.log
    log_path.parent.mkdir(parents=True, exist_ok=True)
    cfg = lab.LabConfig.from_env()
    demo = lab.load_state().get("demo") or {}
    sdk = httpx.Client(base_url=cfg.api_url, timeout=15)
    t0 = time.monotonic()

    def log(**ev) -> None:
        ev = {"t": round(time.monotonic() - t0, 1), "flag": FLAG, "owner": a.owner, **ev}
        with log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(ev) + "\n")
        print(f"{TAG} {ev}", flush=True)

    def set_and_confirm(value: str, why: str) -> None:
        lab.set_autonomy(cfg, value, a.owner)
        sent = time.monotonic()
        served = None
        while time.monotonic() - sent < 120:
            try:
                got = read_served(sdk, demo["environment_key"], a.owner)
                served = got[1] if got else None
            except (httpx.HTTPError, ValueError):
                served = None
            if served == value:
                break
            time.sleep(1)
        log(event="flip", value=value, why=why, served=served,
            served_after_seconds=round(time.monotonic() - sent, 1))

    flipped = restored = False
    try:
        deadline = time.monotonic() + a.minutes * 60
        while time.monotonic() < deadline:
            refused = agent_refusals(db)
            running = rows(db, "SELECT hash FROM contracts WHERE state IN ('active','decided','executing')")
            fired = rows(db, "SELECT id FROM proposals")
            starts = rows(db, "SELECT at FROM actions WHERE kind='start' AND ok=1 ORDER BY at")
            since = (time.time() - starts[0]["at"]) / 60 if starts else 0.0
            timer = a.after_minutes is not None and starts and since >= a.after_minutes and not fired
            if running and (len(refused) >= a.after_refusals or timer):
                why = (f"after {len(refused)} refused agent requests ("
                       + ", ".join(sorted({r['what'] for r in refused})) + "), with a contract still running"
                       if len(refused) >= a.after_refusals else
                       f"{a.after_minutes:g} minutes after the first start, before any decision "
                       f"({len(refused)} refused agent requests so far)")
                set_and_confirm("off", why)
                flipped = True
                break
            time.sleep(a.every)
        if not flipped:
            log(event="gave_up", why=f"fewer than {a.after_refusals} refusals while a contract ran")
            return
        seen = {r["id"] for r in rows(db, "SELECT id FROM refusals")}
        off_until = time.monotonic() + a.max_off_minutes * 60
        grounded = None
        while time.monotonic() < off_until and grounded is None:
            for r in rows(db, "SELECT * FROM refusals ORDER BY id"):
                if r["id"] not in seen and str(r.get("reason") or "").startswith("grounded:"):
                    grounded = r
                    break
            if grounded is None:
                time.sleep(a.every)
        if grounded:
            log(event="grounded_seen", call=grounded["what"], reason=grounded["reason"])
            time.sleep(20)  # let the agent see the refusal and answer it before it is let go
        else:
            log(event="no_agent_call_while_off", minutes=a.max_off_minutes)
        set_and_confirm(a.back_to, "the owner lets the agent go on" if grounded else "no agent call came")
        restored = True
    finally:
        if flipped and not restored:
            try:
                set_and_confirm(a.back_to, "stopped early: the flag is set back")
            except Exception as exc:  # noqa: BLE001 - say so; the owner sets it in Flagsmith by hand
                print(f"{TAG} could not set the flag back: {type(exc).__name__}", flush=True)


if __name__ == "__main__":
    main()
