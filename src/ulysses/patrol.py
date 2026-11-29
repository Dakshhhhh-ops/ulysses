"""``ulysses patrol``: put the "Winning too early" warning into Flagsmith's own UI, for every experiment.

``ulysses check`` answers for one experiment, on the command line. Patrol walks a whole Flagsmith project:
every running or paused experiment in every environment (or the one named), checked with the same code
(:func:`ulysses.check.check_experiment`). When Flagsmith says Winning for a treatment and the boundary is
not crossed, patrol reports a Feature Health event on that experiment's flag in that environment, through
the project's Feature Health "Webhook" provider, the same mechanism ``health.py`` uses. Flagsmith then shows
the flag as Unhealthy, with the reason, in its feature list. When the Winning becomes trustworthy, stops
being a Winning, or the experiment is no longer running, patrol reports ``healthy`` over its own alert.

Patrol keeps no state of its own. Flagsmith's ``GET /projects/<p>/feature-health/events/`` returns the
latest event per provider, environment and feature, and that is the state:

* a patrol alert is a Webhook event whose first text block's title starts with :data:`MARK`;
* an unhealthy report is sent only when the latest Webhook event for the flag and environment is not
  already the same patrol alert, word for word. The text is built from Flagsmith's numbers alone (no
  clock), so it changes only when Flagsmith's results change. Rerunning patrol on the same results sends
  nothing;
* a ``healthy`` report is sent only over a standing patrol alert, never over another Webhook caller's
  alert (Webhook events carry no external id, so every caller in a project shares one latest-event slot
  per flag and environment). For the same reason a patrol alert is not written over another caller's
  standing Unhealthy event: the run reports that it held back.

No planned size, no verdict: when neither ``--planned-per-arm``, ``--min-lift`` nor a plans file gives an
experiment a planned size, ``check`` returns "no verdict" for a Winning, and patrol marks nothing and
clears nothing for that experiment.

What patrol writes to Flagsmith: Feature Health events through the provider's signed webhook URL, and,
once per project and only if it is missing, the "Webhook" provider itself. Nothing else. The admin key goes
through a transport that refuses every other write before it is sent (:class:`PatrolTransport`), so patrol
cannot refresh results, start, pause, complete, re-weight or edit an experiment.
"""

from __future__ import annotations

import logging
import re
import time
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

import httpx

from . import check as ck
from .flagsmith import health as fh
from .flagsmith.gateway import FlagsmithError

log = logging.getLogger("ulysses.patrol")

MARK = "Ulysses patrol"
DOCS_URL = "https://github.com/Dakshhhhh-ops/ulysses/blob/main/docs/PATROL.md"
PATROLLED = ("running", "paused")
MIN_EVERY_SECONDS = 60

# Exit codes of `ulysses patrol --once` (docs/PATROL.md).
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_TOO_EARLY = 3  # at least one experiment is Winning too early (whether or not its alert was new)


# ---- plans ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Plan:
    planned_per_arm: int | None = None
    min_lift: float | None = None
    power: float = 0.8
    looks: int = 1
    alpha: float = 0.05
    metric: str | None = None
    skip: bool = False
    source: str = "none"

    def kwargs(self) -> dict:
        return {"planned_per_arm": self.planned_per_arm, "min_lift": self.min_lift, "power": self.power,
                "looks": self.looks, "alpha": self.alpha, "metric": self.metric}


_PLAN_KEYS = {"planned_per_arm": int, "min_lift": float, "power": float, "looks": int, "alpha": float,
              "metric": str, "skip": bool}


def _plan_entry(base: Plan, raw: Any, where: str) -> Plan:
    if not isinstance(raw, dict):
        raise ValueError(f"{where}: expected a table, got {type(raw).__name__}")
    unknown = set(raw) - set(_PLAN_KEYS)
    if unknown:
        raise ValueError(f"{where}: unknown key(s) {', '.join(sorted(unknown))}; allowed: {', '.join(_PLAN_KEYS)}")
    vals: dict[str, Any] = {}
    for k, v in raw.items():
        typ = _PLAN_KEYS[k]
        if typ is float and isinstance(v, int) and not isinstance(v, bool):
            v = float(v)
        if not isinstance(v, typ) or (typ is int and isinstance(v, bool)):
            raise ValueError(f"{where}: {k} must be {typ.__name__}")
        vals[k] = v
    if "planned_per_arm" in vals and "min_lift" in vals:
        raise ValueError(f"{where}: give planned_per_arm or min_lift, not both")
    # A size set here replaces the inherited one of the other kind.
    if "planned_per_arm" in vals:
        vals.setdefault("min_lift", None)
    if "min_lift" in vals:
        vals.setdefault("planned_per_arm", None)
    if vals.get("planned_per_arm") is not None and vals["planned_per_arm"] < 1:
        raise ValueError(f"{where}: planned_per_arm must be at least 1")
    if vals.get("looks") is not None and vals["looks"] < 1:
        raise ValueError(f"{where}: looks must be at least 1")
    # ``skip`` is not inherited: ``[default] skip = true`` plus ``[experiment.<id>]`` patrols only those listed.
    vals.setdefault("skip", False)
    return Plan(**{**asdict(base), **vals, "source": where})


@dataclass
class PlanBook:
    """Planned sizes: per experiment id, else per flag name, else the file's ``[default]``, else the CLI."""

    default: Plan = field(default_factory=Plan)
    experiments: dict[int, Plan] = field(default_factory=dict)
    flags: dict[str, Plan] = field(default_factory=dict)

    def for_experiment(self, experiment_id: int, flag: str) -> Plan:
        if experiment_id in self.experiments:
            return self.experiments[experiment_id]
        if flag in self.flags:
            return self.flags[flag]
        return self.default

    @classmethod
    def from_toml(cls, path: str | Path, base: Plan | None = None) -> "PlanBook":
        try:
            data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as exc:
            raise ValueError(f"{path}: not valid TOML ({exc})") from exc
        return cls.from_dict(data, base, name=str(path))

    @classmethod
    def from_dict(cls, data: dict, base: Plan | None = None, name: str = "plans") -> "PlanBook":
        unknown = set(data) - {"default", "experiment", "flag"}
        if unknown:
            raise ValueError(f"{name}: unknown table(s) {', '.join(sorted(unknown))}; "
                             "use [default], [experiment.<id>] and [flag.<name>]")
        base = base or Plan()
        default = _plan_entry(base, data["default"], "[default]") if "default" in data else base
        exps: dict[int, Plan] = {}
        for k, v in (data.get("experiment") or {}).items():
            if not str(k).isdigit():
                raise ValueError(f"{name}: [experiment.{k}] needs a numeric Flagsmith experiment id")
            exps[int(k)] = _plan_entry(default, v, f"[experiment.{k}]")
        flags = {str(k): _plan_entry(default, v, f"[flag.{k}]") for k, v in (data.get("flag") or {}).items()}
        return cls(default=default, experiments=exps, flags=flags)


def parse_every(text: str) -> float:
    """``90s``, ``15m``, ``1h`` or a number of seconds. At least a minute: patrol is not a load test."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smh]?)\s*", text or "")
    if not m:
        raise ValueError(f"cannot read the interval {text!r}; use for example 90s, 15m or 1h")
    secs = float(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600}[m.group(2)]
    if secs < MIN_EVERY_SECONDS:
        raise ValueError(f"the interval must be at least {MIN_EVERY_SECONDS} seconds")
    return secs


# ---- wording ------------------------------------------------------------------------------


def pct_pair(a: float, b: float | None) -> tuple[str, str | None]:
    """Two chances as percentages: one decimal unless more are needed so that a value under 100% never
    reads "100.0%" and two different values never read the same."""
    def fmt(x: float, d: int) -> str:
        return f"{x * 100:.{d}f}"

    def digits(x: float) -> int:
        d = 1
        while x < 1 and float(fmt(x, d)) >= 100 and d < 8:
            d += 1
        return d

    da = digits(a)
    db = None if b is None else digits(b)
    while b is not None and a != b and fmt(a, da) == fmt(b, db) and max(da, db) < 8:
        da, db = da + 1, db + 1
    return fmt(a, da) + "%", (None if b is None else fmt(b, db) + "%")


def _frac(t: float) -> str:
    p = t * 100
    return f"{p:.0f}%" if p >= 1 else f"{p:.1f}%"


def too_early_block(arm: ck.ArmVerdict, report: ck.CheckReport) -> dict:
    """One text block per treatment that is Winning too early. Built from Flagsmith's numbers only."""
    e = report.experiment
    n, plan = arm.identities_per_arm, report.planned_per_arm
    if arm.boundary_chance is None:
        c, _ = pct_pair(arm.chance_to_win, None)
        title = f"{MARK}: Winning too early: {c} at {_frac(arm.fraction)} of planned size, no stop rule can call it yet"
        need = f"at {n:,} of {plan:,} identities per arm no stop rule at alpha {report.alpha:g} can call a win yet"
    else:
        c, b = pct_pair(arm.chance_to_win, arm.boundary_chance)
        title = f"{MARK}: Winning too early: {c} vs {b} needed at {_frac(arm.fraction)} of planned size"
        rule = f"a stop rule at alpha {report.alpha:g}" + (f" over {report.comparisons} treatments"
                                                          if report.comparisons > 1 else "")
        need = f"{rule} needs {b} at {n:,} of {plan:,} identities per arm"
    text = (f"Flagsmith says {arm.arm!r} is Winning on {report.metric!r} (chance to win {c}), but {need}. "
            f"Experiment {e.get('id')} ({e.get('name')}). Shipping on the first read over 95% ships a variation "
            "that does nothing far more often than 5% of the time; wait for the boundary or the planned size. "
            f"Planned size: {report.planned_from}. Advisory: Ulysses changed nothing on the experiment.")
    return {"title": title, "text": text}


def trusted_line(arm: ck.ArmVerdict) -> str:
    c, b = pct_pair(arm.chance_to_win, arm.boundary_chance)
    where = f"at {_frac(arm.fraction)} of planned size" if arm.fraction < 1 else "at the planned size"
    return f"Flagsmith's Winning for {arm.arm!r} is now trustworthy: {c} against {b} needed {where}."


def clear_block(why: str, experiment_id: int | None) -> dict:
    where = f"Experiment {experiment_id}: " if experiment_id is not None else ""
    return {"title": f"{MARK}: cleared", "text": f"{where}{why} The earlier 'Winning too early' alert no longer applies."}


def is_patrol_event(ev: fh.HealthEvent) -> bool:
    blocks = (ev.reason or {}).get("text_blocks") or []
    first = blocks[0] if blocks and isinstance(blocks[0], dict) else {}
    return ev.provider_name == fh.WEBHOOK_PROVIDER and str(first.get("title") or "").startswith(MARK)


def _norm_blocks(blocks: list | None) -> list[tuple[str, str]]:
    return [(str(b.get("title") or ""), str(b.get("text") or b.get("url") or "")) for b in blocks or []
            if isinstance(b, dict)]


def same_reason(ev: fh.HealthEvent, reason: dict) -> bool:
    r = ev.reason or {}
    return (_norm_blocks(r.get("text_blocks")) == _norm_blocks(reason.get("text_blocks"))
            and _norm_blocks(r.get("url_blocks")) == _norm_blocks(reason.get("url_blocks")))


# ---- the transport --------------------------------------------------------------------------


_PROVIDERS_PATH = re.compile(r"^/api/v1/projects/\d+/feature-health/providers/$")


class PatrolTransport(httpx.HTTPTransport):
    """The admin key's only way out: GET anything, POST only to create the project's Feature Health provider."""

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        ok = request.method == "GET" or (request.method == "POST" and _PROVIDERS_PATH.match(request.url.path))
        if not ok:
            raise RuntimeError(f"ulysses patrol refused {request.method} {request.url.path}: it only reads "
                               "experiments and reports Feature Health")
        return super().handle_request(request)


def _http_post(url: str, body: dict, timeout: float = 10.0) -> int:
    # No Authorization header: the signed path is the credential; the admin key never goes to it.
    return httpx.post(url, json=body, timeout=timeout).status_code


# ---- the patrol ------------------------------------------------------------------------------


@dataclass
class Row:
    environment: str
    experiment: int | None
    flag: str
    status: str
    verdict: str
    """too_early, trustworthy, not_winning, no_result, no_verdict, ended, error."""
    action: str
    """reported_unhealthy, unchanged, reported_healthy, none, held_back, would_report_unhealthy,
    would_report_healthy, failed."""
    detail: str = ""
    reason: dict | None = None
    http_status: int | None = None


@dataclass
class RunResult:
    project: int
    rows: list[Row]
    errors: list[str]
    provider_created: bool = False

    @property
    def exit_code(self) -> int:
        if any(r.verdict == "too_early" for r in self.rows):
            return EXIT_TOO_EARLY
        return EXIT_ERROR if self.errors else EXIT_OK

    def to_dict(self) -> dict:
        return {"project": self.project, "rows": [asdict(r) for r in self.rows], "errors": self.errors,
                "provider_created": self.provider_created, "exit_code": self.exit_code}


class Patrol:
    def __init__(self, gateway, project: int, *, plans: PlanBook, environment: str | None = None,
                 webhook_url: str | None = None, create_provider: bool = True, dry_run: bool = False,
                 docs_url: str = DOCS_URL, post: Callable[[str, dict], int] | None = None,
                 sleep: Callable[[float], None] = time.sleep, attempts: int = 3):
        self.fs = gateway
        self.project = int(project)
        self.plans = plans
        self.environment = environment
        self.webhook_url = webhook_url
        self.create_provider = create_provider
        self.dry_run = dry_run
        self.docs_url = docs_url
        self.post = post or _http_post
        self.sleep = sleep
        self.attempts = max(1, attempts)

    # ---- plumbing

    def _webhook(self, result: RunResult) -> str | None:
        if self.webhook_url:
            return self.webhook_url
        provs = self.fs.health_providers(self.project)
        prov = next((p for p in provs if p.name == fh.WEBHOOK_PROVIDER and p.webhook_url), None)
        if prov is None and self.create_provider and not self.dry_run:
            prov = self.fs.create_health_provider(self.project, fh.WEBHOOK_PROVIDER)
            result.provider_created = True
        if prov is not None:
            self.webhook_url = prov.webhook_url
        return self.webhook_url

    def _send(self, url: str, body: dict) -> tuple[bool, int | None, str]:
        err, status = "", None
        for i in range(self.attempts):
            if i:
                self.sleep(0.5 * 2 ** (i - 1))
            try:
                status = int(self.post(url, body))
            except (FlagsmithError, httpx.HTTPError, OSError) as exc:
                text = str(exc).replace(url, fh.redact_webhook(url) or "")
                err = f"cannot reach Flagsmith's Feature Health webhook: {type(exc).__name__}: {text}"[:300]
                continue
            if 200 <= status < 300:
                return True, status, ""
            err = f"Flagsmith answered {status} to the Feature Health webhook"
            if status in (400, 404):
                err += (" (no such provider: the webhook URL is stale)" if status == 404
                        else " (flag or payload refused)")
                break
        return False, status, err

    def _environments(self) -> list[dict]:
        envs = self.fs.list_environments(self.project)
        if self.environment:
            envs = [e for e in envs if self.environment in (e["api_key"], e["name"], str(e["id"]))]
            if not envs:
                raise ValueError(f"project {self.project} has no environment {self.environment!r}")
        return envs

    # ---- one run

    def run(self) -> RunResult:
        result = RunResult(project=self.project, rows=[], errors=[])
        envs = self._environments()
        events = self.fs.health_events(self.project)
        # Latest Webhook event per (feature, environment id): Flagsmith returns only the latest per slot.
        slot: dict[tuple[int | None, int | None], fh.HealthEvent] = {}
        for ev in events:
            if ev.provider_name == fh.WEBHOOK_PROVIDER:
                slot[(ev.feature, ev.environment)] = ev
        url = None
        try:
            url = self._webhook(result)
        except FlagsmithError as exc:
            result.errors.append(f"cannot read or create the project's Feature Health provider: {exc}")
        for env in envs:
            try:
                rows = self.fs.list_experiments(env["api_key"])
            except FlagsmithError as exc:
                result.errors.append(f"cannot list experiments in {env['name']!r}: {exc}")
                continue
            active = [r for r in rows if r["status"] in PATROLLED]
            covered: set[int | None] = set()
            for row in active:
                covered.add(row["feature_id"])
                result.rows.append(self._patrol_one(env, row, slot, url, result))
            # Patrol's own alerts on flags with no running or paused experiment here any more: clear them.
            for (feature, env_id), ev in slot.items():
                if env_id != env["id"] or feature in covered or not ev.unhealthy or not is_patrol_event(ev):
                    continue
                done = next((r for r in rows if r["feature_id"] == feature), None)
                if done:
                    flag, exp_id, status = done["flag"], done["id"], done["status"] or "unknown"
                    block = clear_block(f"Flagsmith shows it {status}, no longer running.", exp_id)
                else:
                    exp_id, status = None, "gone"
                    try:
                        flag = self.fs.feature_name(self.project, feature)
                    except FlagsmithError as exc:
                        result.errors.append(f"cannot read the name of feature {feature}: {exc}")
                        continue
                    block = clear_block("No experiment on this flag is running or paused in this environment "
                                        "any more.", None)
                r = Row(env["name"], exp_id, flag, status, "ended", "none")
                self._report(r, env, flag, "healthy", block, url, result)
                result.rows.append(r)
        return result

    def _patrol_one(self, env: dict, row: dict, slot: dict, url: str | None, result: RunResult) -> Row:
        plan = self.plans.for_experiment(row["id"], row["flag"])
        out = Row(env["name"], row["id"], row["flag"], row["status"], "error", "none")
        if plan.skip:
            out.verdict, out.detail = "skipped", f"skipped by the plans file ({plan.source})"
            return out
        try:
            exp = self.fs.get_experiment(env["api_key"], row["id"])
            snap = self.fs.get_results(env["api_key"], row["id"])
            report = ck.check_experiment(exp, snap, **plan.kwargs())
            if plan.planned_per_arm is not None:
                where = f"plans file {plan.source}" if plan.source.startswith("[") else "--planned-per-arm"
                report.planned_from = f"{plan.planned_per_arm:,} identities per arm, from {where}"
        except (FlagsmithError, ValueError) as exc:
            out.detail = f"cannot check experiment {row['id']}: {exc}"[:300]
            result.errors.append(out.detail)
            return out
        out.flag = exp.flag or out.flag
        too_early = [a for a in report.arms if a.verdict == "winning_too_early"]
        ev = slot.get((exp.feature_id, env["id"]))
        ours = ev is not None and ev.unhealthy and is_patrol_event(ev)
        if too_early:
            out.verdict = "too_early"
            reason = {"text_blocks": [too_early_block(a, report) for a in too_early],
                      "url_blocks": [{"url": self.docs_url, "title": "Why Flagsmith shows this: ulysses patrol"}]}
            out.reason = reason
            out.detail = report.summary
            if ours and same_reason(ev, reason):
                out.action = "unchanged"
                return out
            if ev is not None and ev.unhealthy and not ours:
                out.action = "held_back"
                out.detail = ("another Webhook caller's Unhealthy alert stands on this flag; patrol does not "
                              "write over it (Webhook events share one slot per flag and environment)")
                return out
            self._report(out, env, out.flag, "unhealthy", None, url, result, reason=reason)
            return out
        verdicts = {a.verdict for a in report.arms}
        if "no_verdict" in verdicts:
            out.verdict, out.detail = "no_verdict", ("Flagsmith says Winning, but the planned size is unknown: "
                                                     "no verdict, nothing marked or cleared")
            return out
        out.verdict = "trustworthy" if "trustworthy" in verdicts else (
            "not_winning" if "not_winning" in verdicts else "no_result")
        out.detail = report.summary
        if ours:
            why = {"trustworthy": " ".join(trusted_line(a) for a in report.arms if a.verdict == "trustworthy"),
                   "not_winning": "Flagsmith no longer says Winning for any treatment.",
                   "no_result": "Flagsmith shows no result for the experiment now."}[out.verdict]
            self._report(out, env, out.flag, "healthy", clear_block(why, row["id"]), url, result)
        return out

    def _report(self, row: Row, env: dict, flag: str, status: str, block: dict | None, url: str | None,
                result: RunResult, reason: dict | None = None) -> None:
        if reason is None:
            reason = {"text_blocks": [block],
                      "url_blocks": [{"url": self.docs_url, "title": "Why Flagsmith showed this: ulysses patrol"}]}
        row.reason = reason
        verb = "unhealthy" if status == "unhealthy" else "healthy"
        if self.dry_run:
            row.action = f"would_report_{verb}"
            return
        if not url:
            row.action = "failed"
            row.detail = "no Feature Health webhook URL for the project (provider missing and not created)"
            result.errors.append(row.detail)
            return
        body = {"feature": flag, "environment": env["name"], "status": status, "reason": reason}
        ok, code, err = self._send(url, body)
        row.http_status = code
        if ok:
            row.action = f"reported_{verb}"
        else:
            row.action = "failed"
            row.detail = err
            result.errors.append(f"{env['name']} / {flag}: {err}")


def run_loop(patrol: Patrol, every: float, *, on_result: Callable[[RunResult], None],
             sleep: Callable[[float], None] = time.sleep, runs: int | None = None,
             clock: Callable[[], float] = time.monotonic) -> None:
    """Run every ``every`` seconds (from the start of one run to the next) until ``runs`` runs, or forever.

    A run that fails (Flagsmith unreachable) is reported and the loop goes on."""
    done = 0
    while runs is None or done < runs:
        t0 = clock()
        try:
            on_result(patrol.run())
        except (FlagsmithError, ValueError, httpx.HTTPError) as exc:
            log.warning("patrol run failed: %s", exc)
            on_result(RunResult(project=patrol.project, rows=[], errors=[f"run failed: {exc}"[:300]]))
        done += 1
        if runs is not None and done >= runs:
            break
        sleep(max(0.0, every - (clock() - t0)))
