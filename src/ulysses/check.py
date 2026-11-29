"""``ulysses check``: can you trust Flagsmith's "Winning" yet? Read only, no contract, no keys to sign with.

Flagsmith's docs call a variation Winning once its chance to win passes 95%. That number is fair the
first time you read it; read it every few minutes and ship the first time it says Winning, and do-nothing
variations ship far more often than 5% of the time (docs/STATISTICS.md). This module takes one read of an
experiment's results and, for each treatment, sets Flagsmith's chance to win against the boundary a Ulysses
contract with default settings would require at the experiment's current size.

The convention, because nothing was signed before the data existed:

* The boundary is the contract's own: Lan-DeMets O'Brien-Fleming alpha spending, two-sided at ``alpha``
  (default 0.05), split evenly over the treatments (Bonferroni), as ``contract.draft`` does.
* The information fraction is identities per arm (the smaller of control and the treatment) over the
  planned identities per arm, which the caller gives or derives from the smallest lift that matters.
* This read is treated as look K of K evenly spaced looks up to the current fraction (K = ``looks``,
  default 1). With K = 1 the boundary is the most lenient any plan gives at this fraction: with a spending
  function, earlier looks spend alpha that this look then cannot, so every earlier look only raises it.
  The check therefore never calls a Winning premature because of a look it has to assume.
* At or past the planned size the read is the final look, which spends all of alpha that is left.

Guardrails get the contract's one-sided Pocock-type boundary at alpha 0.01 (split the same way), on
Flagsmith's chance that the treatment moved the guardrail the wrong way. The sample-ratio check is the
contract's chi-square on Flagsmith's exposure counts against the split Flagsmith's rollout serves.

The only arithmetic is the boundary and z = Phi^-1(chance to win); every number checked is Flagsmith's.
Nothing here writes to Flagsmith. The verdict is advisory: only a signed contract makes the rule binding.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any

from . import boundary as bd
from . import srm
from .contract import GUARDRAIL_ALPHA, SRM_MIN_TOTAL, SRM_P_THRESHOLD
from .flagsmith.gateway import CONTROL_KEY, ExperimentInfo, ResultsSnapshot

WINNING = 0.95  # Flagsmith's docs: "Over 95% -> winning"
LOSING = 0.05

# Exit codes (documented in docs/CHECK.md).
EXIT_OK = 0  # no treatment is Winning too early (every Winning crosses the boundary, or nothing is Winning)
EXIT_ERROR = 1  # Flagsmith could not be read, or the arguments are wrong
EXIT_TOO_EARLY = 3  # Flagsmith says Winning for a treatment, and the boundary is not crossed
EXIT_GUARDRAIL = 4  # nothing is Winning too early, but a guardrail crosses its breach boundary
EXIT_NO_VERDICT = 5  # no planned size, and the reading is above the universal floor: it depends on the plan

EXIT_CODES = {
    "0": "no treatment Winning too early (every Winning crosses the boundary, or nothing is Winning)",
    "3": "Flagsmith says Winning, boundary not crossed (at this plan, or under any plan)",
    "4": "a guardrail crosses its breach boundary",
    "5": "no planned size and none could be assumed, and the reading is above the universal floor: no verdict",
    "1": "error",
}


def _pct(x: float | None) -> str:
    from .decision import _pct as pct

    return pct(x)


def _short(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:.2f}%"


def _frac(t: float) -> str:
    p = t * 100
    return f"{p:.0f}%" if p >= 1 else f"{p:.1f}%"


def posthoc_fractions(t: float, looks: int) -> tuple[list[float], bool]:
    """The fractions of K evenly spaced looks ending at ``t`` (capped at 1), and whether this is the final look."""
    if looks < 1:
        raise ValueError("looks must be at least 1")
    final = t >= 1.0 - 1e-9
    t = min(t, 1.0)
    return [t * j / looks for j in range(1, looks + 1)], final


def win_boundary(t: float, looks: int, alpha: float) -> float | None:
    """The two-sided O'Brien-Fleming-type z a default contract needs at fraction ``t`` (None: no stop possible)."""
    if t <= 0:
        return None
    fr, final = posthoc_fractions(t, looks)
    return bd.spending_boundaries(fr, alpha, final_spends_all=final)[-1]


def guardrail_boundary(t: float, looks: int, alpha: float) -> float | None:
    if t <= 0:
        return None
    fr, final = posthoc_fractions(t, looks)
    return bd.one_sided_boundaries(fr, alpha, final_spends_all=final)[-1]


# ---- with no planned size ----------------------------------------------------------------------
#
# The universal floor. For any group-sequential rule with total two-sided level a (any spending function,
# any number of looks, any fractions, any planned size), the boundary b_k at every look k satisfies
#
#     P0(|Z_k| > b_k) <= P0(the rule stops at some look <= k) <= a,   so   b_k >= Phi^-1(1 - a/2).
#
# (The event |Z_k| > b_k is contained in "crossed at look k or before".) Split over m treatments the
# level is a/m, so no plan of any size accepts a chance to win below 1 - a/(2m): 97.5% for one treatment
# at alpha 0.05. Equality needs a single look that spends all of a, which is what the check's default
# convention (K = 1) reaches at or past the planned size. tests/test_check.py checks this against
# ``boundary.spending_boundaries`` numerically. The guardrail rule is one-sided at g, so its floor is
# Phi^-1(1 - g) by the same argument.

DEFAULT_MIN_LIFT = 0.10  # the assumed smallest relative lift that matters, when nobody says
DEFAULT_POWER = 0.8


def win_floor(alpha: float, comparisons: int = 1) -> float:
    """The smallest z any stop rule at two-sided ``alpha`` (split over ``comparisons``) can call a win at."""
    from scipy.special import ndtri

    return float(ndtri(1 - alpha / max(1, comparisons) / 2))


def guardrail_floor(alpha: float, comparisons: int = 1) -> float:
    from scipy.special import ndtri

    return float(ndtri(1 - alpha / max(1, comparisons)))


def max_planned_per_arm(z: float, identities_per_arm: int, looks: int, alpha: float, *,
                        one_sided: bool = False) -> int | None:
    """The largest planned size per arm at which this read (``z`` at ``identities_per_arm``) crosses.

    ``alpha`` is the per-comparison level. The boundary falls as the fraction n/N grows, so the read crosses
    for every plan N up to the value returned and for none above it. None: it crosses under no plan.
    Exact against :func:`win_boundary` (or :func:`guardrail_boundary`), not an approximation of it.
    """
    n = int(identities_per_arm)
    if n < 1:
        return None
    fn = guardrail_boundary if one_sided else win_boundary

    def crosses(planned: int) -> bool:
        b = fn(n / planned, looks, alpha)
        return b is not None and z >= b

    if not crosses(n):  # at or past the planned size: the most lenient boundary this convention gives
        return None
    lo, hi = n, 2 * n
    cap = n * 10**9
    while crosses(hi):
        lo, hi = hi, hi * 2
        if hi > cap:
            return cap
    while hi - lo > 1:  # crosses(lo), not crosses(hi)
        mid = (lo + hi) // 2
        if crosses(mid):
            lo = mid
        else:
            hi = mid
    return lo


@dataclass(frozen=True)
class ArmVerdict:
    arm: str
    chance_to_win: float | None
    """Flagsmith's chance to win for this treatment on the primary metric, as Flagsmith reports it."""
    lift: float | None
    flagsmith_winning: bool
    """Flagsmith's docs call it Winning (chance to win at or above 95%)."""
    identities_control: int
    identities_treatment: int
    identities_per_arm: int
    """The smaller of the two: the information a comparison has."""
    fraction: float | None
    boundary_z: float | None
    boundary_chance: float | None
    """The chance to win a default contract would need here (None: no stop possible, or no plan)."""
    crosses: bool | None
    verdict: str
    """winning_too_early, trustworthy, not_winning, no_result or no_verdict."""
    message: str
    max_planned_per_arm: int | None = None
    """For a Winning arm: the largest planned size per arm under which this read crosses (None: no plan
    accepts it, or it is not Winning)."""
    any_plan: bool = False
    """True when the verdict holds whatever the planned size (the chance is below the universal floor)."""


@dataclass(frozen=True)
class GuardrailReading:
    name: str
    arm: str
    direction: str
    chance_worse: float | None
    """Flagsmith's chance that the treatment moved the guardrail the wrong way."""
    boundary_chance: float | None
    state: str
    """pass, breach, no_result or no_verdict."""
    message: str
    max_planned_per_arm: int | None = None
    """With no planned size: the largest planned size per arm under which this reading is a breach."""


@dataclass
class CheckReport:
    experiment: dict[str, Any]
    metric: str | None
    alpha: float
    comparisons: int
    comparison_alpha: float
    guardrail_alpha: float
    looks: int
    planned_per_arm: int | None
    planned_from: str | None
    arms: list[ArmVerdict]
    guardrails: list[GuardrailReading]
    sample_ratio: dict | None
    exit_code: int
    summary: str
    notes: list[str] = field(default_factory=list)
    convention: str = ""
    binding: str = ""
    read_only: str = ("Read only: Ulysses sent GET requests to Flagsmith and wrote nothing. "
                      "It did not refresh the results, so the numbers are as of Flagsmith's last computation.")
    headline: str = ""
    """One plain sentence for someone who is not a statistician: ship or not, and why."""
    planned_assumed: bool = False
    """True when the planned size is Ulysses' stated default assumption, not one the caller gave."""
    floor_chance: float | None = None
    """The universal floor: no stop rule of any planned size accepts a chance to win below this."""

    @property
    def trustworthy(self) -> list[str]:
        return [a.arm for a in self.arms if a.verdict == "trustworthy"]

    @property
    def too_early(self) -> list[str]:
        return [a.arm for a in self.arms if a.verdict == "winning_too_early"]

    def to_dict(self) -> dict:
        d = asdict(self)
        d["trustworthy"] = self.trustworthy
        d["winning_too_early"] = self.too_early
        d["exit_codes"] = EXIT_CODES
        return d


def convention_text(alpha: float, comparisons: int, looks: int) -> str:
    split = (f", split over {comparisons} treatments (alpha {alpha / comparisons:.4g} each, Bonferroni)"
             if comparisons > 1 else "")
    lookw = ("this read is taken as the first and only look so far: the most lenient boundary any plan gives "
             "at this size, since every earlier look only makes it stricter. If you or anyone has acted on "
             "earlier reads, pass --looks K for K reads in all" if looks == 1 else
             f"this read is taken as look {looks} of {looks} evenly spaced looks up to the current size")
    return (f"Boundary: Lan-DeMets O'Brien-Fleming alpha spending at alpha {alpha:g} two-sided, the default of a "
            f"Ulysses contract{split}. Nothing was signed before the data, so {lookw}. At or past the planned size "
            "the read is the final look and spends all of alpha. Guardrails: one-sided Pocock-type spending at "
            f"alpha {GUARDRAIL_ALPHA:g}.")


BINDING = ("This is advisory. Nothing stops anyone from reading again, moving the planned size or shipping "
           "anyway; only a stop rule signed before the data (a Ulysses contract) makes the rule binding.")


def evaluate(
    identities: dict[str, int],
    chance_to_win: dict[str, float | None],
    *,
    planned_per_arm: int | None,
    looks: int = 1,
    alpha: float = 0.05,
    control: str = CONTROL_KEY,
    lifts: dict[str, float | None] | None = None,
    guardrails: dict[str, tuple[str, dict[str, float | None]]] | None = None,
    split: dict[str, float] | None = None,
    metric: str | None = None,
    experiment: dict[str, Any] | None = None,
    planned_from: str | None = None,
    notes: list[str] | None = None,
    planned_assumed: bool = False,
) -> CheckReport:
    """Check one read. Pure: numbers in, verdicts out.

    ``chance_to_win`` maps each treatment key to Flagsmith's chance to win on the primary metric (None while
    Flagsmith shows no result). ``identities`` has every arm, control included. ``guardrails`` maps a guardrail
    name to (its expected direction, {treatment: Flagsmith's chance it got worse}).

    With no ``planned_per_arm`` the check still says what is true for every plan: a Winning below the universal
    floor (:func:`win_floor`) is too early under any plan (exit 3); above it, the verdict depends on the plan,
    so it gives the largest planned size under which the read would cross and no verdict (exit 5).
    ``planned_assumed`` marks ``planned_per_arm`` as an assumption, which the messages and the headline say.
    """
    if not (0 < alpha < 1):
        raise ValueError("alpha must be between 0 and 1")
    if looks < 1:
        raise ValueError("looks must be at least 1")
    if planned_per_arm is not None and planned_per_arm < 1:
        raise ValueError("the planned size per arm must be at least 1")
    notes = list(notes or [])
    treatments = [a for a in chance_to_win if a != control]
    m = max(1, len(treatments))
    a_c = alpha / m
    g_alpha = GUARDRAIL_ALPHA / m
    floor_z = win_floor(alpha, m)
    floor_ch = bd.z_to_chance(floor_z)
    g_floor_z = guardrail_floor(GUARDRAIL_ALPHA, m)
    nc = int(identities.get(control, 0))
    arms: list[ArmVerdict] = []
    fractions: dict[str, float | None] = {}
    per_arm_n: dict[str, int] = {}
    rule = f"a stop rule at alpha {alpha:g}" + (f" over {m} treatments" if m > 1 else "")
    assumed = (f" (assuming the plan was {planned_per_arm} per arm; the real plan is unknown)"
               if planned_assumed and planned_per_arm is not None else "")
    for arm in treatments:
        ctw = chance_to_win.get(arm)
        nt = int(identities.get(arm, 0))
        n = min(nc, nt)
        per_arm_n[arm] = n
        winning = ctw is not None and ctw >= WINNING
        t = None if planned_per_arm is None else n / planned_per_arm
        fractions[arm] = t
        b = None if t is None else win_boundary(t, looks, a_c)
        b_ch = bd.z_to_chance(b)
        crosses = None
        z = None if ctw is None else bd.chance_to_z(ctw)
        cap: int | None = None
        any_plan = False
        if winning:
            cap = max_planned_per_arm(z, n, looks, a_c) if z >= floor_z else None
            any_plan = cap is None
        lookw = "" if looks == 1 else f", read as look {looks} of {looks},"
        anyplan_msg = (f"Flagsmith says Winning ({_short(ctw)}). Too early to trust under any plan: no stop rule "
                       f"at alpha {alpha:g}" + (f" over {m} treatments" if m > 1 else "") + lookw
                       + (f" calls a win below {_pct(floor_ch)}, whatever size was planned." if looks == 1 else
                          " calls a win at this reading, whatever size was planned."))
        if ctw is None:
            verdict, msg = "no_result", ("Flagsmith has no result yet (it needs 50 identities per arm, and 5 "
                                         "conversions per arm for a conversion metric).")
        elif t is None:
            if winning and any_plan:
                verdict, msg = "winning_too_early", anyplan_msg
            elif winning:
                verdict, msg = "no_verdict", (f"Flagsmith says Winning ({_short(ctw)}). Trustworthy only if you "
                                              f"planned at most {cap} identities per arm (it has {n}); with a "
                                              "larger plan it is too early. No verdict: pass --planned-per-arm N, "
                                              "or --min-lift for the smallest lift that matters.")
            else:
                verdict, msg = "not_winning", f"Not winning ({_short(ctw)})."
        else:
            crosses = b is not None and z >= b
            where = f"at {_frac(t)} of the planned size" if t < 1 else "at the planned size (the final look)"
            if crosses:
                verdict = "trustworthy"
                lead = f"Flagsmith says Winning ({_short(ctw)}). " if winning else \
                    f"Flagsmith does not call it Winning ({_short(ctw)}), but "
                msg = (f"{lead}Trustworthy: crosses the boundary ({where}{assumed} {rule} needs {_pct(b_ch)})."
                       if winning else f"{lead}it crosses the boundary ({where}{assumed} {rule} needs {_pct(b_ch)}).")
                if assumed and cap is not None:
                    msg += f" That holds for any plan up to {cap} identities per arm."
            elif winning and any_plan and assumed:
                verdict, msg = "winning_too_early", anyplan_msg
            elif winning:
                verdict = "winning_too_early"
                need = (f"no stop rule at alpha {alpha:g} can call a win at all" if b is None
                        else f"{rule} needs {_pct(b_ch)}")
                msg = f"Flagsmith says Winning ({_short(ctw)}). Too early to trust: {where}{assumed} {need}."
                if assumed and cap is not None:
                    msg += f" It would be trustworthy only if you planned at most {cap} identities per arm."
            else:
                verdict = "not_winning"
                lost = b is not None and z <= -b
                if lost:
                    msg = (f"Not winning ({_short(ctw)}): it crosses the loss boundary ({where}{assumed} {rule} "
                           f"calls a loss under {_pct(1 - b_ch)}).")
                elif ctw <= LOSING:
                    msg = (f"Not winning: Flagsmith says Losing ({_short(ctw)}), but that is too early to trust "
                           f"either ({where} a loss needs under {_pct(None if b_ch is None else 1 - b_ch)}).")
                else:
                    msg = f"Not winning ({_short(ctw)})."
        arms.append(ArmVerdict(arm=arm, chance_to_win=ctw, lift=(lifts or {}).get(arm), flagsmith_winning=winning,
                               identities_control=nc, identities_treatment=nt, identities_per_arm=n,
                               fraction=None if t is None else round(t, 6),
                               boundary_z=None if b is None else round(b, 4), boundary_chance=b_ch, crosses=crosses,
                               verdict=verdict, message=msg, max_planned_per_arm=cap,
                               any_plan=bool(winning and any_plan and verdict == "winning_too_early")))

    rows: list[GuardrailReading] = []
    for name, (direction, worse) in (guardrails or {}).items():
        for arm in treatments:
            cw = worse.get(arm)
            t = fractions.get(arm)
            way = {"not_increase": "go up", "not_decrease": "go down"}.get(direction, "worse")
            if cw is None:
                rows.append(GuardrailReading(name, arm, direction, None, None, "no_result",
                                             f"{name}: Flagsmith has no result yet for {arm}."))
                continue
            if t is None:
                gz = bd.chance_to_z(cw)
                g_cap = (max_planned_per_arm(gz, per_arm_n.get(arm, 0), looks, g_alpha, one_sided=True)
                         if gz >= g_floor_z else None)
                if g_cap is None:
                    rows.append(GuardrailReading(name, arm, direction, cw, None, "pass",
                                                 f"{name}: Flagsmith gives {_short(cw)} that {arm} made it {way}; "
                                                 f"a guardrail at alpha {GUARDRAIL_ALPHA:g} calls no breach at "
                                                 "this reading under any plan. No breach."))
                else:
                    rows.append(GuardrailReading(name, arm, direction, cw, None, "no_verdict",
                                                 f"{name}: Flagsmith gives {_short(cw)} that {arm} made it {way}; "
                                                 f"a breach if you planned at most {g_cap} identities per arm. No "
                                                 "verdict without a planned size.", max_planned_per_arm=g_cap))
                continue
            gb = guardrail_boundary(t, looks, g_alpha)
            g_ch = bd.z_to_chance(gb)
            breach = gb is not None and bd.chance_to_z(cw) >= gb
            state = "breach" if breach else "pass"
            msg = (f"{name}: Flagsmith gives {_short(cw)} that {arm} made it {way}; a guardrail at alpha "
                   f"{GUARDRAIL_ALPHA:g} calls a breach at {_pct(g_ch)}. "
                   + ("Breach: do not ship this treatment." if breach else "No breach."))
            rows.append(GuardrailReading(name, arm, direction, cw, g_ch, state, msg))

    sample = None
    if split:
        arms_in = [a for a in split if a in identities or a == control]
        if len(arms_in) >= 2:
            s = srm.check({a: int(identities.get(a, 0)) for a in arms_in}, {a: split[a] for a in arms_in},
                          SRM_P_THRESHOLD, SRM_MIN_TOTAL)
            sample = s.to_dict()
            if s.state == "mismatch":
                notes.append(f"Sample ratio: the arms do not match the split Flagsmith serves (chi-square p = "
                             f"{s.p_value:.2g}, under {SRM_P_THRESHOLD:g}). The assignment looks broken; no "
                             "verdict here can be trusted until that is explained.")
            elif s.state == "ok":
                notes.append(f"Sample ratio: the arms match the split Flagsmith serves (p = {s.p_value:.2g}).")
            else:
                notes.append(f"Sample ratio: not tested below {SRM_MIN_TOTAL} identities in all arms.")
    if planned_per_arm is not None and any(a.identities_per_arm > planned_per_arm for a in arms):
        notes.append("Past the planned size: the read is taken as the final look.")
    if (planned_per_arm is None or planned_assumed) and any(a.flagsmith_winning for a in arms):
        notes.append(f"A floor that holds for every plan: no stop rule at alpha {alpha:g}"
                     + (f" split over {m} treatments" if m > 1 else "") + f" calls a win below {_pct(floor_ch)}, "
                     "because a rule whose false-win rate is at most alpha can never accept a z that a single "
                     "final look would reject.")

    too_early = [a for a in arms if a.verdict == "winning_too_early"]
    no_verdict = [a for a in arms if a.verdict == "no_verdict"]
    g_open = [r for r in rows if r.state == "no_verdict"]
    breaches = [r for r in rows if r.state == "breach"]
    good = [a for a in arms if a.verdict == "trustworthy"]
    if too_early:
        code = EXIT_TOO_EARLY
        summary = (f"Too early to trust: Flagsmith says Winning for {', '.join(a.arm for a in too_early)}, "
                   "and the boundary is not crossed" + (" under any plan." if all(a.any_plan for a in too_early)
                                                        else "."))
    elif breaches:
        code = EXIT_GUARDRAIL
        summary = f"Guardrail breach: {', '.join(sorted({f'{r.name} ({r.arm})' for r in breaches}))}."
    elif no_verdict or g_open:
        code = EXIT_NO_VERDICT
        summary = ("No verdict: Flagsmith says Winning, but the planned size per arm is unknown." if no_verdict else
                   "No verdict: a guardrail reading would be a breach under a small enough plan, and the planned "
                   "size per arm is unknown.")
    else:
        code = EXIT_OK
        summary = (f"Trustworthy: {', '.join(a.arm for a in good)} crosses the boundary." if good
                   else "Nothing is Winning, so there is nothing to trust yet.")
    if sample and sample["state"] == "mismatch" and code == EXIT_OK and good:
        summary += " But the sample ratio is off: check the assignment before shipping."

    return CheckReport(
        experiment=dict(experiment or {}), metric=metric, alpha=alpha, comparisons=m, comparison_alpha=a_c,
        guardrail_alpha=g_alpha, looks=looks, planned_per_arm=planned_per_arm, planned_from=planned_from,
        arms=arms, guardrails=rows, sample_ratio=sample, exit_code=code, summary=summary, notes=notes,
        convention=convention_text(alpha, m, looks), binding=BINDING,
        headline=headline_text(code, arms, rows, planned_per_arm, planned_assumed,
                               sample is not None and sample["state"] == "mismatch"),
        planned_assumed=bool(planned_assumed and planned_per_arm is not None), floor_chance=floor_ch,
    )


def headline_text(code: int, arms: list[ArmVerdict], guardrails: list[GuardrailReading], planned: int | None,
                  assumed: bool, srm_mismatch: bool = False) -> str:
    """One plain sentence for someone who is not a statistician. It never says more than the verdicts do."""
    def names(xs) -> str:
        return ", ".join(xs)

    if code == EXIT_TOO_EARLY:
        early = [a for a in arms if a.verdict == "winning_too_early"]
        if all(a.any_plan for a in early):
            return (f"Not yet: don't ship {names(a.arm for a in early)}. Flagsmith's \"Winning\" is too early to "
                    "trust, whatever sample size was planned.")
        size = f"a planned {planned} users per arm" + (" (an assumed size, not yours)" if assumed else "")
        return (f"Not yet: don't ship {names(a.arm for a in early)}. Flagsmith's \"Winning\" is too early to trust "
                f"at {size}; keep the experiment running.")
    if code == EXIT_GUARDRAIL:
        b = [r for r in guardrails if r.state == "breach"]
        return (f"Don't ship {names(sorted({r.arm for r in b}))}: it made {names(sorted({r.name for r in b}))} "
                "worse, past its stop rule.")
    if code == EXIT_NO_VERDICT:
        nv = [a for a in arms if a.verdict == "no_verdict"]
        if nv:
            caps = names(f"{a.arm}: at most {a.max_planned_per_arm}" for a in nv)
            return (f"Can't tell yet: the \"Winning\" holds up only if you planned a small enough test ({caps} "
                    "users per arm). Say how many you planned per arm to get a verdict.")
        return ("Can't tell yet: a guardrail would be breached if the planned size was small enough. Say how many "
                "users per arm you planned to get a verdict.")
    good = [a for a in arms if a.verdict == "trustworthy"]
    if good:
        cond = ""
        if assumed and all(a.max_planned_per_arm for a in good):
            cond = f", if your plan was at most {min(a.max_planned_per_arm or 0 for a in good)} users per arm"
        extra = " But the traffic split looks broken: check the assignment first." if srm_mismatch else ""
        return f"Yes: {names(a.arm for a in good)} is a real win by a pre-set stop rule{cond}.{extra}"
    if arms and all(a.verdict == "no_result" for a in arms):
        return "Nothing to decide yet: Flagsmith has no results for this experiment so far."
    return "Nothing to ship: no treatment is winning yet."


# ---- from Flagsmith ------------------------------------------------------------------------


def primary_metric(exp: ExperimentInfo, name: str | None = None):
    """The metric Flagsmith's dashboard treats as primary: the first attached goal metric (or the one named)."""
    if name:
        m = exp.metric(name)
        if m is None:
            raise ValueError(f"experiment {exp.id} has no metric {name!r}; it has: "
                             + ", ".join(x.name for x in exp.metrics))
        return m
    goals = [m for m in exp.metrics if not m.is_guardrail]
    if goals:
        return goals[0]
    if exp.metrics:
        return exp.metrics[0]
    raise ValueError(f"experiment {exp.id} has no metrics attached in Flagsmith")


def control_baseline(snap: ResultsSnapshot, metric_id: int | None) -> dict | None:
    """Control's baseline for the primary metric, from Flagsmith's results payload (variants[control])."""
    payload = ((snap.raw or {}).get("results") or {}).get("payload") or {}
    for m in payload.get("metrics") or []:
        if metric_id is not None and m.get("metric_id") != metric_id:
            continue
        c = (m.get("variants") or {}).get(CONTROL_KEY) or {}
        n, s, ss = c.get("n"), c.get("sum"), c.get("sum_squares")
        if not n or s is None:
            return None
        n, s = int(n), float(s)
        mean = s / n
        if ss is not None and abs(float(ss) - s) < 1e-9 and 0 < mean < 1:
            return {"baseline_rate": mean}
        if ss is None:
            return None
        var = float(ss) / n - mean**2
        if mean <= 0 or var <= 0:
            return None
        return {"baseline_mean": mean, "baseline_sd": math.sqrt(var)}
    return None


def planned_size(exp: ExperimentInfo, snap: ResultsSnapshot | None, *, planned_per_arm: int | None,
                 min_lift: float | None, power: float, alpha: float, metric_id: int | None,
                 comparisons: int) -> tuple[int | None, str | None, list[str]]:
    notes: list[str] = []
    if planned_per_arm is not None:
        return planned_per_arm, "given (--planned-per-arm)", notes
    if min_lift is None:
        notes.append("The planned size per arm is unknown: Flagsmith stores none. Pass --planned-per-arm N, or "
                     "--min-lift with the smallest relative lift that matters to size it from control's baseline.")
        return None, None, notes
    from . import horizon

    base = None if snap is None else control_baseline(snap, metric_id)
    if base is None:
        notes.append("Cannot size the experiment from --min-lift: Flagsmith's results carry no usable baseline for "
                     "control on the primary metric. Pass --planned-per-arm N.")
        return None, None, notes
    try:
        p = horizon.plan(min_relative_lift=min_lift, alpha=alpha, power=power, comparisons=comparisons, **base)
    except ValueError as exc:
        notes.append(f"Cannot size the experiment from --min-lift: {exc}. Pass --planned-per-arm N.")
        return None, None, notes
    what = (f"baseline rate {base['baseline_rate'] * 100:.2f}%" if "baseline_rate" in base
            else f"baseline mean {base['baseline_mean']:.4g} (sd {base['baseline_sd']:.4g})")
    notes.append("The baseline is control's, read from these same results. Size the plan with the lift you "
                 "would have chosen before seeing them, or the check means less.")
    return p.identities_per_arm, (f"sized by the horizon helper: {min_lift:.0%} relative lift, {what} in control, "
                                  f"power {power:.0%}, {p.looks} looks"), notes


def check_experiment(
    exp: ExperimentInfo,
    snap: ResultsSnapshot | None,
    *,
    planned_per_arm: int | None = None,
    min_lift: float | None = None,
    power: float = 0.8,
    looks: int = 1,
    alpha: float = 0.05,
    metric: str | None = None,
    default_min_lift: float | None = None,
) -> CheckReport:
    """Map one Flagsmith read (experiment and results) onto :func:`evaluate`.

    ``default_min_lift``: when neither ``planned_per_arm`` nor ``min_lift`` is given, size an *assumed* plan from
    this smallest relative lift (``DEFAULT_MIN_LIFT`` is 10%) and control's baseline, labelled as an assumption
    everywhere it shows. None (the library default) assumes nothing; the CLI passes ``DEFAULT_MIN_LIFT``.
    """
    from .core import flagsmith_split

    pm = primary_metric(exp, metric)
    treatments = [v.key for v in exp.variations if v.key != CONTROL_KEY]
    m = max(1, len(treatments))
    planned, source, notes = planned_size(exp, snap, planned_per_arm=planned_per_arm, min_lift=min_lift,
                                          power=power, alpha=alpha, metric_id=pm.id, comparisons=m)
    assumed = False
    if planned is None and planned_per_arm is None and min_lift is None and default_min_lift:
        p2, src2, notes2 = planned_size(exp, snap, planned_per_arm=None, min_lift=default_min_lift, power=power,
                                        alpha=alpha, metric_id=pm.id, comparisons=m)
        if p2 is not None:
            planned, assumed = p2, True
            source = f"ASSUMED (you gave no plan): {src2}"
            notes = [f"No planned size was given, so Ulysses assumed one: the size that detects a "
                     f"{default_min_lift:.0%} relative lift with {power:.0%} power. That is an assumption, not "
                     "your plan. Pass --planned-per-arm N (or --min-lift) to check against the real one."]
        else:
            notes = notes + [f"No default plan could be assumed either ({n})" for n in notes2[:1]]
    info = {"id": exp.id, "name": exp.name, "status": exp.status, "flag": exp.flag, "environment": exp.environment}
    if snap is None:
        notes.append("Flagsmith has computed no results for this experiment yet.")
        snap = ResultsSnapshot(identities={}, metrics={})
    elif snap.as_of:
        info["results_as_of"] = snap.as_of

    def metric_for(name: str, arm: str):
        got = snap.metrics.get(f"{name}@{arm}")
        if got is None and len(treatments) == 1:
            got = snap.metrics.get(name)
        return got

    chances: dict[str, float | None] = {}
    lifts: dict[str, float | None] = {}
    for arm in treatments:
        r = metric_for(pm.name, arm)
        chances[arm] = None if r is None else r.chance_to_win
        lifts[arm] = None if r is None else r.lift
    guards: dict[str, tuple[str, dict[str, float | None]]] = {}
    for g in exp.metrics:
        if not g.is_guardrail or g.name == pm.name:
            continue
        worse: dict[str, float | None] = {}
        for arm in treatments:
            r = metric_for(g.name, arm)
            inc = None if r is None else r.chance_of_increase()
            worse[arm] = None if inc is None else (inc if g.expected_direction == "not_increase" else 1.0 - inc)
        guards[g.name] = (g.expected_direction, worse)
    if exp.status not in ("running", "paused", "completed"):
        notes.append(f"The experiment is {exp.status or 'in an unknown state'} in Flagsmith.")
    return evaluate(snap.identities, chances, planned_per_arm=planned, looks=looks, alpha=alpha, lifts=lifts,
                    guardrails=guards, split=flagsmith_split(exp), metric=pm.name, experiment=info,
                    planned_from=source, notes=notes, planned_assumed=assumed)


class ReadOnlyFlagsmith:
    """Only the two reads ``check`` needs. Whatever key the client holds, nothing here can write."""

    def __init__(self, gateway):
        self._gw = gateway

    def get_experiment(self, environment: str, experiment_id: int) -> ExperimentInfo:
        return self._gw.get_experiment(environment, experiment_id)

    def get_results(self, environment: str, experiment_id: int) -> ResultsSnapshot | None:
        return self._gw.get_results(environment, experiment_id)


    def list_organisations(self) -> list[dict]:
        return self._gw.list_organisations()

    def list_projects(self, organisation: int) -> list[dict]:
        return self._gw.list_projects(organisation)

    def list_environments(self, project: int) -> list[dict]:
        return self._gw.list_environments(project)


@dataclass(frozen=True)
class EnvironmentMatch:
    environment_key: str
    environment_name: str
    project: str
    organisation: str


def find_environments(gateway, experiment_id: int) -> tuple[list[EnvironmentMatch], list[str]]:
    """Walk organisations -> projects -> environments the key can see and return each one holding
    ``experiment_id`` (GET only; nothing is cached). Also returns notes on environments that could not be read."""
    from .flagsmith.gateway import FlagsmithError

    ro = ReadOnlyFlagsmith(gateway)
    found: list[EnvironmentMatch] = []
    skipped: list[str] = []
    for org in ro.list_organisations():
        for proj in ro.list_projects(org["id"]):
            for env in ro.list_environments(proj["id"]):
                key = env.get("api_key")
                if not key:
                    continue
                try:
                    ro.get_experiment(key, experiment_id)
                except FlagsmithError as exc:
                    if exc.status == 404:
                        continue
                    if exc.status in (401, 403):
                        skipped.append(f"{env.get('name', key)} ({proj.get('name')}): not readable with this key")
                        continue
                    raise
                found.append(EnvironmentMatch(key, str(env.get("name", "")), str(proj.get("name", "")),
                                              str(org.get("name", ""))))
    return found, skipped


def check(gateway, environment: str, experiment_id: int, **kw) -> CheckReport:
    """Read the experiment and its latest results (GET only) and check them."""
    ro = ReadOnlyFlagsmith(gateway)
    exp = ro.get_experiment(environment, experiment_id)
    snap = ro.get_results(environment, experiment_id)
    return check_experiment(exp, snap, **kw)
