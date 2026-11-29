"""Peeking backtest on public A/B datasets of real users.

The offline calibration (``offline.py``) answers "how often does reading Flagsmith's chance to win at every
look ship a do-nothing variation?" with simulated synthetic units. This module asks the same question of real
users' recorded behaviour:

* **Replay**: the real experiment, replayed in the dataset's arrival order through Flagsmith's unmodified
  ``stats.py`` (loaded by hash, as the calibration does), read at ``looks`` evenly spaced counts of the
  smaller arm. Scored: the first look Flagsmith reads Winning (over 95%) or Losing (under 5%), the final
  read, and the Ulysses contract (``decision.evaluate``, default alpha 0.05 two-sided, Lan-DeMets
  O'Brien-Fleming spending; alpha 0.10 as the like-for-like level of the 95%/5% thresholds).
* **Order bootstrap**: the same real users and the same real assignments, in random arrival orders, for
  datasets whose row order is not a recorded time. It shows how often an interim Winning appears for this
  real experiment whatever the order the users arrived in.
* **Real-data A/A**: one arm's real users, kept in arrival order, split at random into two equal arms many
  times. Both arms are the same population with no treatment difference, so any Winning is false. Real user
  behaviour; only the split is randomised.
* **Checkpoint replay** (ASOS): datasets that publish each experiment's cumulative per-arm counts and means at
  the real refresh checkpoints. Flagsmith is read at every checkpoint, as a dashboard user would see it.

Nothing here executes anything from a dataset: the loaders parse CSV text with the standard library.
"""

from __future__ import annotations

import csv
import hashlib
import math
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from ..decision import Observation, evaluate
from . import flagsmith_source
from .offline import LOSE, WIN, _contract, wilson

ALPHAS = (0.05, 0.10)


# --------------------------------------------------------------------------------------------- datasets

@dataclass
class Comparison:
    """One two-arm comparison of real users, rows in arrival order."""

    dataset: str
    name: str
    metric: str
    control: str
    treatment: str
    is_treatment: np.ndarray  # bool per row, arrival order
    y: np.ndarray  # 0/1 per row
    order: str  # what the row order is

    def arm(self, treatment: bool) -> np.ndarray:
        return self.y[self.is_treatment == treatment]


SOURCES = {
    "cookie_cats": {
        "title": "Cookie Cats mobile game A/B test (Tactile Entertainment), first gate at level 30 vs level 40",
        "url": "https://raw.githubusercontent.com/ryanschaub/Mobile-Games-A-B-Testing-with-Cookie-Cats/master/cookie_cats.csv",
        "origin": "DataCamp project 'Mobile Games A/B Testing with Cookie Cats' (https://www.datacamp.com/projects/184), "
                  "also on Kaggle; the same file (git blob 5ed91a1baa8bb14e55ca60a7416efa5794187166) is mirrored "
                  "in several GitHub repositories",
        "license": "No license stated by the original publisher. Only aggregate counts derived from it are committed here.",
        "real": "Real players of a released mobile game, as published by DataCamp.",
        "order": "File row order (ascending userid). The file has no install timestamp, so this is an assumed "
                 "arrival order; the order bootstrap covers other orders.",
    },
    "hillstrom": {
        "title": "Kevin Hillstrom's MineThatData E-Mail Analytics challenge: 64,000 customers, Mens e-mail / Womens e-mail / no e-mail",
        "url": "http://www.minethatdata.com/Kevin_Hillstrom_MineThatData_E-MailAnalytics_DataMiningChallenge_2008.03.20.csv",
        "origin": "https://blog.minethatdata.com/2008/03/minethatdata-e-mail-analytics-and-data.html "
                  "(also packaged by TensorFlow Datasets and scikit-uplift)",
        "license": "No license stated; the author published it for open download and analysis. Only aggregate counts "
                   "derived from it are committed here.",
        "real": "Customers of a retailer in a randomised e-mail test, as published by the author (who does not "
                "state further provenance).",
        "order": "File row order. The file has no timestamp, so this is an assumed arrival order; the order "
                 "bootstrap covers other orders.",
    },
    "asos": {
        "title": "ASOS Digital Experiments Dataset: 78 real online controlled experiments, cumulative per-arm "
                 "statistics at 12- or 24-hour checkpoints",
        "url": "https://osf.io/download/hq8sc/",
        "origin": "https://osf.io/64jsb/ (C. H. B. Liu et al., 'Datasets for Online Controlled Experiments', "
                  "NeurIPS Datasets and Benchmarks track, arXiv:2111.10198)",
        "license": "CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/), as stated on the OSF project.",
        "real": "Real ASOS.com experiments; per-arm aggregates, no per-user rows.",
        "order": "Real time order: the checkpoints are the times the statistics were computed.",
    },
}


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _flag(v: str) -> int:
    v = v.strip()
    if v in ("True", "true", "1"):
        return 1
    if v in ("False", "false", "0"):
        return 0
    raise ValueError(f"not a 0/1 value: {v!r}")


def load_cookie_cats(path: str | Path) -> list[Comparison]:
    """gate_30 (the game's existing gate) is control, gate_40 the treatment; retention_1 and retention_7."""
    arms, r1, r7 = [], [], []
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row["version"] not in ("gate_30", "gate_40"):
                raise ValueError(f"unexpected version {row['version']!r}")
            arms.append(row["version"] == "gate_40")
            r1.append(_flag(row["retention_1"]))
            r7.append(_flag(row["retention_7"]))
    is_t = np.array(arms, dtype=bool)
    order = SOURCES["cookie_cats"]["order"]
    return [Comparison("cookie_cats", f"gate_40 vs gate_30, {m}", m, "gate_30", "gate_40", is_t,
                       np.array(y, dtype=np.int8), order) for m, y in (("retention_1", r1), ("retention_7", r7))]


HILLSTROM_ARMS = ("No E-Mail", "Mens E-Mail", "Womens E-Mail")


def load_hillstrom(path: str | Path) -> dict:
    """Rows per segment in file order, with ``visit`` and ``conversion``."""
    seg, visit, conv = [], [], []
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row["segment"] not in HILLSTROM_ARMS:
                raise ValueError(f"unexpected segment {row['segment']!r}")
            seg.append(row["segment"])
            visit.append(_flag(row["visit"]))
            conv.append(_flag(row["conversion"]))
    return {"segment": np.array(seg), "visit": np.array(visit, dtype=np.int8),
            "conversion": np.array(conv, dtype=np.int8)}


def hillstrom_comparisons(h: dict) -> list[Comparison]:
    out = []
    order = SOURCES["hillstrom"]["order"]
    for control, treatment in (("No E-Mail", "Mens E-Mail"), ("No E-Mail", "Womens E-Mail"),
                               ("Womens E-Mail", "Mens E-Mail")):
        keep = (h["segment"] == control) | (h["segment"] == treatment)
        for m in ("visit", "conversion"):
            out.append(Comparison("hillstrom", f"{treatment} vs {control}, {m}", m, control, treatment,
                                  h["segment"][keep] == treatment, h[m][keep], order))
    return out


@dataclass
class Checkpointed:
    """One comparison published as cumulative per-arm statistics at checkpoints (time order)."""

    experiment: str
    variant: str
    metric: str
    time: list[float]
    n_c: list[int]
    n_t: list[int]
    s_c: list[int]  # conversions, control (mean x count, rounded)
    s_t: list[int]


def load_asos(path: str | Path, metric: str = "1") -> list[Checkpointed]:
    """ASOS metric 1 is binary (variance = mean(1 - mean) to rounding at every checkpoint); the others are not."""
    groups: dict[tuple[str, str], list] = defaultdict(list)
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row["metric_id"] != metric or not row["mean_c"] or not row["mean_t"]:
                continue
            nc, nt = float(row["count_c"]), float(row["count_t"])
            mc, mt = float(row["mean_c"]), float(row["mean_t"])
            if not (0 <= mc <= 1 and 0 <= mt <= 1):
                raise ValueError(f"metric {metric} is not a proportion: {mc}, {mt}")
            groups[(row["experiment_id"], row["variant_id"])].append(
                (float(row["time_since_start"]), int(round(nc)), int(round(nt)), int(round(mc * nc)), int(round(mt * nt))))
    out = []
    for (e, v), rows in sorted(groups.items()):
        rows.sort()
        out.append(Checkpointed(e, v, metric, [r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows],
                                [r[3] for r in rows], [r[4] for r in rows]))
    return out


# --------------------------------------------------------------------------------------------- engine

def chance(stats, consts, n_c: int, s_c: float, n_t: int, s_t: float) -> float | None:
    """Flagsmith's chance to win for a 0/1 metric, or None where Flagsmith shows "collecting data"."""
    if min(n_c, n_t) < consts.RESULTS_MIN_IDENTITIES_PER_VARIANT \
            or min(s_c, s_t) < consts.RESULTS_MIN_CONVERSIONS_PER_VARIANT:
        return None
    inf = stats.compare_to_control(stats.VariantStats(n=int(n_c), sum=float(s_c), sum_squares=float(s_c)),
                                   stats.VariantStats(n=int(n_t), sum=float(s_t), sum_squares=float(s_t)))
    return None if inf is None else inf.chance_to_win


def look_reads(is_t: np.ndarray, y: np.ndarray, looks: int) -> tuple[int, list[tuple[int, int, int, int]]]:
    """The reads at ``looks`` evenly spaced counts of the smaller arm (the contract's planned counts,
    ceil(j * H / looks) with H the smaller arm's final count). Returns (H, [(n_c, s_c, n_t, s_t), ...])."""
    t = is_t.astype(np.int64)
    cn_t = np.cumsum(t)
    cn_c = np.arange(1, len(t) + 1) - cn_t
    cs_t = np.cumsum(y * t)
    cs_c = np.cumsum(y) - cs_t
    m = np.minimum(cn_c, cn_t)
    big_h = int(m[-1])
    planned = [int(math.ceil(j * big_h / looks - 1e-9)) for j in range(1, looks + 1)]
    idx = np.searchsorted(m, planned, side="left")
    return big_h, [(int(cn_c[i]), int(cs_c[i]), int(cn_t[i]), int(cs_t[i])) for i in idx]


@dataclass
class PathResult:
    chances: list[float | None]
    first_exit: dict | None  # {"look", "side"} under the first-95%-or-5% rule
    first_winning_look: int | None  # first read over 95%, whether or not a Losing came first
    final: float | None
    contract: dict  # alpha -> {"outcome", "look", "boundary_z"}


def _side(c: float | None) -> str | None:
    if c is None:
        return None
    return "winning" if c > WIN else "losing" if c < LOSE else None


def score_path(reads: list[tuple[int, int, int, int]], chances: list[float | None], contracts: dict) -> PathResult:
    first_exit = None
    first_win = None
    for k, c in enumerate(chances):
        s = _side(c)
        if s and first_exit is None:
            first_exit = {"look": k + 1, "side": s}
        if s == "winning" and first_win is None:
            first_win = k + 1
    res = {}
    for a, con in contracts.items():
        prior: list[float] = []
        out = {"outcome": "no decision", "look": None, "boundary_z": None}
        for k, ((n_c, _, n_t, _), c) in enumerate(zip(reads, chances)):
            d = evaluate(con, prior, Observation(n_c, n_t, c))
            if d.counted:
                prior.append(d.fraction)
            if d.outcome in ("win", "loss", "horizon"):
                out = {"outcome": "no decision" if d.outcome == "horizon" else d.outcome, "look": k + 1,
                       "boundary_z": None if d.boundary_z is None else round(float(d.boundary_z), 4)}
                break
        res[str(a)] = out
    return PathResult(chances, first_exit, first_win, chances[-1] if chances else None, res)


def _contracts(looks: int, horizon: int, alphas=ALPHAS) -> dict:
    return {a: _contract(a, looks, horizon) for a in alphas}


def _verdict(c: float | None) -> str:
    return {"winning": "Winning", "losing": "Losing"}.get(_side(c) or "", "no clear result")


def _r(c: float | None) -> float | None:
    return None if c is None else round(float(c), 6)


# --------------------------------------------------------------------------------------------- analyses

def replay(stats, consts, comp: Comparison, looks: int = 30, alphas=ALPHAS) -> dict:
    """The real experiment in the dataset's row order, read at ``looks`` evenly spaced counts."""
    big_h, reads = look_reads(comp.is_treatment, comp.y, looks)
    chances = [chance(stats, consts, *r) for r in reads]
    p = score_path(reads, chances, _contracts(looks, big_h, alphas))
    yc, yt = comp.arm(False), comp.arm(True)
    final_verdict = _verdict(p.final)
    fe = p.first_exit
    if fe is None:
        agrees = None
    else:
        agrees = (fe["side"] == "winning" and final_verdict == "Winning") or (fe["side"] == "losing" and final_verdict == "Losing")
    return {
        "dataset": comp.dataset, "comparison": comp.name, "metric": comp.metric,
        "control": comp.control, "treatment": comp.treatment,
        "users": {"control": int(len(yc)), "treatment": int(len(yt))},
        "conversions": {"control": int(yc.sum()), "treatment": int(yt.sum())},
        "rate": {"control": round(float(yc.mean()), 6), "treatment": round(float(yt.mean()), 6)},
        "relative_lift": round(float(yt.mean() / yc.mean() - 1), 6) if yc.mean() > 0 else None,
        "looks": looks, "horizon_smaller_arm": big_h,
        "look_counts_smaller_arm": [min(r[0], r[2]) for r in reads],
        "chance_to_win": [_r(c) for c in chances],
        "first_95_or_5": fe, "first_winning_look": p.first_winning_look,
        "ever_winning": p.first_winning_look is not None,
        "final_chance": _r(p.final), "final_verdict": final_verdict,
        "first_call_agrees_with_final": agrees,
        "contract": p.contract,
    }


@dataclass
class Tally:
    runs: int = 0
    first_winning: int = 0  # first-95%-or-5% rule stops on Winning
    first_losing: int = 0
    ever_winning: int = 0  # any look over 95%
    final_winning: int = 0
    final_losing: int = 0
    contract_win: dict = field(default_factory=dict)
    contract_loss: dict = field(default_factory=dict)
    first_win_looks: list = field(default_factory=list)

    def add(self, p: PathResult) -> None:
        self.runs += 1
        if p.first_exit:
            if p.first_exit["side"] == "winning":
                self.first_winning += 1
                self.first_win_looks.append(p.first_exit["look"])
            else:
                self.first_losing += 1
        if p.first_winning_look is not None:
            self.ever_winning += 1
        s = _side(p.final)
        self.final_winning += s == "winning"
        self.final_losing += s == "losing"
        for a, o in p.contract.items():
            self.contract_win[a] = self.contract_win.get(a, 0) + (o["outcome"] == "win")
            self.contract_loss[a] = self.contract_loss.get(a, 0) + (o["outcome"] == "loss")

    def _rate(self, k: int) -> dict:
        lo, hi = wilson(k, self.runs)
        return {"count": k, "rate": round(k / self.runs, 4), "wilson95": [round(lo, 4), round(hi, 4)]}

    def summary(self) -> dict:
        return {
            "runs": self.runs,
            "first_95_or_5_rule": {"winning": self._rate(self.first_winning), "losing": self._rate(self.first_losing),
                                   "any_call": self._rate(self.first_winning + self.first_losing),
                                   "mean_look_of_winning_stop": round(float(np.mean(self.first_win_looks)), 2)
                                   if self.first_win_looks else None},
            "any_look_over_95": self._rate(self.ever_winning),
            "final_read_only": {"winning": self._rate(self.final_winning), "losing": self._rate(self.final_losing),
                                "any_call": self._rate(self.final_winning + self.final_losing)},
            "contract": {a: {"win": self._rate(self.contract_win[a]), "loss": self._rate(self.contract_loss[a]),
                             "any_call": self._rate(self.contract_win[a] + self.contract_loss[a])}
                         for a in self.contract_win},
        }


def real_aa(stats, consts, dataset: str, arm_name: str, metric: str, y: np.ndarray, *, shuffles: int = 2000,
            looks: int = 30, seed: int = 0, alphas=ALPHAS) -> dict:
    """One arm's real users (arrival order kept) split at random into two equal halves, ``shuffles`` times.
    Complete randomisation: exactly floor(n/2) users get label B each time, so the horizon is fixed in advance."""
    y = np.asarray(y, dtype=np.int64)
    n = len(y)
    rng = np.random.default_rng(seed)
    labels = np.zeros(n, dtype=bool)
    labels[: n // 2] = True
    big_h = n // 2
    contracts = _contracts(looks, big_h, alphas)
    tally = Tally()
    t0 = time.time()
    for _ in range(shuffles):
        is_t = rng.permutation(labels)
        _, reads = look_reads(is_t, y, looks)
        chances = [chance(stats, consts, *r) for r in reads]
        tally.add(score_path(reads, chances, contracts))
    return {"dataset": dataset, "arm": arm_name, "metric": metric, "users": n, "conversions": int(y.sum()),
            "rate": round(float(y.mean()), 6), "split": "complete randomisation into two equal halves, arrival order kept",
            "looks": looks, "horizon_smaller_arm": big_h, "expected_conversions_per_arm_at_horizon": round(float(y.mean()) * big_h, 1),
            "seed": seed, **tally.summary(), "seconds": round(time.time() - t0, 1)}


def order_bootstrap(stats, consts, comp: Comparison, *, orders: int = 1000, looks: int = 30, seed: int = 0,
                    alphas=ALPHAS) -> dict:
    """The real users with their real assignments, in ``orders`` random arrival orders."""
    rng = np.random.default_rng(seed)
    y = comp.y.astype(np.int64)
    big_h = int(min(comp.is_treatment.sum(), (~comp.is_treatment).sum()))
    contracts = _contracts(looks, big_h, alphas)
    tally = Tally()
    t0 = time.time()
    for _ in range(orders):
        p = rng.permutation(len(y))
        _, reads = look_reads(comp.is_treatment[p], y[p], looks)
        chances = [chance(stats, consts, *r) for r in reads]
        tally.add(score_path(reads, chances, contracts))
    return {"dataset": comp.dataset, "comparison": comp.name, "seed": seed, "looks": looks, **tally.summary(),
            "seconds": round(time.time() - t0, 1)}


def checkpoint_replay(stats, consts, ex: Checkpointed, looks_cap: int = 30, alphas=ALPHAS) -> dict:
    """Flagsmith read at every real checkpoint; the contract planned min(checkpoints, ``looks_cap``) looks at
    evenly spaced counts up to the final smaller-arm count, counting a checkpoint once it reaches the next
    planned count (late looks get the boundary for the fraction they have)."""
    reads = list(zip(ex.n_c, ex.s_c, ex.n_t, ex.s_t))
    chances = [chance(stats, consts, *r) for r in reads]
    big_h = min(ex.n_c[-1], ex.n_t[-1])
    looks = max(1, min(len(reads), looks_cap))
    p = score_path(reads, chances, _contracts(looks, big_h, alphas))
    fv = _verdict(p.final)
    fe = p.first_exit
    agrees = None if fe is None else (fe["side"] == "winning" and fv == "Winning") or (fe["side"] == "losing" and fv == "Losing")
    return {"experiment": ex.experiment, "variant": ex.variant, "checkpoints": len(reads), "contract_looks": looks,
            "users_final": {"control": ex.n_c[-1], "treatment": ex.n_t[-1]},
            "rate_final": {"control": round(ex.s_c[-1] / ex.n_c[-1], 6), "treatment": round(ex.s_t[-1] / ex.n_t[-1], 6)},
            "days": round(ex.time[-1], 2),
            "chance_to_win": [_r(c) for c in chances],
            "first_95_or_5": fe, "first_winning_look": p.first_winning_look, "final_chance": _r(p.final),
            "final_verdict": fv, "first_call_agrees_with_final": agrees, "contract": p.contract}


def asos_summary(rows: list[dict]) -> dict:
    n = len(rows)
    fv = defaultdict(int)
    for r in rows:
        fv[r["final_verdict"]] += 1
    called = [r for r in rows if r["first_95_or_5"]]
    win_first = [r for r in rows if r["first_95_or_5"] and r["first_95_or_5"]["side"] == "winning"]
    out = {
        "comparisons": n, "experiments": len({r["experiment"] for r in rows}),
        "final_read": dict(fv),
        "flagsmith_first_call": {
            "any": len(called), "winning": len(win_first),
            "winning_not_winning_at_final": sum(r["final_verdict"] != "Winning" for r in win_first),
            "any_not_matching_final": sum(r["first_call_agrees_with_final"] is False for r in called),
        },
        "ever_winning": sum(r["first_winning_look"] is not None for r in rows),
        "ever_winning_final_not_winning": sum(r["first_winning_look"] is not None and r["final_verdict"] != "Winning" for r in rows),
        "contract": {},
    }
    for a in rows[0]["contract"] if rows else ():
        oc = defaultdict(int)
        for r in rows:
            oc[r["contract"][a]["outcome"]] += 1
        out["contract"][a] = {
            "win": oc["win"], "loss": oc["loss"], "no_decision": oc["no decision"],
            "win_final_not_winning": sum(r["contract"][a]["outcome"] == "win" and r["final_verdict"] != "Winning" for r in rows),
            "loss_final_not_losing": sum(r["contract"][a]["outcome"] == "loss" and r["final_verdict"] != "Losing" for r in rows),
        }
    return out


def load_engine(flagsmith_src: str | None = None, engine: tuple | None = None):
    return engine or flagsmith_source.load(flagsmith_src)


# --------------------------------------------------------------------------------------------- tables

def _pct(x: dict) -> str:
    lo, hi = x["wilson95"]
    return f"{100 * x['rate']:.1f}% ({100 * lo:.1f}-{100 * hi:.1f})"


def _call(c: dict | None) -> str:
    return "none" if c is None else f"{c['side'].capitalize()} at look {c['look']}"


def _contract_cell(o: dict) -> str:
    return {"win": f"win at look {o['look']}", "loss": f"loss at look {o['look']}"}.get(o["outcome"], "no decision")


def markdown(replay: dict | None, aa: dict | None, asos: dict | None) -> str:
    """The tables docs/REAL-DATA.md quotes, printed from the committed JSON (no typed-in figures)."""
    out: list[str] = []
    if replay:
        out += ["### Replay in row order", "",
                "| Comparison | Users (control / treatment) | Rate (control / treatment) | Flagsmith's first 95%/5% call | "
                "First look over 95% | Final read | Contract alpha 0.05 | Contract alpha 0.10 |",
                "|---|---|---|---|---|---|---|---|"]
        for r in replay["replay_in_row_order"]:
            out.append(
                f"| {r['dataset']}: {r['comparison']} | {r['users']['control']:,} / {r['users']['treatment']:,} | "
                f"{100 * r['rate']['control']:.2f}% / {100 * r['rate']['treatment']:.2f}% | {_call(r['first_95_or_5'])} | "
                f"{r['first_winning_look'] or 'never'} | {r['final_verdict']} ({100 * r['final_chance']:.1f}%) | "
                f"{_contract_cell(r['contract']['0.05'])} | {_contract_cell(r['contract']['0.1'])} |")
        ob = replay["order_bootstrap"]
        out += ["", f"### Order bootstrap ({ob['orders']} random arrival orders of the same real users and assignments)", "",
                "| Comparison | First call Winning | First call Losing | Final read Winning / Losing | "
                "Contract 0.05 win / loss | Contract 0.10 win / loss |", "|---|---|---|---|---|---|"]
        for b in ob["results"]:
            f, fr, c5, c10 = b["first_95_or_5_rule"], b["final_read_only"], b["contract"]["0.05"], b["contract"]["0.1"]
            out.append(f"| {b['dataset']}: {b['comparison']} | {_pct(f['winning'])} | {_pct(f['losing'])} | "
                       f"{100 * fr['winning']['rate']:.1f}% / {100 * fr['losing']['rate']:.1f}% | "
                       f"{100 * c5['win']['rate']:.1f}% / {100 * c5['loss']['rate']:.1f}% | "
                       f"{100 * c10['win']['rate']:.1f}% / {100 * c10['loss']['rate']:.1f}% |")
    if aa:
        out += ["", f"### Real-data A/A ({aa['shuffles']:,} random splits of one arm's real users, {aa['looks']} looks)", "",
                "| Users split | Rate | Conversions per arm at the horizon | First 95%/5% rule: false Winning | "
                "Any look over 95% | Final read only: false Winning | Contract 0.10: false win | Contract 0.05: false win | "
                "Any false call: first rule / contract 0.05 |", "|---|---|---|---|---|---|---|---|---|"]
        for r in aa["results"]:
            f, c5, c10 = r["first_95_or_5_rule"], r["contract"]["0.05"], r["contract"]["0.1"]
            out.append(
                f"| {r['dataset']} {r['arm']}, {r['metric']} ({r['users']:,}) | {100 * r['rate']:.2f}% | "
                f"{r['expected_conversions_per_arm_at_horizon']:,.0f} | {_pct(f['winning'])} | {_pct(r['any_look_over_95'])} | "
                f"{_pct(r['final_read_only']['winning'])} | {_pct(c10['win'])} | {_pct(c5['win'])} | "
                f"{100 * f['any_call']['rate']:.1f}% / {100 * c5['any_call']['rate']:.1f}% |")
        runs = sum(r["runs"] for r in aa["results"])
        fw = sum(r["first_95_or_5_rule"]["winning"]["count"] for r in aa["results"])
        frw = sum(r["final_read_only"]["winning"]["count"] for r in aa["results"])
        c10w = sum(r["contract"]["0.1"]["win"]["count"] for r in aa["results"])
        c5w = sum(r["contract"]["0.05"]["win"]["count"] for r in aa["results"])
        out += ["", f"Pooled over the {len(aa['results'])} splits ({runs:,} A/A runs): the first-95% rule ships {fw:,} "
                f"({100 * fw / runs:.1f}%), the final read alone {frw:,} ({100 * frw / runs:.1f}%), the contract at "
                f"alpha 0.10 {c10w:,} ({100 * c10w / runs:.1f}%) and at alpha 0.05 {c5w:,} ({100 * c5w / runs:.1f}%)."]
    if asos:
        s = asos["summary"]
        fc = s["flagsmith_first_call"]
        fr = s["final_read"]
        out += ["", f"### ASOS: {s['comparisons']} real comparisons from {s['experiments']} experiments, "
                "read at every real checkpoint", "", "| | Count |", "|---|---|",
                f"| Final read Winning / Losing / no clear result | {fr.get('Winning', 0)} / {fr.get('Losing', 0)} / "
                f"{fr.get('no clear result', 0)} |",
                f"| Flagsmith crossed 95% or 5% at some checkpoint (first call) | {fc['any']} |",
                f"| ... first call Winning | {fc['winning']} |",
                f"| ... first call Winning, but not Winning at the final read | {fc['winning_not_winning_at_final']} |",
                f"| ... first call (either side) not matching the final read | {fc['any_not_matching_final']} |",
                f"| Over 95% at some checkpoint, not Winning at the final read | {s['ever_winning_final_not_winning']} |"]
        for a, c in s["contract"].items():
            out.append(f"| Contract alpha {a}: win / loss / no decision | {c['win']} / {c['loss']} / {c['no_decision']} |")
            out.append(f"| Contract alpha {a}: win not Winning at the final read / loss not Losing at it | "
                       f"{c['win_final_not_winning']} / {c['loss_final_not_losing']} |")
    return "\n".join(out) + "\n"
