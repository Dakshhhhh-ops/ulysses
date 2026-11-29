"""Peeking backtest on public A/B datasets of real users (see docs/REAL-DATA.md).

    uv run python -I scripts/realdata_backtest.py --download --flagsmith-src ../_shared/reference/flagsmith

Downloads (``--download``) each dataset into its own git-ignored directory under ``.run/datasets/<name>/``,
checks its SHA-256 against the pinned value, and parses it as CSV text (nothing in it is executed). Writes:

* ``data/realdata-replay.json``: each real comparison replayed in row order at 30 looks, plus the order bootstrap;
* ``data/realdata-aa.json``: real-data A/A (one arm's real users split at random, ``--shuffles`` times);
* ``data/realdata-asos.json``: the ASOS experiments read at their real checkpoints.

Only aggregate counts and Flagsmith's chance to win per look are written; no per-user row is committed.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ulysses.calibrate import realdata as rd  # noqa: E402

FILES = {
    "cookie_cats": ("cookie_cats.csv", "5ab54d761fbddcd50de7b88e4eaf7837cba4569474f50c043a4d17ee342c46bd"),
    "hillstrom": ("hillstrom.csv", "0e5893329d8b93cefecc571777672028290ab69865718020c78c7284f291aece"),
    "asos": ("asos.csv", "aa0cc3f8304fac545f232ec0bc363373f932919f6e72e28908958bc10651ce22"),
}


def fetch(name: str, base: Path, download: bool) -> Path:
    fname, sha = FILES[name]
    d = base / name
    p = d / fname
    if not p.exists():
        if not download:
            raise SystemExit(f"{p} is missing; rerun with --download")
        if d.exists() and any(d.iterdir()):
            raise SystemExit(f"{d} is not empty; refusing to download into it")
        d.mkdir(parents=True, exist_ok=True)
        r = httpx.get(rd.SOURCES[name]["url"], timeout=120, follow_redirects=True)
        r.raise_for_status()
        p.write_bytes(r.content)
    got = rd.sha256_file(p)
    if got != sha:
        raise SystemExit(f"{p} has SHA-256 {got}, expected {sha}; the source changed, so the numbers would not match")
    return p


def cached(cache: Path, key: str, fn):
    """Each item is kept under .run/ as it finishes, so a run killed part-way (shared RAM) resumes."""
    f = cache / (key.replace(" ", "_").replace(",", "").replace("/", "-") + ".json")
    if f.exists():
        return json.loads(f.read_text(encoding="utf-8"))
    r = fn()
    f.write_text(json.dumps(r), encoding="utf-8")
    return r


def provenance(name: str, p: Path, rows: int) -> dict:
    return {**rd.SOURCES[name], "sha256": rd.sha256_file(p), "bytes": p.stat().st_size, "rows": rows}


def tables(out: Path) -> int:
    def load(n: str):
        return json.loads((out / n).read_text(encoding="utf-8")) if (out / n).exists() else None

    md = rd.markdown(load("realdata-replay.json"), load("realdata-aa.json"), load("realdata-asos.json"))
    (ROOT / ".run").mkdir(exist_ok=True)
    (ROOT / ".run" / "realdata.md").write_text(md, encoding="utf-8")
    sys.stdout.buffer.write(md.encode("utf-8"))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--flagsmith-src")
    ap.add_argument("--datasets", default=str(ROOT / ".run" / "datasets"))
    ap.add_argument("--download", action="store_true")
    ap.add_argument("--looks", type=int, default=30)
    ap.add_argument("--shuffles", type=int, default=2000)
    ap.add_argument("--orders", type=int, default=500)
    ap.add_argument("--out", default=str(ROOT / "data"))
    ap.add_argument("--only", choices=("replay", "aa", "asos", "tables"), action="append",
                    help="repeatable; 'tables' alone only prints the markdown tables from the JSON in --out")
    a = ap.parse_args(argv)
    if a.only == ["tables"]:
        return tables(Path(a.out))
    stats, consts, engine = rd.load_engine(a.flagsmith_src)
    base, out = Path(a.datasets), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    only = set(a.only or ("replay", "aa", "asos"))
    cache = ROOT / ".run" / "realdata-cache" / f"looks{a.looks}-shuffles{a.shuffles}-orders{a.orders}"
    cache.mkdir(parents=True, exist_ok=True)
    common = {
        "label": "Real users from public A/B datasets, replayed through Flagsmith's unmodified stats.py. "
                 "Not simulated traffic; in the A/A part only the split into two arms is randomised.",
        "engine": engine,
        "rules": {"flagsmith_winning_over": rd.WIN, "flagsmith_losing_under": rd.LOSE,
                  "contract": "Ulysses decision.evaluate, Lan-DeMets O'Brien-Fleming spending, two-sided, "
                              "alpha 0.05 (default) and 0.10 (the level of the 95%/5% thresholds)",
                  "floors": {"min_identities_per_variant": consts.RESULTS_MIN_IDENTITIES_PER_VARIANT,
                             "min_conversions_per_variant": consts.RESULTS_MIN_CONVERSIONS_PER_VARIANT}},
    }

    cookie_p = fetch("cookie_cats", base, a.download)
    hill_p = fetch("hillstrom", base, a.download)
    cookie = rd.load_cookie_cats(cookie_p)
    hill = rd.load_hillstrom(hill_p)
    hcomps = rd.hillstrom_comparisons(hill)
    sources = {"cookie_cats": provenance("cookie_cats", cookie_p, len(cookie[0].y)),
               "hillstrom": provenance("hillstrom", hill_p, len(hill["segment"]))}

    if "replay" in only:
        t0 = time.time()
        reps, boots = [], []
        for i, c in enumerate(cookie + hcomps):
            reps.append(rd.replay(stats, consts, c, looks=a.looks))
            boots.append(cached(cache, f"order-{c.dataset}-{c.name}", lambda c=c, i=i: rd.order_bootstrap(
                stats, consts, c, orders=a.orders, looks=a.looks, seed=7000 + i)))
            print(f"replay {c.name}: first call {reps[-1]['first_95_or_5']}, final {reps[-1]['final_verdict']}, "
                  f"contract {reps[-1]['contract']['0.05']['outcome']}", flush=True)
        (out / "realdata-replay.json").write_text(json.dumps(
            {**common, "sources": sources, "looks": a.looks, "replay_in_row_order": reps,
             "order_bootstrap": {"orders": a.orders, "results": boots}, "seconds": round(time.time() - t0, 1)},
            indent=1) + "\n", encoding="utf-8")

    if "aa" in only:
        t0 = time.time()
        h_arm = lambda seg, m: hill[m][hill["segment"] == seg]  # noqa: E731
        cases = [
            ("cookie_cats", "gate_30", "retention_1", cookie[0].arm(False)),
            ("cookie_cats", "gate_30", "retention_7", cookie[1].arm(False)),
            ("cookie_cats", "gate_40", "retention_1", cookie[0].arm(True)),
            ("cookie_cats", "gate_40", "retention_7", cookie[1].arm(True)),
            ("hillstrom", "No E-Mail", "visit", h_arm("No E-Mail", "visit")),
            ("hillstrom", "Mens E-Mail", "visit", h_arm("Mens E-Mail", "visit")),
            ("hillstrom", "No E-Mail", "conversion", h_arm("No E-Mail", "conversion")),
        ]
        res = []
        for i, (ds, arm, m, y) in enumerate(cases):
            res.append(cached(cache, f"aa-{ds}-{arm}-{m}", lambda ds=ds, arm=arm, m=m, y=y, i=i: rd.real_aa(
                stats, consts, ds, arm, m, y, shuffles=a.shuffles, looks=a.looks, seed=9100 + i)))
            r = res[-1]
            print(f"A/A {ds} {arm} {m}: first-95% Winning {r['first_95_or_5_rule']['winning']['rate']}, "
                  f"contract 0.05 win {r['contract']['0.05']['win']['rate']}, {r['seconds']}s", flush=True)
        (out / "realdata-aa.json").write_text(json.dumps(
            {**common, "sources": sources, "shuffles": a.shuffles, "looks": a.looks, "results": res,
             "seconds": round(time.time() - t0, 1)}, indent=1) + "\n", encoding="utf-8")

    if "asos" in only:
        asos_p = fetch("asos", base, a.download)
        exps = rd.load_asos(asos_p)
        rows = [rd.checkpoint_replay(stats, consts, e, looks_cap=a.looks) for e in exps]
        s = rd.asos_summary(rows)
        print("ASOS", json.dumps(s), flush=True)
        (out / "realdata-asos.json").write_text(json.dumps(
            {**common, "sources": {"asos": provenance("asos", asos_p, sum(len(e.time) for e in exps))},
             "metric": "ASOS metric 1 (binary)", "contract_looks_cap": a.looks, "summary": s, "comparisons": rows},
            separators=(",", ":")) + "\n", encoding="utf-8")
    return tables(out)


if __name__ == "__main__":
    raise SystemExit(main())
