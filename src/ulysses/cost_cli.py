"""``ulysses cost``: the /cost page's numbers on the command line."""

from __future__ import annotations

import json
import sys

from . import cost


def _pct(x: float) -> str:
    return f"{100 * x:.1f}%"


def _share(text: str) -> float:
    """0.5, 50 or 50% all mean half."""
    t = text.strip().rstrip("%")
    v = float(t)
    return v / 100 if (text.strip().endswith("%") or v > 1) else v


def cmd_cost(a) -> None:
    if a.recount:
        out = cost.rates_file()
        cost.RATES.write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
        print(f"wrote {cost.RATES} from {out['source']['file']} (sha256 {out['source']['content_sha256'][:12]})")
        return
    try:
        e = cost.estimate(a.experiments, a.looks, _share(a.null_share), a.days, a.alpha)
    except (cost.CostError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
    if a.json:
        print(json.dumps({k: v for k, v in e.items() if k != "rows"}, indent=1, default=str))
        return
    i, f, c, d = e["inputs"], e["first"], e["contract"], e["design"]
    print(cost.sentence(e))
    print()
    print(f"Assumptions: {cost._num(i['experiments'])} experiments a quarter, results read {i['looks']} "
          f"time{'s' if i['looks'] > 1 else ''} each, {_pct(i['null_share'])} of variations truly do nothing, "
          f"{i['days_per_change']:g} engineer-days per shipped change, contract alpha {i['alpha']}.")
    print(f"Do-nothing experiments a quarter: {e['nulls_quarter']:.2f}")
    for name, s in (("Ships at the first Winning", f), (f"Under a Ulysses contract (alpha {i['alpha']})", c)):
        print(f"\n{name}")
        print(f"  false-Winning rate   {_pct(s['rate'])} (95% interval {_pct(s['lo'])} to {_pct(s['hi'])}), "
              f"{s['k']:,} of {s['n']:,}")
        print(f"  do-nothing ships     {s['per_quarter']:.2f} a quarter ({s['lo_quarter']:.2f} to {s['hi_quarter']:.2f}), "
              f"{s['per_year']:.2f} a year")
        print(f"  engineer-days        {s['days_quarter']:.1f} a quarter, {s['days_year']:.1f} a year")
        print(f"  source               {s['source']}")
    print(f"\nFormula: ships = experiments x share that do nothing x false-Winning rate; the interval uses the "
          f"rate's 95% Wilson interval. Rates are simulated A/A experiments ({d['looks']} looks of {d['per_arm']} "
          f"identities per arm, base rate {d['base_rate']:.0%}) scored by {e['engine']}; not user traffic.")
    print("Measured look counts: " + ", ".join(str(k) for k in e["choices"]))


def add_parser(sub) -> None:
    s = sub.add_parser("cost", help="what peeking costs a team: expected do-nothing ships a quarter (from the calibration)")
    s.add_argument("--experiments", type=float, default=cost.DEFAULTS["experiments"], help="experiments per quarter (default 20)")
    s.add_argument("--looks", type=int, default=cost.DEFAULTS["looks"],
                   help="times each experiment's results are read and could be acted on; one of 1, 2, 3, 5, 6, 10, 15, 30 (default 30)")
    s.add_argument("--null-share", default=str(cost.DEFAULTS["null_share"]),
                   help="share of experiments whose variation truly does nothing: 0.5, 50 or 50%% (default 0.5)")
    s.add_argument("--days", type=float, default=cost.DEFAULTS["days_per_change"],
                   help="engineer-days per shipped change (default 3)")
    s.add_argument("--alpha", default=cost.DEFAULT_ALPHA, choices=["0.05", "0.1", "0.10"],
                   help="contract level (default 0.05; 0.1 is the same two-sided level as reading 95%%/5%% once)")
    s.add_argument("--json", action="store_true")
    s.add_argument("--recount", action="store_true",
                   help="recount data/cost-rates.json from data/paths-offline.json (about ten seconds)")
    s.set_defaults(fn=cmd_cost)
