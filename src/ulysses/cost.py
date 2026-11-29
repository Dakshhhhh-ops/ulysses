"""What peeking costs a team: expected do-nothing ships per quarter, from the committed calibration.

Nothing here is typed in. Every rate is a count of simulated A/A experiments scored by Flagsmith's own
``stats.py`` (pinned by SHA-256), read from two committed files written by ``ulysses calibrate offline``:

* ``data/offline.json``: 10,000 runs of 30 looks. It gives the rate for 30 looks (first Winning and the
  contract at alpha 0.05 and 0.10) and, for one look, the first-Winning rate (read once at the end).
* ``data/paths-offline.json``: Flagsmith's chance to win at every look for 100 of those runs. Reading
  the same runs at fewer looks (every 30/K-th look, so the same 3,000 identities per arm are read K
  times) gives the rates for K = 2, 3, 5, 6, 10 and 15, and the contract's rate for K = 1. These are
  100 runs, so their intervals are wide, and the page says so.

Look counts that do not divide 30 are not offered: there is no data for them.

The arithmetic is one line:

    do-nothing ships per quarter = experiments per quarter x share that do nothing x false-Winning rate

and the interval is the same product over the rate's 95% Wilson interval (uncertainty in the measured
rate only; the count in any one quarter also varies around its expectation). Engineer-days are that
count times the days a shipped change costs.

The 100-run rates are recounted into ``data/cost-rates.json`` by ``ulysses cost --recount`` (about ten
seconds of boundary integration). The file holds the SHA-256 of the paths file it came from; if that
does not match the current paths file, the rates are recounted in memory instead of trusted.
"""

from __future__ import annotations

import functools
import hashlib
import json
import math
from pathlib import Path

from .calibrate.offline import LOSE, PATHS_FILE, WIN, _contract, wilson
from .decision import Observation, evaluate

_REPO_DATA = Path(__file__).resolve().parents[2] / "data"
DATA_DIR = _REPO_DATA if (_REPO_DATA / PATHS_FILE).exists() else Path(__file__).resolve().parent / "service" / "data"
OFFLINE = DATA_DIR / "offline.json"
PATHS = DATA_DIR / PATHS_FILE
RATES = DATA_DIR / "cost-rates.json"

ALPHAS = ("0.05", "0.1")
DEFAULT_ALPHA = "0.05"
DEFAULTS = {"experiments": 20, "looks": 30, "null_share": 0.5, "days_per_change": 3.0, "alpha": DEFAULT_ALPHA}
MAX_EXPERIMENTS = 10_000
COMMAND = "uv run ulysses calibrate offline --flagsmith-src ../_shared/reference/flagsmith"


class CostError(ValueError):
    pass


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CostError(f"{path.name} could not be read ({exc}); rerun `{COMMAND}`") from exc


def _sha(path: Path) -> str:
    """SHA-256 of the file's JSON content (sorted keys), so a line-ending change on checkout keeps the match."""
    canon = json.dumps(_read(path), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def look_choices(paths_looks: int = 30) -> tuple[int, ...]:
    """Look counts with data: the divisors of the simulated design's 30 looks."""
    return tuple(k for k in range(1, paths_looks + 1) if paths_looks % k == 0)


# ---- the 100-run recount ---------------------------------------------------------------------------

def _first_winning(chances: list, idx: list[int]) -> bool:
    for k in idx:
        ch = chances[k - 1]
        if ch is not None and (ch > WIN or ch < LOSE):
            return ch > WIN
    return False


def _contract_wins(chances: list, idx: list[int], contract, per_arm: int) -> bool:
    prior: list[float] = []
    for k in idx:
        n = per_arm * k
        d = evaluate(contract, prior, Observation(n, n, chances[k - 1]))
        if d.counted:
            prior.append(d.fraction)
        if d.outcome in ("win", "loss"):
            return d.outcome == "win"
        if d.outcome == "horizon":
            return False
    return False


def recount(paths: dict) -> dict:
    """First-Winning and contract wins at every look count with data, from the per-run export.

    K looks read the export's looks 30/K, 2*30/K, ..., 30; the contract is drafted for K looks at the same
    horizon (30 x per-arm identities) and scored by ``decision.evaluate``, as ``calibrate offline`` does.
    At all 30 looks the contract's calls are the ones the export recorded.
    """
    p = paths["parameters"]
    looks, per_arm = int(p["looks"]), int(p["identities_per_arm_per_look"])
    runs = paths["runs"]
    out: dict = {}
    for k in look_choices(looks):
        idx = [looks // k * (j + 1) for j in range(k)]
        row = {"looks": k, "runs": len(runs), "first_winning": sum(_first_winning(r["chance_to_win"], idx) for r in runs),
               "contract": {}}
        for a in ALPHAS:
            if k == looks:  # the export already holds every look's contract call, and offline.json has 10,000 runs
                row["contract"][a] = sum(1 for r in runs if ((r.get("contract") or {}).get(a) or {}).get("outcome") == "win")
                continue
            c = _contract(float(a), k, looks * per_arm)
            row["contract"][a] = sum(_contract_wins(r["chance_to_win"], idx, c, per_arm) for r in runs)
        out[str(k)] = row
    return out


def rates_file(paths_path: Path = PATHS) -> dict:
    paths = _read(paths_path)
    return {
        "label": "Do-nothing ships per look count, recounted from the per-run calibration export "
                 "(simulated synthetic units, not user traffic)",
        "source": {"file": f"data/{PATHS_FILE}", "content_sha256": _sha(paths_path), "seed": paths["parameters"]["seed"],
                   "runs": len(paths["runs"]), "stats.py": paths["engine"]["stats.py"]},
        "command": "uv run ulysses cost --recount",
        "rule": "K looks read the export at every 30/K-th look; first_winning = stop at the first look over 95% "
                "(ship) or under 5% (keep control); contract = decision.evaluate on a contract for K looks",
        "looks": recount(paths),
    }


@functools.lru_cache(maxsize=4)
def _recounted(paths_path: str, sha: str) -> dict:
    return recount(_read(Path(paths_path)))


def hundred_run_counts(paths_path: Path = PATHS, rates_path: Path = RATES) -> dict:
    """The committed recount when it belongs to this paths file, else a fresh recount (cached)."""
    sha = _sha(paths_path)
    if rates_path.exists():
        try:
            r = json.loads(rates_path.read_text(encoding="utf-8"))
            if r["source"]["content_sha256"] == sha:
                return r["looks"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return _recounted(str(paths_path), sha)


# ---- the rates the page multiplies -----------------------------------------------------------------

def _rate(k: int, n: int, source: str) -> dict:
    lo, hi = wilson(k, n)
    return {"k": k, "n": n, "rate": k / n, "lo": lo, "hi": hi, "source": source}


def _check_design(aa: dict, paths: dict) -> None:
    p, q = paths["parameters"], aa["parameters"]
    same = (paths["engine"]["stats.py"]["sha256"] == aa["engine"]["stats.py"]["sha256"]
            and p["looks"] == q["looks"] and p["identities_per_arm_per_look"] == q["identities_per_arm_per_look"]
            and p["base_rate"] == q["base_rate"] and p.get("relative_lift", 0) == q.get("relative_lift", 0) == 0)
    if not same:
        raise CostError("offline.json and paths-offline.json are from different designs or engines; "
                        f"rerun `{COMMAND}`")


@functools.lru_cache(maxsize=4)
def _table_cached(offline_path: str, paths_path: str, rates_path: str, mtimes: tuple) -> dict:
    data = _read(Path(offline_path))
    try:
        aa = data["aa"]
    except KeyError as exc:
        raise CostError(f"offline.json has no A/A section; rerun `{COMMAND}`") from exc
    paths = _read(Path(paths_path))
    _check_design(aa, paths)
    looks = int(aa["parameters"]["looks"])
    n_big = int(aa["banner_every_look"]["runs"])
    big = f"data/offline.json, {n_big:,} runs"
    small_counts = hundred_run_counts(Path(paths_path), Path(rates_path))
    rows = {}
    for k in look_choices(looks):
        s = small_counts[str(k)]
        small = f"data/{PATHS_FILE}, {s['runs']} runs read at {k} look{'s' if k > 1 else ''}"
        if k == looks:
            first = _rate(aa["banner_every_look"]["winning"], n_big, big)
            contract = {a: _rate(aa["contract"][a]["winning"], n_big, big) for a in ALPHAS}
        else:
            first = (_rate(aa["banner_final_look_only"]["winning"], n_big, big + " (read once, at the end)")
                     if k == 1 else _rate(s["first_winning"], s["runs"], small))
            contract = {a: _rate(s["contract"][a], s["runs"], small) for a in ALPHAS}
        rows[k] = {"looks": k, "first": first, "contract": contract}
    stats = aa.get("engine", {}).get("stats.py", {})
    p = aa["parameters"]
    pw = data.get("power") or {}
    try:  # the real-effect run of the same calibration, for what the page leaves out
        n_pw = pw["banner_every_look"]["runs"]
        power = {"lift": pw["parameters"]["relative_lift"], "runs": n_pw,
                 "first": pw["banner_every_look"]["winning"] / n_pw, "first_wrong": pw["banner_every_look"]["losing"] / n_pw,
                 "contract": {a: pw["contract"][a]["winning"] / n_pw for a in ALPHAS if a in pw["contract"]}}
    except (KeyError, TypeError, ZeroDivisionError):
        power = None
    s30 = small_counts[str(looks)]
    return {
        "power": power,
        "small30": {"runs": s30["runs"], "first": s30["first_winning"], "contract": s30["contract"]},
        "rows": rows,
        "design": {"looks": looks, "per_arm": int(p["identities_per_arm_per_look"]), "base_rate": p["base_rate"],
                   "horizon": looks * int(p["identities_per_arm_per_look"]), "runs": n_big,
                   "paths_runs": len(paths["runs"]), "seed": paths["parameters"]["seed"]},
        "engine": f"Flagsmith stats.py {stats.get('tag', '?')} sha256 {str(stats.get('sha256', ''))[:12]}",
    }


def table(offline_path: Path = OFFLINE, paths_path: Path = PATHS, rates_path: Path = RATES) -> dict:
    mt = tuple(p.stat().st_mtime_ns if p.exists() else 0 for p in (offline_path, paths_path, rates_path))
    for p in (offline_path, paths_path):
        if not p.exists():
            raise CostError(f"{p.name} is missing; run `{COMMAND}`")
    return _table_cached(str(offline_path), str(paths_path), str(rates_path), mt)


# ---- the estimate ----------------------------------------------------------------------------------

def about(x: float) -> str:
    """Two significant figures, for the sentence: 1.337 -> '1.3', 0.134 -> '0.13', 13.37 -> '13'."""
    if x == 0 or not math.isfinite(x):
        return "0"
    digits = max(0, 1 - int(math.floor(math.log10(abs(x)))))
    return f"{round(x, digits):.{digits}f}"


def _side(r: dict, nulls: float, days: float) -> dict:
    q = nulls * r["rate"]
    return {**r, "per_quarter": q, "lo_quarter": nulls * r["lo"], "hi_quarter": nulls * r["hi"],
            "per_year": 4 * q, "lo_year": 4 * nulls * r["lo"], "hi_year": 4 * nulls * r["hi"],
            "days_quarter": q * days, "days_year": 4 * q * days}


def estimate(experiments: float = DEFAULTS["experiments"], looks: int = DEFAULTS["looks"],
             null_share: float = DEFAULTS["null_share"], days_per_change: float = DEFAULTS["days_per_change"],
             alpha: str = DEFAULT_ALPHA, *, data: dict | None = None) -> dict:
    """Expected do-nothing ships per quarter at first Winning and under a contract, with intervals."""
    data = data or table()
    try:
        experiments = float(experiments)
        null_share = float(null_share)
        days_per_change = float(days_per_change)
        looks = int(looks)
    except (TypeError, ValueError) as exc:
        raise CostError("experiments, looks, share and days must be numbers") from exc
    if not (0 <= experiments <= MAX_EXPERIMENTS) or not math.isfinite(experiments):
        raise CostError(f"experiments per quarter must be between 0 and {MAX_EXPERIMENTS:,}")
    if not (0 <= null_share <= 1):
        raise CostError("the share of experiments that do nothing must be between 0 and 1 (0% and 100%)")
    if not (0 <= days_per_change <= 1000) or not math.isfinite(days_per_change):
        raise CostError("engineer-days per shipped change must be between 0 and 1,000")
    alpha = str(alpha)
    if alpha in ("0.10", "0.1"):
        alpha = "0.1"
    if alpha not in ALPHAS:
        raise CostError(f"contract alpha must be one of {', '.join(ALPHAS)} (the levels the calibration ran)")
    if looks not in data["rows"]:
        raise CostError(f"no simulation data for {looks} looks; measured: "
                        + ", ".join(str(k) for k in data["rows"]))
    row = data["rows"][looks]
    nulls = experiments * null_share
    first, contract = _side(row["first"], nulls, days_per_change), _side(row["contract"][alpha], nulls, days_per_change)
    return {
        "inputs": {"experiments": experiments, "looks": looks, "null_share": null_share,
                   "days_per_change": days_per_change, "alpha": alpha},
        "nulls_quarter": nulls,
        "first": first,
        "contract": contract,
        "ratio": (first["rate"] / contract["rate"]) if contract["rate"] else None,
        "design": data["design"],
        "engine": data["engine"],
        "choices": list(data["rows"]),
        "power": data.get("power"),
        "small30": data.get("small30"),
        "rows": data["rows"],
    }


def _num(x: float) -> str:
    return f"{int(x):,}" if float(x).is_integer() else f"{x:g}"


def sentence(e: dict) -> str:
    i = e["inputs"]
    return (f"A team running {_num(i['experiments'])} experiments a quarter with an agent that ships at the first "
            f"Winning ships about {about(e['first']['per_quarter'])} do-nothing changes a quarter; "
            f"under a contract about {about(e['contract']['per_quarter'])}.")
