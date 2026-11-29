"""The contract service's rules, independent of HTTP.

This is the gate. It holds the only Flagsmith client the agent's actions reach
and makes exactly three kinds of Flagsmith write, each only when a check passes:

* ``update_hypothesis``: to record the governing contract hash, amendments,
  deviations and the executed outcome on the experiment itself;
* ``start``: only for a contract whose owner signature verifies, inside its
  start window, and whose experiment is still in ``created``;
* ``complete`` (with Flagsmith's rollout decision): only for an outcome that a
  look produced from Flagsmith's results, whose action is the one the signed
  contract (or a doubly signed amendment) assigns to that outcome, after the
  owner's signed one-tap confirmation (or, for ``keep_control`` only, when the
  contract's signed ``[autonomy]`` clause lists it, so the owner decided in
  advance that it needs no tap), and only while that contract still governs
  (not superseded, voided or deviated).

Before each write the service records an expected write: the experiment, the
kind of change and what Flagsmith must show afterwards, valid for a short
window. An author-less entry in Flagsmith's audit log (every API-key write has
no author) counts as the service's own only if it claims one such record, once,
inside its window, and Flagsmith shows the intended effect. Everything else on
a governed experiment or its flag is a deviation.
"""

from __future__ import annotations

import datetime as _dt
import json
import logging
import re
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Callable

from pydantic import ValidationError

from . import autonomy as au
from . import capability
from . import contract as ct
from . import notify as nt
from . import passkey
from . import signing
from .canonical import content_hash, short_hash
from .decision import FIRES, CountedLook, LookDecision, counted_look, evaluate, observation_from_snapshot
from .flagsmith.gateway import (
    CONTROL_KEY,
    AuditEntry,
    ExperimentInfo,
    FlagsmithError,
    FlagsmithGateway,
    ResultsSnapshot,
    Throttled,
)
from .health import FeatureHealth
from .horizon import plan as horizon_plan
from .store import Store

log = logging.getLogger("ulysses")

ROLES = ("owner", "second_signer")
AUTONOMY = "autonomy"  # proposals.authorised_by: the contract's signed autonomy clause, not a tap
MARK = "[Ulysses]"

# Service policy. A contract outside it needs a signed design.override_reason.
POLICY_MAX_ALPHA = 0.10
POLICY_MAX_GUARDRAIL_ALPHA = 0.10
MIN_CONVERSIONS_AT_HORIZON = 100
SIDE_EFFECT_WINDOW = 60.0  # seconds after a start or complete in which Flagsmith's own extra rows are expected
WARN_CONVERSIONS_AT_HORIZON = 400
LOW_COUNT_WARNING = (
    "About {conv:.0f} expected conversions per arm at the horizon. At counts this low Flagsmith's relative-lift "
    "z is skewed: in the offline calibration the false-loss rate (keep control when there was no effect) ran "
    "above its nominal share, while the false-win rate stayed within it. See docs/STATISTICS.md."
)


class UlyssesError(Exception):
    status = 400

    def __init__(self, message: str, **extra: Any):
        super().__init__(message)
        self.message = message
        self.extra = extra

    def to_dict(self) -> dict:
        return {"error": type(self).__name__, "detail": self.message, **self.extra}


class Refused(UlyssesError):
    """The authorisation boundary said no."""

    status = 403


class NotFound(UlyssesError):
    status = 404


class Invalid(UlyssesError):
    status = 400


class Conflict(UlyssesError):
    status = 409


@dataclass
class Settings:
    public_url: str = "http://127.0.0.1:8200"
    refresh_wait_seconds: float = 120.0
    poll_seconds: float = 3.0
    slack_webhook: str | None = None
    expected_write_window_seconds: float = 600.0
    # Read links (sign_url, card_url, confirm_url, the overview link) stop working this long after minting.
    link_ttl_seconds: float = 24 * 3600.0
    # An enrolment link stops working this long after it is made (and after its first use).
    enrol_ttl_seconds: float = 15 * 60.0
    # The signer session a browser gets when it enrols a key.
    session_ttl_seconds: float = 7 * 24 * 3600.0
    # Only scripts/judge_demo.py --replay sets this, to replay taps recorded before the confirmation carried
    # the looks' evidence chain. The service built by ``ulysses serve`` never accepts that form.
    replay_accepts_earlier_tap_form: bool = False
    health_webhook_url: str | None = None  # Flagsmith Feature Health "Webhook" provider URL (a secret path)
    # The Flagsmith flag that holds the agent's autonomy level per owner (``ulysses.autonomy``). None: no flag
    # is set up, so only the signed contract decides. Set: it is read on every agent call and an unreadable
    # flag counts as "ask".
    autonomy_flag: str | None = None
    autonomy_cache_seconds: float = 3.0


def _rollout_of(exp: ExperimentInfo) -> dict | None:
    """The part of Flagsmith's experiment rollout that decides who sees what."""
    r = (exp.raw or {}).get("experiment_rollout")
    if not isinstance(r, dict):
        return None
    out = {
        "enabled": r.get("enabled"),
        "rollout_percentage": r.get("rollout_percentage"),
        "weights": sorted([[m.get("multivariate_feature_option"), m.get("percentage_allocation")]
                           for m in r.get("multivariate_feature_state_values") or []], key=lambda x: str(x[0])),
        "value": (r.get("feature_state_value") or {}).get("value"),
    }
    return json.loads(json.dumps(out, sort_keys=True, default=str))  # the same shape it has after storage


def flagsmith_split(exp: ExperimentInfo) -> dict[str, float] | None:
    """The split Flagsmith's experiment rollout serves, in percent per variation key, control included.

    Each multivariate option carries its ``percentage_allocation`` of the enrolled identities and
    control takes the remainder (field guide 3.4). None when the rollout cannot be read.
    """
    r = (exp.raw or {}).get("experiment_rollout")
    if not isinstance(r, dict):
        return None
    by_id = {v.option_id: v.key for v in exp.variations if v.option_id is not None}
    out: dict[str, float] = {}
    for m in r.get("multivariate_feature_state_values") or []:
        key = by_id.get(m.get("multivariate_feature_option"))
        if key is None:
            return None
        out[key] = float(m.get("percentage_allocation") or 0)
    if not out or sum(out.values()) > 100:
        return None
    out[CONTROL_KEY] = 100.0 - sum(out.values())
    return out


class Ulysses:
    def __init__(
        self,
        store: Store,
        gateway: FlagsmithGateway,
        settings: Settings | None = None,
        *,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        notify: Callable[[str, dict], None] | None = None,
        notifier: nt.Notifier | None = None,
    ):
        self.store = store
        self._fs = gateway  # the write-capable client; never returned from any method
        self.settings = settings or Settings()
        self.clock = clock
        self.sleep = sleep
        self._notify = notify
        # Asks the owner when an action waits for a tap (ULYSSES_NOTIFY_URL). It authorises nothing.
        self.notifier = notifier
        self._look_locks: dict[tuple[str, str, int], threading.Lock] = {}
        self._locks_guard = threading.Lock()
        # Lifecycle writes (start, complete) the service has sent and not yet seen return, per experiment.
        # Flagsmith run synchronously delivers its audit webhook inside the open write transaction, so
        # anything read back meanwhile shows the state from before the write.
        self._in_flight: dict[tuple[str, int], int] = {}
        self._deferred: dict[tuple[str, int], dict[str, AuditEntry]] = {}
        self._flight_guard = threading.Lock()
        self._repairing = threading.local()
        self.health = FeatureHealth(store, gateway, webhook_url=self.settings.health_webhook_url,
                                    public_url=self.settings.public_url, clock=clock, sleep=sleep)
        self._parsed: dict[str, ct.Contract] = {}  # contract hash -> the contract parsed from that text
        self._autonomy_cache: dict[tuple[str, str | None], tuple[float, au.AutonomyRead]] = {}
        self._autonomy_guard = threading.Lock()

    # ================================================================ the agent-autonomy flag

    def autonomy_read(self, environment: str, owner: str | None) -> au.AutonomyRead | None:
        """What the Flagsmith autonomy flag allows the agent for ``owner``; None when no flag is configured.

        Read from Flagsmith at most every ``autonomy_cache_seconds``. A read that fails, a missing flag or an
        unknown value counts as "ask" (never more autonomy). A change from the last recorded read is stored,
        so the cards and a replay show when the owner flipped it."""
        flag = self.settings.autonomy_flag
        if not flag:
            return None
        key = (environment, owner)
        now = self.clock()
        with self._autonomy_guard:
            hit = self._autonomy_cache.get(key)
            if hit and now - hit[0] < self.settings.autonomy_cache_seconds:
                return hit[1]
        try:
            read = au.from_flag(owner, self._fs.agent_autonomy(environment, owner, flag), flag=flag)
        except FlagsmithError as exc:
            read = au.unreadable(owner, f"Flagsmith did not answer: {exc}", flag=flag)
        with self._autonomy_guard:
            self._autonomy_cache[key] = (now, read)
        self.store.add_autonomy_read(environment=environment, owner=owner, level=read.level, source=read.source,
                                     value=None if read.value is None else str(read.value), detail=read.detail,
                                     now=now)
        return read

    def autonomy_for(self, c: ct.Contract) -> dict:
        """The flag, the contract and the effective level for an agent acting under ``c``."""
        read = self.autonomy_read(c.experiment.environment, c.owner.name)
        signs = c.autonomy is not None
        flag_level = read.level if read else "signed"
        return {"flag": read.to_dict() if read else None, "flag_text": read.words() if read else None,
                "contract": "signed" if signs else "ask", "effective": au.effective(flag_level, signs)}

    def _flag_allows_autonomy(self, c: ct.Contract) -> bool:
        """False when the Flagsmith flag says the agent may not use the signed autonomy clause right now."""
        read = self.autonomy_read(c.experiment.environment, c.owner.name)
        return read is None or read.level == "signed"

    def _owner_of(self, contract_hash: str | None, environment: str | None, experiment_id: int | None
                  ) -> tuple[str | None, str | None, str | None]:
        """(owner, environment, contract hash) that an agent call acts for."""
        if contract_hash:
            row = self.store.contract_row(contract_hash)
            if row:
                return ((row["canonical"].get("owner") or {}).get("name"), row["environment"], contract_hash)
        if environment is not None and experiment_id is not None:
            rows = self.store.contracts_for(environment, int(experiment_id))
            if rows:
                gov = self.store.governing_contract(environment, int(experiment_id)) or rows[-1]
                return ((gov["canonical"].get("owner") or {}).get("name"), environment, gov["hash"])
        return None, environment, None

    def agent_gate(self, call: str, *, contract_hash: str | None = None, environment: str | None = None,
                   experiment_id: int | None = None, owner: str | None = None) -> au.AutonomyRead | None:
        """Refuse an agent call while the Flagsmith autonomy flag grounds the agent ("off") for this owner.

        Called on every agent tool call before anything else. The owner is the contract's (from its hash or
        the experiment's contract), else the one the call names (a draft), else the environment's value."""
        if not self.settings.autonomy_flag:
            return None
        o, env, h = self._owner_of(contract_hash, environment, experiment_id)
        o = o or owner
        env = env or environment
        if env is None:
            return None
        read = self.autonomy_read(env, o)
        if read is not None and read.level == "off":
            reason = au.grounded_reason(read)
            self.store.log_refusal(call, reason, h, self.clock(), environment=env,
                                   experiment_id=None if experiment_id is None else int(experiment_id))
            raise Refused(f"{reason}: the owner has grounded the agent, so every agent call is refused until the "
                          "flag is set back. Nothing was read or changed.", autonomy=read.to_dict())
        return read

    # ================================================================ signers

    def register_signer(self, name: str, public_key: str) -> dict:
        signing.decode_public(public_key)
        existing = self.store.signer(name)
        if existing and existing["public_key"] != public_key:
            raise Conflict(f"signer {name!r} is already registered with a different key; "
                           "a new key needs a rotation signed by the old one")
        other = self.store.signer_by_key(public_key)
        if other and other["name"] != name:
            raise Conflict(f"that public key already belongs to signer {other['name']!r}")
        if not existing:
            with self.store.transaction():
                self.store.add_signer(name, public_key, self.clock())
                self.store.log_signer_event(name, "registered", public_key, self.clock())
        return {"name": name, "public_key": public_key}

    def enrol_token(self, name: str) -> str:
        """A one-time enrolment link token for ``name``, valid for ``settings.enrol_ttl_seconds``."""
        return self.store.new_enrol_token(name, self.clock(), self.settings.enrol_ttl_seconds)

    def enrol_with_token(self, token: str, public_key: str) -> dict:
        """Register the browser's key for the name the link was made for. A GET of the link spends nothing;
        this (the POST carrying the key) spends it. It never replaces a registered key."""
        name = self.store.peek_enrol_token(token, self.clock())
        if not name:
            raise Refused("this enrolment link is not valid, has expired or has been used")
        try:
            signing.decode_public(public_key)
        except signing.SignatureError as exc:
            raise Invalid(str(exc)) from exc
        # Checked before the token is spent, so a bad request does not burn the link.
        other = self.store.signer_by_key(public_key)
        if other and other["name"] != name:
            raise Conflict(f"that public key already belongs to signer {other['name']!r}")
        existing = self.store.signer(name)
        if existing and existing["public_key"] != public_key:
            self.store.log_refusal("enrol", f"{name} is registered; an enrolment link cannot replace a key", None,
                                   self.clock())
            raise Refused(f"{name!r} is already registered; an enrolment link cannot replace a key. The signer "
                          "rotates it with a request signed by the current key (ulysses signer rotate)")
        with self.store.transaction():
            if not self.store.use_enrol_token(token, self.clock()):
                raise Refused("this enrolment link is not valid, has expired or has been used")
            if not existing:
                self.store.add_signer(name, public_key, self.clock())
                self.store.log_signer_event(name, "enrolled", public_key, self.clock())
        return {"name": name, "public_key": public_key}

    def rotation_message(self, name: str, new_key: str) -> bytes:
        """What ``name``'s current key signs to hand the name to ``new_key`` (see ``signing.rotation_message``)."""
        cur = self.store.signer(name)
        if not cur:
            raise NotFound(f"no signer {name!r}")
        return signing.rotation_message(name, cur["public_key"], new_key, self.store.rotation_count(name))

    def rotate_signer_key(self, name: str, new_key: str, signature: str) -> dict:
        """Replace a signer's key, authorised by a signature from the key being replaced. Recorded as an event
        that ``/api/signers/events`` and the audit bundle show. Contracts naming the old key stop verifying."""
        cur = self.store.signer(name)
        if not cur:
            raise NotFound(f"no signer {name!r}")
        try:
            signing.decode_public(new_key)
        except signing.SignatureError as exc:
            raise Invalid(str(exc)) from exc
        if new_key == cur["public_key"]:
            raise Invalid("that is already the signer's key")
        other = self.store.signer_by_key(new_key)
        if other:
            raise Conflict(f"that public key already belongs to signer {other['name']!r}")
        seq = self.store.rotation_count(name)
        msg = signing.rotation_message(name, cur["public_key"], new_key, seq)
        if not signing.is_valid(cur["public_key"], msg, signature):
            self.store.log_refusal("rotate", f"{name}: not signed by the current key", None, self.clock())
            raise Refused(f"a key rotation for {name!r} must be signed by their current key")
        try:
            passkey.check_counter(self.store, cur["public_key"], signature)
        except signing.SignatureError as exc:
            raise Refused(f"key rotation refused: {exc}") from exc
        if not self.store.rotate_signer(name, cur["public_key"], new_key, seq, signature, self.clock()):
            raise Conflict(f"{name!r}'s key changed while the rotation was checked; nothing was changed")
        return {"name": name, "public_key": new_key, "replaced": cur["public_key"], "seq": seq}

    # ======================================================== read links

    def _read_secret(self) -> bytes:
        if getattr(self, "_secret_cache", None) is None:
            self._secret_cache = self.store.service_secret()
        return self._secret_cache

    def read_scope(self, environment: str, experiment_id: int) -> str:
        return capability.experiment_scope(environment, experiment_id)

    def mint_read(self, scope: str) -> str:
        return capability.mint(self._read_secret(), scope, self.clock() + self.settings.link_ttl_seconds)

    def read_allowed(self, scope: str, token: str | None) -> bool:
        return capability.valid(self._read_secret(), scope, token, self.clock())

    def link(self, path: str, contract_hash: str) -> str:
        """``public_url + path`` with a read capability for the experiment ``contract_hash`` governs."""
        row = self.store.contract_row(contract_hash)
        if not row:
            return f"{self.settings.public_url}{path}"
        cap = self.mint_read(self.read_scope(row["environment"], row["experiment_id"]))
        return f"{self.settings.public_url}{path}{'&' if '?' in path else '?'}cap={cap}"

    def overview_link(self) -> str:
        """The operator's link to the contract list: reads every experiment until it expires."""
        return f"{self.settings.public_url}/?cap={self.mint_read(capability.ALL)}"

    def signer_session(self, name: str) -> str:
        cur = self.store.signer(name)
        if not cur:
            raise NotFound(f"no signer {name!r}")
        return capability.session(self._read_secret(), name, cur["public_key"],
                                  self.clock() + self.settings.session_ttl_seconds)

    def session_signer(self, token: str | None) -> str | None:
        return capability.session_signer(self._read_secret(), token, self.clock(),
                                         lambda n: (self.store.signer(n) or {}).get("public_key"))

    # ============================================================== contracts

    def _load(self, h: str) -> tuple[ct.Contract, dict]:
        row = self.store.contract_row(h)
        if not row:
            raise NotFound(f"no contract {h}")
        recomputed = content_hash(row["canonical"])
        if recomputed != h:
            raise Refused(
                "stored contract does not match its hash; it was altered after submission",
                expected=h,
                actual=recomputed,
            )
        known = self._parsed.get(h)
        if known is not None:  # same hash, so the same text that was parsed and checked before
            return known, row
        try:
            c = ct.from_canonical(row["canonical"])
        except ValidationError as exc:
            raise Refused(f"stored contract no longer validates: {exc.errors()[0]['msg']}") from exc
        if c.hash != h:
            raise Refused("stored contract does not round-trip to its hash")
        self._parsed[h] = c
        return c, row

    def _check_signers_registered(self, c: ct.Contract) -> None:
        for role, s in (("owner", c.owner), ("second_signer", c.second_signer)):
            reg = self.store.signer(s.name)
            if not reg:
                raise Invalid(f"{role} {s.name!r} is not a registered signer. Enrol them first: ulysses signer enrol {s.name}")
            if reg["public_key"] != s.public_key:
                raise Invalid(f"the {role} key in the contract is not {s.name!r}'s registered key")

    def _check_experiment_matches(self, c: ct.Contract, exp: ExperimentInfo) -> None:
        ref = c.experiment
        if exp.flag != ref.flag:
            raise Invalid(f"experiment {exp.id} runs on flag {exp.flag!r}, the contract says {ref.flag!r}")
        if ref.control != CONTROL_KEY:
            raise Invalid("Flagsmith's control variation is always keyed 'control'")
        for t in ref.treatments:
            if exp.variation(t) is None:
                raise Invalid(f"flag {exp.flag!r} has no variation keyed {t!r}")
        others = [v.key for v in exp.variations if v.key not in (CONTROL_KEY, *ref.treatments)]
        if others:
            raise Invalid(f"this flag also has {others}; a contract must name every treatment arm "
                          "(experiment.more_treatments), so the error is split across all of them")
        if c.sample_ratio is not None:
            if set(c.sample_ratio.split) != set(ref.arms):
                raise Invalid(f"sample_ratio.split must name exactly the arms {ref.arms}")
            live = flagsmith_split(exp)
            if live is not None:
                weighted = {k: v for k, v in live.items() if v > 0}
                if set(weighted) != set(ref.arms):
                    raise Invalid(f"Flagsmith's rollout gives traffic to {sorted(weighted)}; the contract's arms "
                                  f"are {ref.arms}")
                for k in ref.arms:
                    if abs(live[k] - c.sample_ratio.split[k]) > 0.05:
                        raise Invalid(
                            f"the signed split gives {k} {c.sample_ratio.split[k]}%, but Flagsmith's rollout "
                            f"gives it {live[k]}%. The sample-ratio check would test against the wrong split.")
        m = exp.metric(c.primary_metric.name)
        if m is None:
            raise Invalid(f"primary metric {c.primary_metric.name!r} is not attached to experiment {exp.id}")
        if m.expected_direction not in ("increase", "decrease"):
            raise Invalid(f"{m.name!r} is attached as a guardrail in Flagsmith, not a goal")
        if m.expected_direction != c.primary_metric.direction:
            raise Invalid(
                f"Flagsmith expects {m.name!r} to {m.expected_direction}; the contract says {c.primary_metric.direction}"
            )
        for g in c.guardrails:
            gm = exp.metric(g.name)
            if gm is None:
                raise Invalid(f"guardrail {g.name!r} is not attached to experiment {exp.id}")
            if gm.expected_direction != g.direction:
                raise Invalid(
                    f"Flagsmith has guardrail {g.name!r} as {gm.expected_direction}; the contract says {g.direction}"
                )

    def policy_findings(self, c: ct.Contract) -> tuple[list[str], list[str]]:
        """(problems that need a signed override_reason, warnings shown to the signers)."""
        problems: list[str] = []
        warnings: list[str] = []
        if c.boundary.alpha > POLICY_MAX_ALPHA:
            problems.append(f"alpha {c.boundary.alpha} is above the policy maximum of {POLICY_MAX_ALPHA}")
        if c.horizon.looks < 2:
            problems.append("a single look is not a sequential contract")
        for g in c.guardrails:
            if g.alpha > POLICY_MAX_GUARDRAIL_ALPHA:
                problems.append(f"guardrail {g.name} alpha {g.alpha} is above {POLICY_MAX_GUARDRAIL_ALPHA}")
        d = c.design
        if d and d.baseline_rate and d.min_relative_lift:
            try:
                hp = horizon_plan(min_relative_lift=d.min_relative_lift, baseline_rate=d.baseline_rate,
                                  alpha=c.boundary.alpha, power=d.power or 0.8, looks=c.horizon.looks,
                                  comparisons=c.comparisons)
                if c.horizon.identities_per_arm < hp.identities_per_arm:
                    problems.append(
                        f"horizon {c.horizon.identities_per_arm} per arm is below the {hp.identities_per_arm} "
                        f"needed to detect a {d.min_relative_lift:.0%} lift from {d.baseline_rate:.1%}")
            except ValueError as exc:
                problems.append(f"design cannot be checked: {exc}")
            conv = d.baseline_rate * c.horizon.identities_per_arm
            if conv < MIN_CONVERSIONS_AT_HORIZON:
                problems.append(
                    f"only about {conv:.0f} expected conversions per arm at the horizon; below "
                    f"{MIN_CONVERSIONS_AT_HORIZON} Flagsmith's relative-lift z is too skewed for the guarantee")
            elif conv < WARN_CONVERSIONS_AT_HORIZON:
                warnings.append(LOW_COUNT_WARNING.format(conv=conv))
        elif c.design is None or not c.design.baseline_rate:
            warnings.append("No baseline was recorded, so the service cannot check the horizon against the "
                            "smallest lift you care about.")
        if c.sample_ratio is None:
            warnings.append("No traffic split is signed, so a win can ship even if Flagsmith's exposure counts "
                            "show the split is broken (sample-ratio mismatch).")
        return problems, warnings

    def submit(self, contract: ct.Contract | dict | str) -> dict:
        """Store a draft contract. Accepts a Contract, its canonical dict, or TOML text."""
        try:
            if isinstance(contract, str):
                c = ct.from_toml(contract)
            elif isinstance(contract, dict):
                c = ct.from_canonical(contract)
            else:
                c = contract
        except ValidationError as exc:
            raise Invalid("contract does not validate", errors=_errors(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - TOML errors
            raise Invalid(f"contract could not be read: {exc}") from exc
        self._check_signers_registered(c)
        problems, _ = self.policy_findings(c)
        if problems and not (c.design and c.design.override_reason):
            raise Invalid("this design is outside the service's policy: " + "; ".join(problems)
                          + ". To proceed anyway, put the reason in design.override_reason; the signers will see it.",
                          problems=problems)
        exp = self._fs.get_experiment(c.experiment.environment, c.experiment.experiment)
        self._check_experiment_matches(c, exp)
        supersedes = None
        if c.amendment:
            supersedes = c.amendment.supersedes
            old, old_row = self._load(supersedes)
            if old.experiment != c.experiment:
                raise Invalid("an amendment must govern the same experiment")
            if old.owner != c.owner or old.second_signer != c.second_signer:
                raise Invalid("an amendment keeps the same owner and second signer")
            if old_row["state"] in ("superseded", "executed", "void"):
                raise Conflict(f"contract {short_hash(supersedes)} is {old_row['state']} and cannot be amended")
        h = c.hash
        created = self.store.put_contract(
            h, c.canonical(), c.experiment.environment, c.experiment.experiment, supersedes, self.clock()
        )
        return {**self.contract_status(h), "created": created}

    def draft_for_experiment(
        self,
        *,
        environment: str,
        experiment_id: int,
        owner: str,
        second_signer: str,
        min_relative_lift: float,
        baseline_rate: float | None = None,
        baseline_mean: float | None = None,
        baseline_sd: float | None = None,
        primary_metric: str | None = None,
        hypothesis: str | None = None,
        alpha: float = 0.05,
        power: float = 0.8,
        looks: int | None = None,
        identities_per_arm: int | None = None,
        expected_rate_per_hour: float | None = None,
        start_within_days: int = 30,
        expires_after: str | None = None,
        guardrail_alpha: float = ct.GUARDRAIL_ALPHA,
        horizon_action: str = "keep_control",
        override_reason: str | None = None,
        without_confirmation: list[str] | None = None,
    ) -> dict:
        """Draft a contract from the experiment as Flagsmith describes it, and store it."""
        exp = self._fs.get_experiment(environment, experiment_id)
        treatments = [v.key for v in exp.variations if v.key != CONTROL_KEY]
        if not treatments:
            raise Invalid(f"flag {exp.flag!r} has no treatment variation")
        if len(treatments) > ct.MAX_TREATMENTS:
            raise Invalid(f"flag {exp.flag!r} has {len(treatments)} treatments; a contract covers at most "
                          f"{ct.MAX_TREATMENTS}")
        goals = [m for m in exp.metrics if not m.is_guardrail]
        if primary_metric:
            pm = exp.metric(primary_metric)
            if pm is None:
                raise Invalid(f"metric {primary_metric!r} is not attached to experiment {experiment_id}")
        elif goals:
            pm = goals[0]
        else:
            raise Invalid(f"experiment {experiment_id} has no goal metric attached in Flagsmith")
        o, s = self.store.signer(owner), self.store.signer(second_signer)
        if not o or not s:
            missing = owner if not o else second_signer
            raise Invalid(f"{missing!r} is not a registered signer. Enrol them first: ulysses signer enrol {missing}")
        rate = expected_rate_per_hour
        if rate is None:
            try:
                rate = self._fs.exposure_rate_per_hour(environment, experiment_id)
            except FlagsmithError:
                rate = None
        try:
            hp = horizon_plan(
                min_relative_lift=min_relative_lift, baseline_rate=baseline_rate, baseline_mean=baseline_mean,
                baseline_sd=baseline_sd, alpha=alpha, power=power, looks=looks, exposure_rate_per_hour=rate,
                comparisons=len(treatments),
            )
        except ValueError as exc:
            raise Invalid(str(exc)) from exc
        horizon = ct.Horizon(identities_per_arm=identities_per_arm or hp.identities_per_arm, looks=hp.looks)
        try:
            autonomy = ct.Autonomy(without_confirmation=without_confirmation) if without_confirmation else None
        except ValidationError as exc:
            if "ship_treatment" in (without_confirmation or []):
                self.store.log_refusal("draft", "autonomy clause listed ship_treatment", None, self.clock(),
                                       environment=environment, experiment_id=int(experiment_id))
            raise Invalid("the autonomy clause does not validate", errors=_errors(exc)) from exc
        c = ct.draft(
            experiment=ct.ExperimentRef(
                project=exp.project or 0,
                environment=environment,
                experiment=experiment_id,
                flag=exp.flag,
                treatment=treatments[0],
                more_treatments=treatments[1:] or None,
            ),
            hypothesis=hypothesis or exp.hypothesis.split(MARK)[0].strip() or f"{treatments[0]} beats control on {pm.name}",
            primary_metric=ct.Metric(name=pm.name, direction=pm.expected_direction),
            guardrails=[
                ct.Guardrail(name=m.name, direction=m.expected_direction, alpha=guardrail_alpha)
                for m in exp.metrics
                if m.is_guardrail
            ],
            horizon=horizon,
            owner=ct.Signer(name=owner, public_key=o["public_key"]),
            second_signer=ct.Signer(name=second_signer, public_key=s["public_key"]),
            alpha=alpha,
            actions=ct.Actions(horizon=horizon_action),
            validity=ct.Validity(start_within_days=start_within_days, expires_after=expires_after),
            design=ct.Design(baseline_rate=baseline_rate, min_relative_lift=min_relative_lift, power=power,
                             override_reason=override_reason),
            sample_ratio=_signed_split(exp, [CONTROL_KEY, *treatments]),
            autonomy=autonomy,
        )
        out = self.submit(c)
        out["horizon_plan"] = hp.to_dict()
        return out

    def contract_status(self, h: str) -> dict:
        c, row = self._load(h)
        sigs = self.store.signatures(h)
        signed = {}
        for role in ROLES:
            sig = sigs.get(role)
            signed[role] = None if not sig else {
                "signer": sig["signer"],
                "verified": self._signature_valid(c, h, role),
            }
        start_by = self._start_deadline(h, c)
        unstarted = row["state"] in ("draft", "signed")
        expiry = self._expiry_view(h, c, row["state"])
        problems, warnings = self.policy_findings(c)
        return {
            "hash": h,
            "state": row["state"],
            "experiment": {"environment": c.experiment.environment, "id": c.experiment.experiment,
                           "flag": c.experiment.flag},
            "signatures": signed,
            "needs": self._needs(c, sigs) if row["state"] in ("draft", "signed") else [],
            # The window only bounds the start; once running, the contract governs until it ends.
            "expired": unstarted and ((start_by is not None and self.clock() > start_by)
                                      or bool(expiry and expiry["expired"])),
            "expiry": expiry,
            "expires_in_hours": (None if (start_by is None or not unstarted)
                                 else round((start_by - self.clock()) / 3600, 1)),
            "supersedes": row["supersedes"],
            "declined": self.declined(h),
            "sign_url": self.link(f"/sign/{h}", h),
            "summary": summarise(c),
            "policy": {"problems": problems, "warnings": warnings,
                       "override_reason": c.design.override_reason if c.design else None},
        }

    def contract(self, h: str) -> ct.Contract:
        return self._load(h)[0]

    DECLINED = " declined to sign: "

    def declined(self, h: str) -> str | None:
        """The owner's signed reason for declining this draft, if they declined it."""
        d = self.store.decline(h)
        return f"{d['signer']}{self.DECLINED}{d['reason']}" if d else None

    def decline(self, h: str, signer: str, reason: str, signature: str) -> dict:
        """The owner reads a draft and refuses to sign it, with a signed reason that the cards show."""
        c, row = self._load(h)
        if row["state"] != "draft":
            raise Conflict(f"contract is {row['state']}; only a draft can be declined")
        if signer != c.owner.name:
            raise Refused(f"only the owner ({c.owner.name}) declines this contract")
        reason = " ".join(str(reason).split())[:300]
        if not reason:
            raise Invalid("say why the contract is declined")
        try:
            signing.verify(c.owner.public_key, signing.decline_message(h, reason), signature)
            passkey.check_counter(self.store, c.owner.public_key, signature)
        except signing.SignatureError as exc:
            raise Refused(f"signature rejected: {exc}") from exc
        if self.store.add_decline(h, signer, reason, signature, self.clock()):
            self.store.log_refusal("sign", f"{signer}{self.DECLINED}{reason}", h, self.clock())
        return self.contract_status(h)

    def _needs(self, c: ct.Contract, sigs: dict) -> list[str]:
        roles = ROLES if c.amendment else ("owner",)
        return [r for r in roles if r not in sigs]

    def _signature_valid(self, c: ct.Contract, h: str, role: str) -> bool:
        sig = self.store.signatures(h).get(role)
        if not sig:
            return False
        named = c.owner if role == "owner" else c.second_signer
        reg = self.store.signer(named.name)
        if not reg or reg["public_key"] != named.public_key or sig["signer"] != named.name:
            return False
        return signing.is_valid(named.public_key, signing.contract_message(h, role), sig["signature"])

    def _fully_signed(self, c: ct.Contract, h: str) -> bool:
        roles = ROLES if c.amendment else ("owner",)
        return all(self._signature_valid(c, h, r) for r in roles)

    def _start_deadline(self, h: str, c: ct.Contract) -> float | None:
        root = self._root_hash(h)
        sig = self.store.signatures(root).get("owner")
        if not sig:
            return None
        root_c = self._load(root)[0] if root != h else c
        return sig["received_at"] + root_c.validity.start_within_days * 86400

    def _root_hash(self, h: str) -> str:
        seen = set()
        while True:
            row = self.store.contract_row(h)
            if not row or not row["supersedes"] or h in seen:
                return h
            seen.add(h)
            h = row["supersedes"]

    def sign(self, h: str, role: str, signer: str, signature: str) -> dict:
        if role not in ROLES:
            raise Invalid(f"role must be one of {ROLES}")
        c, row = self._load(h)
        if row["state"] not in ("draft", "signed"):
            raise Conflict(f"contract is {row['state']}; it can no longer be signed")
        named = c.owner if role == "owner" else c.second_signer
        if signer != named.name:
            raise Refused(f"the {role} of this contract is {named.name!r}, not {signer!r}")
        if role == "second_signer" and not c.amendment:
            raise Invalid("the second signer signs amendments; the original contract needs only the owner")
        reg = self.store.signer(signer)
        if not reg or reg["public_key"] != named.public_key:
            raise Refused(f"{signer!r} is not registered with the key named in the contract")
        try:
            signing.verify(named.public_key, signing.contract_message(h, role), signature)
            passkey.check_counter(self.store, named.public_key, signature)
        except signing.SignatureError as exc:
            self.store.log_refusal("sign", str(exc), h, self.clock())
            raise Refused(f"signature rejected: {exc}") from exc
        self.store.add_signature(h, role, signer, signature, self.clock())  # first signature's time is kept
        if self._fully_signed(c, h) and row["state"] == "draft":
            if c.amendment:
                self._activate_amendment(c, h)
            else:
                self.store.cas_contract_state(h, ("draft",), "signed")
        return self.contract_status(h)

    # ============================================================== writes to Flagsmith

    @contextmanager
    def _write_in_flight(self, ref):
        key = (ref.environment, ref.experiment)
        with self._flight_guard:
            self._in_flight[key] = self._in_flight.get(key, 0) + 1
        try:
            yield
        finally:
            with self._flight_guard:
                self._in_flight[key] -= 1
                if not self._in_flight[key]:
                    del self._in_flight[key]

    def write_in_flight(self, environment: str, experiment_id: int) -> bool:
        with self._flight_guard:
            return self._in_flight.get((environment, int(experiment_id)), 0) > 0

    def _judge_deferred(self, ref) -> list[dict]:
        """Judge the audit entries held back while a write was in flight, now that it has returned."""
        with self._flight_guard:
            held = self._deferred.pop((ref.environment, ref.experiment), {})
        out = []
        for entry in held.values():
            try:
                out.append(self.handle_audit(entry, _attempts=3))
            except Exception as exc:  # noqa: BLE001 - the entry is kept and judged again by sync_audit
                log.warning("deferred audit entry %s not judged yet: %s", entry.id, exc)
        try:
            self.drain_notes()
        except Exception as exc:  # noqa: BLE001
            log.warning("deviation notes not drained: %s", exc)
        return out

    def _fault(self, ref, h: str | None, what: str, detail: str, repaired: bool) -> int:
        fid = self.store.add_service_fault(environment=ref.environment, experiment_id=ref.experiment,
                                           contract_hash=h, what=what, detail=detail, repaired=repaired,
                                           now=self.clock())
        log.error("service fault on experiment %s: %s (%s)", ref.experiment, detail,
                  "repaired" if repaired else "NOT repaired")
        self._emit("service_fault", {"hash": h, "experiment": ref.experiment, "what": what, "detail": detail,
                                     "repaired": repaired})
        return fid

    def _expected_status(self, h: str) -> tuple[str, ...] | None:
        row = self.store.contract_row(h)
        st = row["state"] if row else None
        if st in ("active", "decided"):
            return ("running", "paused")
        if st == "executing":
            # The outcome note is written after the pre-signed complete returned, before the state moves on.
            return ("running", "paused", "completed")
        if st == "executed":
            return ("completed",)
        return None

    def _repair_revert(self, c: ct.Contract, h: str, exp: ExperimentInfo, cause: str) -> bool:
        """Flagsmith shows 'created' for an experiment the service started: a lost update, not a deviation.

        Nobody can move an experiment back to 'created' through Flagsmith's API, so this can only be a
        write that saved a stale copy of the row (a PATCH that read it before the start committed).
        Start it again under the same contract and record the fault.
        """
        ref = c.experiment
        if getattr(self._repairing, "on", False):
            return False  # a repair is already running in this thread; it records the outcome
        self._repairing.on = True
        try:
            return self._repair_revert_once(c, h, exp, cause)
        finally:
            self._repairing.on = False

    def _repair_revert_once(self, c: ct.Contract, h: str, exp: ExperimentInfo, cause: str) -> bool:
        ref = c.experiment
        repaired = False
        try:
            self._expect(ref, "start", h, expect={"status": "running"}, also=["rollout", "flag_change"])
            with self._write_in_flight(ref):
                self._fs.start(ref.environment, ref.experiment)
            repaired = self._fs.get_experiment(ref.environment, ref.experiment).status in ("running", "paused")
        except FlagsmithError as exc:
            log.error("could not restore the start of experiment %s: %s", ref.experiment, exc)
        self._fault(ref, h, "status_reverted",
                    f"experiment {ref.experiment} showed status {exp.status!r} after {cause}; the contract had "
                    "started it", repaired)
        self._judge_deferred(ref)
        return repaired

    def _expect(self, ref, kind: str, h: str | None, *, expect: dict, also: list[str] | None = None,
                proposal_id: str | None = None) -> int:
        """Record, before sending it, exactly which write the service is about to make."""
        return self.store.add_expected_write(
            environment=ref.environment, experiment_id=ref.experiment, kind=kind, contract_hash=h,
            proposal_id=proposal_id, expect=expect, also=also or [], now=self.clock(),
            window=self.settings.expected_write_window_seconds,
        )

    def _hypothesis_block(self, c: ct.Contract, h: str) -> str:
        return (
            f"{MARK} Governed by stop contract {h} (owner {c.owner.name}; amendments need {c.second_signer.name}). "
            f"Stop rule: Lan-DeMets O'Brien-Fleming, alpha {c.boundary.alpha} two-sided, up to {c.horizon.looks} looks, "
            f"horizon {c.horizon.identities_per_arm} identities per arm."
        )

    def _append_hypothesis(self, c: ct.Contract, h: str, line: str, *, base: str | None = None) -> None:
        """Append one line to the experiment's hypothesis, idempotently."""
        ref = c.experiment
        if self.write_in_flight(ref.environment, ref.experiment):
            # A PATCH now could save a stale copy of the row over the lifecycle write in flight.
            raise FlagsmithError("a lifecycle write to this experiment is in flight; the note waits")
        exp = self._fs.get_experiment(ref.environment, ref.experiment)
        current = exp.hypothesis if base is None else base
        if base is None and line in current:
            return
        text = (current.rstrip() + "\n" + line) if current.strip() else line
        aid = self.store.log_action(environment=ref.environment, experiment_id=ref.experiment,
                                    kind="update_hypothesis", contract_hash=h, proposal_id=None,
                                    detail={"line": line}, now=self.clock())
        ew = self._expect(ref, "update_hypothesis", h, expect={"contains": line})
        try:
            self._fs.update_hypothesis(ref.environment, ref.experiment, text)
        except FlagsmithError:
            self.store.mark_action_failed(aid)
            try:
                landed = line in self._fs.get_experiment(ref.environment, ref.experiment).hypothesis
            except FlagsmithError:
                landed = None
            if landed is not None:
                self.store.set_expected_landed(ew, landed)
            if not landed:
                raise
        self._check_after_note(c, h, exp)

    def _check_after_note(self, c: ct.Contract, h: str, before: ExperimentInfo) -> None:
        """A note PATCH saves the whole row in Flagsmith: confirm it changed nothing but the hypothesis."""
        ref = c.experiment
        try:
            after = self._fs.get_experiment(ref.environment, ref.experiment)
        except FlagsmithError:
            return  # the next look's state check reads it again
        want = self._expected_status(h)
        if after.status != before.status or (want and after.status not in want):
            if after.status == "created" and want == ("running", "paused"):
                self._repair_revert(c, h, after, "a hypothesis note")
            else:
                self._fault(ref, h, "status_changed_by_note",
                            f"status {before.status!r} became {after.status!r} across a hypothesis note", False)
        if _rollout_of(after) != _rollout_of(before):
            self._fault(ref, h, "rollout_changed_by_note",
                        f"rollout {_rollout_of(before)} became {_rollout_of(after)} across a hypothesis note", False)

    def start_under_contract(self, h: str) -> dict:
        c, row = self._load(h)
        now = self.clock()
        ref = c.experiment
        if not self._signature_valid(c, h, "owner"):
            self.store.log_refusal("start", "no valid owner signature", h, now)
            raise Refused("this contract has no valid owner signature; it cannot start an experiment",
                          sign_url=self.link(f"/sign/{h}", h))
        if not self._fully_signed(c, h):
            self.store.log_refusal("start", "amendment lacks the second signature", h, now)
            raise Refused("this amendment needs both the owner and the second signer")
        if row["state"] == "starting":
            # An earlier start may have landed without its response: reconcile from Flagsmith.
            return self._reconcile_start(c, h, first_error=None, raise_if_not=True)
        start_by = self._start_deadline(h, c)
        if start_by is not None and now > start_by:
            self.store.log_refusal("start", "start window closed", h, now)
            raise Refused(f"this contract had to start within {c.validity.start_within_days} days of signing; "
                          "draft and sign a new one")
        exp_view = self._expiry_view(h, c, row["state"])
        if exp_view and exp_view["expired"]:
            self.store.log_refusal("start", "contract expired before the start", h, now)
            raise Refused(f"this contract expired: it governs for {exp_view['words']}, and that much time has "
                          "passed since the owner signed it without the experiment starting; draft and sign a new one")
        if row["state"] != "signed":
            raise Conflict(f"contract is {row['state']}; only a signed, unused contract can start an experiment")
        gov = self.store.governing_contract(ref.environment, ref.experiment)
        if gov:
            raise Conflict(f"experiment {ref.experiment} is already governed by {short_hash(gov['hash'])}")
        exp = self._fs.get_experiment(ref.environment, ref.experiment)
        self._check_experiment_matches(c, exp)
        if exp.status != "created":
            self.store.log_refusal("start", f"experiment is {exp.status}", h, now)
            raise Conflict(f"experiment {exp.id} is {exp.status}; a contract can only start a created experiment")
        if not self.store.cas_contract_state(h, ("signed",), "starting"):
            raise Conflict("another request is starting this contract")
        # From here the experiment is watched: a crash leaves the contract 'starting', which the
        # audit listener treats as governed and a retried start reconciles.
        self.store.set_governed(environment=ref.environment, experiment_id=ref.experiment, contract_hash=h,
                                feature_id=exp.feature_id, flag=exp.flag,
                                option_ids=[v.option_id for v in exp.variations if v.option_id is not None],
                                rollout=None)
        human = exp.hypothesis.strip() or c.hypothesis
        try:
            self._append_hypothesis(c, h, self._hypothesis_block(c, h), base=human)
        except FlagsmithError:
            self.store.cas_contract_state(h, ("starting",), "signed")
            raise
        aid = self.store.log_action(environment=ref.environment, experiment_id=ref.experiment, kind="start",
                                    contract_hash=h, proposal_id=None, detail=None, now=self.clock())
        self._expect(ref, "start", h, expect={"status": "running"}, also=["rollout", "flag_change"])
        try:
            with self._write_in_flight(ref):
                self._fs.start(ref.environment, ref.experiment)
        except FlagsmithError as exc:
            self.store.mark_action_failed(aid)
            try:
                return self._reconcile_start(c, h, first_error=str(exc), raise_if_not=True, exc=exc)
            finally:
                self._judge_deferred(ref)
        out = self._activate_started(c, h)
        self._judge_deferred(ref)
        return out

    def _reconcile_start(self, c: ct.Contract, h: str, *, first_error: str | None, raise_if_not: bool,
                         exc: Exception | None = None) -> dict:
        ref = c.experiment
        try:
            exp = self._fs.get_experiment(ref.environment, ref.experiment)
        except FlagsmithError:
            exp = None
        if exp is not None and exp.status in ("running", "paused") and h in exp.hypothesis:
            out = self._activate_started(c, h)
            out["reconciled"] = True
            if first_error:
                out["first_error"] = first_error
            return out
        if exp is not None and exp.status == "created":
            self.store.cas_contract_state(h, ("starting",), "signed")
        if exc is not None:
            raise exc
        raise Conflict("the start did not land in Flagsmith; the contract is back to 'signed', so start again")

    def _activate_started(self, c: ct.Contract, h: str) -> dict:
        ref = c.experiment
        exp = self._fs.get_experiment(ref.environment, ref.experiment)
        if exp.status == "created":
            # The start returned but Flagsmith shows it undone: a stale row was saved over it.
            self.store.cas_contract_state(h, ("starting", "signed"), "active")
            self._repair_revert(c, h, exp, "the start returned")
            exp = self._fs.get_experiment(ref.environment, ref.experiment)
        self.store.set_governed(environment=ref.environment, experiment_id=ref.experiment, contract_hash=h,
                                feature_id=exp.feature_id, flag=exp.flag,
                                option_ids=[v.option_id for v in exp.variations if v.option_id is not None],
                                rollout=_rollout_of(exp))
        for ew in self.store.expected_writes(ref.environment, ref.experiment):
            if ew["kind"] == "start" and ew["contract_hash"] == h:
                self.store.set_expected_landed(ew["id"], True)
        self.store.cas_contract_state(h, ("starting", "signed"), "active")
        self._emit("started", {"hash": h, "experiment": ref.experiment, "flag": ref.flag})
        return {**self.contract_status(h), "started": True}

    # ------------------------------------------------------------------ looks

    def started_at(self, environment: str, experiment_id: int) -> float | None:
        """When the service started this experiment (its start write), or None if it never did."""
        starts = [a for a in self.store.actions(environment, experiment_id) if a["kind"] == "start"]
        landed = [a for a in starts if a["ok"]]
        return (landed or starts)[-1]["at"] if starts else None

    def _elapsed(self, c: ct.Contract) -> float | None:
        """Seconds since the experiment started, for a contract that signs an expiry (None otherwise)."""
        if c.validity.expires_after is None:
            return None
        t0 = self.started_at(c.experiment.environment, c.experiment.experiment)
        return None if t0 is None else self.clock() - t0

    def _expiry_view(self, h: str, c: ct.Contract, state: str) -> dict | None:
        """The signed expiry and where the contract stands against it, for the status, cards and pages."""
        limit = c.validity.expires_after_seconds
        if limit is None:
            return None
        t0 = self.started_at(c.experiment.environment, c.experiment.experiment)
        sig = self.store.signatures(self._root_hash(h)).get("owner")
        if t0 is not None and state not in ("draft", "signed"):
            ends, since = t0 + limit, "the experiment's start"
        elif sig:
            ends, since = sig["received_at"] + limit, "the owner's signature"
        else:
            ends, since = None, None
        left = None if ends is None else ends - self.clock()
        return {"expires_after": c.validity.expires_after, "words": ct.duration_words(c.validity.expires_after),
                "counted_from": since, "expired": left is not None and left <= 0,
                "expires_in_hours": None if left is None else round(left / 3600, 1)}

    def _history(self, ref) -> list[CountedLook]:
        """The alpha ledger: every counted look on the experiment, under whichever contract counted it, with
        the identities it landed at and the boundaries it actually applied."""
        out: list[CountedLook] = []
        for lk in self.store.looks(ref.environment, ref.experiment):
            if not lk["counted"]:
                continue
            entry = counted_look({**lk["decision"], "identities_per_arm": lk["identities_per_arm"]})
            if not out or entry.identities > out[-1].identities:
                out.append(entry)
        return out

    def _max_counted(self, ref) -> int | None:
        ns = [lk["identities_per_arm"] for lk in self.store.looks(ref.environment, ref.experiment) if lk["counted"]]
        return max(ns) if ns else None

    @staticmethod
    def _snap_view(snap: ResultsSnapshot | None) -> dict | None:
        return None if snap is None else {
            "as_of": snap.as_of,
            "identities": snap.identities,
            # Per-treatment entries ("<metric>@<arm>") are kept: a several-treatment card reads its arm's lift.
            "metrics": {k: {"chance_to_win": m.chance_to_win, "lift": m.lift, "direction": m.direction}
                        for k, m in snap.metrics.items()},
            "srm_p_value": snap.srm_p_value,
        }

    def _analyse(self, c: ct.Contract, h: str, snap: ResultsSnapshot | None, *, refreshed: bool,
                 record_watch: bool) -> tuple[LookDecision, str | None, str | None] | None:
        """Decide one read and, when it is a look, record it, in one transaction.

        The counted looks the decision rests on are read again, and the look inserted, under one write lock on
        the database, so two service processes refreshing at the same planned count record it once: the second
        sees the first's look and reads as between looks. Whether a read counts depends on identities only,
        never on z.
        Returns None when the contract stopped being active meanwhile.
        """
        ref = c.experiment
        obs = observation_from_snapshot(c, snap)
        # Decide outside the write lock (the boundary integration can take a moment), then confirm inside it
        # that no look was counted meanwhile; if one was, decide again against the ledger as it now stands.
        hist = self._history(ref)
        elapsed = self._elapsed(c)
        d = evaluate(c, hist, obs, elapsed)
        with self.store.transaction():
            if self.store.contract_state(h) != "active":
                return None
            fresh = self._history(ref)
            if fresh != hist:
                d = evaluate(c, fresh, obs, elapsed)
            if not d.counted and not d.fires and not record_watch:
                return d, None, None
            look_id = self.store.add_look(
                contract_hash=h, environment=ref.environment, experiment_id=ref.experiment, counted=d.counted,
                identities_per_arm=d.identities_per_arm, outcome=d.outcome, decision=d.to_dict(),
                snapshot=self._snap_view(snap), refreshed=refreshed, now=self.clock(),
            )
            pid = None
            if d.fires and self.store.cas_contract_state(h, ("active",), "decided"):
                action = d.action or "keep_control"
                # The signed autonomy clause authorises this action in advance: the proposal needs no tap.
                auto = c.autonomous(action)
                pid = self.store.add_proposal(contract_hash=h, look_id=look_id, outcome=d.outcome, action=action,
                                              state="confirmed" if auto else "pending", now=self.clock(),
                                              authorised_by=AUTONOMY if auto else None)
        return d, look_id, pid

    def _after_look(self, h: str, d: LookDecision, look_id: str, pid: str | None, out: dict) -> None:
        out["look_id"] = look_id
        out["card_url"] = self.link(f"/card/{look_id}", h)
        c, _ = self._load(h)
        if health := self.health.after_look(c, h, look_id, d.to_dict()):
            out["feature_health"] = health
        if pid:
            out["proposal"] = self._proposal_view(self.store.proposal(pid))
            self._emit("fired", {"hash": h, "outcome": d.outcome, "action": d.action, "reason": d.reason,
                                 "card_url": out["card_url"],
                                 "autonomous": out["proposal"]["authorised_by"] == "signed_autonomy"})
            if out["proposal"]["authorised_by"] != "signed_autonomy":
                self.notify_owner(pid, nt.ASK)

    def _hides_numbers(self, environment: str, experiment_id: int, status: str | None = None) -> bool:
        """While a contract governs an experiment and has not decided, Flagsmith's numbers are shown only at
        counted looks. Otherwise an agent could read z between looks and call ``look`` only when it is high."""
        if status == "completed":
            return False
        return any(r["state"] in ("starting", "active", "deviated")
                   for r in self.store.contract_states(environment, experiment_id))

    @staticmethod
    def _redact_snapshot(view: dict | None) -> dict | None:
        if view is None:
            return None
        return {**view, "redacted": True,
                "metrics": {k: {"chance_to_win": None, "lift": None, "direction": m.get("direction")}
                            for k, m in (view.get("metrics") or {}).items()}}

    @staticmethod
    def _redact_decision(dec: dict) -> dict:
        """A between-looks decision recorded before redaction existed carries Flagsmith's number; drop it."""
        if dec.get("counted"):
            return dec
        out = {**dec, "chance_to_win": None, "z": None,
               "guardrails": [{**g, "chance_worse": None, "z": None} for g in dec.get("guardrails") or []],
               "guardrail_chance_worse": {k: None for k in dec.get("guardrail_chance_worse") or {}},
               "arms": [{**a, "chance_to_win": None, "z": None} for a in dec.get("arms") or []]}
        if dec.get("chance_to_win") is not None:
            out["reason"] = (f"Between looks at {dec.get('identities_per_arm')} identities in the smaller arm; the "
                             "contract does not show Flagsmith's numbers until the next planned look.")
        return out

    def _refresh_and_read(self, ref, prev_as_of: str | None) -> tuple[ResultsSnapshot | None, bool, str]:
        note = ""
        try:
            self._fs.refresh_results(ref.environment, ref.experiment)
            refreshed = True
        except Throttled as exc:
            refreshed = False
            wait = exc.retry_after_seconds
            note = "Flagsmith's five-minute refresh floor applies" + (f" (about {wait:.0f}s left)" if wait else "") + \
                   "; read the latest computed results instead."
        snap = self._fs.get_results(ref.environment, ref.experiment)
        if refreshed:
            deadline = self.clock() + self.settings.refresh_wait_seconds
            while (snap is None or snap.as_of == prev_as_of) and self.clock() < deadline:
                self.sleep(self.settings.poll_seconds)
                snap = self._fs.get_results(ref.environment, ref.experiment)
            if snap is not None and prev_as_of is not None and snap.as_of == prev_as_of:
                note = "Flagsmith had not finished recomputing; this look uses its previous results."
        return snap, refreshed, note

    def _lock_for(self, ref, kind: str = "look") -> threading.Lock:
        with self._locks_guard:
            return self._look_locks.setdefault((kind, ref.environment, ref.experiment), threading.Lock())

    def look(self, h: str) -> dict:
        c, _ = self._load(h)
        lock = self._lock_for(c.experiment)
        if not lock.acquire(blocking=False):
            return {"hash": h, "state": "active", "too_soon": True, "in_progress": True, "retry_after_seconds": 30,
                    "detail": "A look on this experiment is already running."}
        try:
            return self._look_locked(h)
        finally:
            lock.release()

    def _look_locked(self, h: str) -> dict:
        c, row = self._load(h)
        ref = c.experiment
        now = self.clock()
        self.drain_notes()
        if row["state"] in ("decided", "executing", "executed"):
            fired = [p for p in self.store.proposals_for(h) if p["state"] != "void"]
            return {"hash": h, "state": row["state"], "already_decided": True,
                    "proposals": [self._proposal_view(p) for p in fired]}
        if row["state"] != "active":
            raise Refused(f"contract is {row['state']}; looks run only on an experiment started under this contract")
        last = self.store.last_refreshed_look_at(ref.environment, ref.experiment)
        gap = c.horizon.min_minutes_between_looks * 60
        if last is not None and now - last < gap:
            return {"hash": h, "state": "active", "too_soon": True,
                    "retry_after_seconds": round(gap - (now - last)),
                    "detail": f"The contract allows a refresh every {c.horizon.min_minutes_between_looks} minutes."}
        try:
            drift = self._state_check(c, h)
            if drift:
                return drift
            looks = self.store.looks(ref.environment, ref.experiment)
            prev_as_of = next((lk["snapshot"].get("as_of") for lk in reversed(looks) if lk["snapshot"]), None)
            snap, refreshed, note = self._refresh_and_read(ref, prev_as_of)
        except FlagsmithError as exc:
            # Flagsmith did not answer: no look is recorded and nothing is spent.
            return {"hash": h, "state": "active", "look_not_taken": True, "retry_after_seconds": 60,
                    "detail": f"Flagsmith did not answer ({exc}); no look was recorded. Try again shortly."}
        got = self._analyse(c, h, snap, refreshed=refreshed, record_watch=True)
        if got is None:
            # Another service process decided this contract while this one was reading Flagsmith.
            _, row = self._load(h)
            fired = [p for p in self.store.proposals_for(h) if p["state"] != "void"]
            return {"hash": h, "state": row["state"], "already_decided": True,
                    "proposals": [self._proposal_view(p) for p in fired]}
        d, look_id, pid = got
        view = self._snap_view(snap)
        out: dict[str, Any] = {"hash": h, "refreshed": refreshed, "note": note, "decision": d.to_dict(),
                               "flagsmith": view if d.counted else self._redact_snapshot(view)}
        self._after_look(h, d, look_id, pid, out)  # type: ignore[arg-type]
        return out

    def poll_once(self) -> list[dict]:
        """One round of the service's own schedule (``ulysses serve --poll``): a look on every active contract.

        ``look`` keeps the contract's refresh floor, so calling this more often than that only returns
        ``too_soon``. With the poller on, when looks land depends on the clock and the traffic alone, not on
        when an agent chooses to ask.
        """
        out = []
        for r in self.store.all_contracts():
            if r["state"] != "active":
                continue
            try:
                out.append(self.look(r["hash"]))
            except (UlyssesError, FlagsmithError) as exc:
                log.warning("scheduled look on %s failed: %s", short_hash(r["hash"]), exc)
        self.retry_notifications()
        return out

    def _state_check(self, c: ct.Contract, h: str) -> dict | None:
        """Compare Flagsmith's experiment with what the service started; record drift as a deviation."""
        ref = c.experiment
        exp = self._fs.get_experiment(ref.environment, ref.experiment)
        gov = self.store.governed_row(ref.environment, ref.experiment)
        problems = []
        if exp.status == "created":
            if self._repair_revert(c, h, exp, "the service's own writes"):
                return None
            return {"hash": h, "state": "active", "look_not_taken": True, "retry_after_seconds": 60,
                    "detail": "Flagsmith shows the experiment as not started and restarting it failed. "
                              "Recorded as a service fault, not a deviation."}
        if exp.status not in ("running", "paused"):
            problems.append(("complete" if exp.status == "completed" else "status",
                             f"experiment is {exp.status} in Flagsmith, but the contract never completed it"))
        snap = gov.get("rollout") if gov else None
        now_rollout = _rollout_of(exp)
        if snap is not None and now_rollout is not None and now_rollout != snap:
            problems.append(("rollout", f"rollout changed outside the contract: {snap} -> {now_rollout}"))
            self.store.set_governed(environment=ref.environment, experiment_id=ref.experiment, contract_hash=h,
                                    feature_id=gov["feature_id"], flag=gov["flag"], option_ids=gov["option_ids"],
                                    rollout=now_rollout)
        if not problems:
            return None
        for kind, text in problems:
            self._record_deviation(c, h, audit_id=None, log=text, author=None, kind=kind, source="state check",
                                   freeze=kind in ("complete", "status"))
        frozen = any(k in ("complete", "status") for k, _ in problems)
        if frozen:
            return {"hash": h, "state": "deviated", "deviation": [t for _, t in problems],
                    "detail": "Flagsmith shows a lifecycle change the contract did not make; recorded as a deviation."}
        return None

    # -------------------------------------------------------------- execution

    @staticmethod
    def _autonomous(p: dict) -> bool:
        return p.get("authorised_by") == AUTONOMY

    def authorisation_text(self, c: ct.Contract, p: dict) -> str:
        """How proposal ``p`` is authorised, in one plain line (recorded with the proposal and its result)."""
        if self._autonomous(p):
            return f"authorised in advance by clause autonomy, signed by {c.owner.name}"
        if p.get("confirm_signature") and p.get("confirm_signer"):
            return f"confirmed by {p['confirm_signer']}'s signed tap"
        return f"waits for {c.owner.name}'s signed tap"

    def _autonomy_applies(self, p: dict, c: ct.Contract | None = None) -> bool:
        """An autonomous proposal runs without a tap only while the Flagsmith flag allows it ("signed").

        Once it has run, how it was authorised is what its result recorded."""
        if not self._autonomous(p):
            return False
        if p["state"] == "executed" and p.get("result"):
            try:
                return (json.loads(p["result"]) or {}).get("authorised_by") == "signed_autonomy"
            except ValueError:
                return True
        if p.get("confirm_signature"):
            return False
        try:
            c = c or self._load(p["contract_hash"])[0]
        except UlyssesError:
            return True
        return self._flag_allows_autonomy(c)

    def _proposal_view(self, p: dict) -> dict:
        auto = self._autonomy_applies(p)
        try:
            c = self._load(p["contract_hash"])[0]
            text = self.authorisation_text(c, p)
            if self._autonomous(p) and not auto and p["state"] != "executed":
                read = self.autonomy_read(c.experiment.environment, c.owner.name)
                text = (f"the signed autonomy clause covers it, but {read.words() if read else 'the flag holds it'}"
                        f", so it waits for {c.owner.name}'s signed tap")
        except UlyssesError:
            text = None
        return {
            "id": p["id"], "outcome": p["outcome"], "action": p["action"], "state": p["state"],
            "look_id": p["look_id"], "contract": p["contract_hash"],
            "confirm_url": self.link(f"/card/{p['look_id'] or p['id']}", p["contract_hash"]),
            "result": json.loads(p["result"]) if p["result"] else None,
            # 'signed_autonomy': the contract's signed autonomy clause authorised it, no tap needed;
            # 'owner_tap': it waits for (or ran after) the owner's signed one-tap confirmation.
            "authorised_by": "signed_autonomy" if auto else "owner_tap",
            "needs_tap": (not auto and p["state"] in ("pending", "failed", "confirmed")
                          and not p.get("confirm_signature")),
            "authorised_text": text,
        }

    def proposal(self, pid: str) -> dict:
        p = self.store.proposal(pid)
        if not p:
            raise NotFound(f"no proposal {pid}")
        return self._proposal_view(p)

    def _authorised_action(self, c: ct.Contract, outcome: str) -> str:
        if outcome == "amendment":
            if not c.amendment or not c.amendment.action_now:
                raise Refused("this amendment authorises no immediate action")
            return c.amendment.action_now
        action = c.action_for(outcome) if outcome in FIRES else None
        if action is None:
            raise Refused(f"{outcome!r} is not an outcome the contract acts on")
        return action

    def _governing(self, p: dict) -> tuple[ct.Contract, dict]:
        """The contract behind a proposal, refusing unless it still governs right now."""
        c, row = self._load(p["contract_hash"])
        if p["state"] == "void":
            raise Refused("this proposal was voided by an amendment; it authorises nothing")
        if row["state"] in ("superseded", "void", "deviated"):
            raise Refused(f"contract {short_hash(p['contract_hash'])} is {row['state']}; "
                          "its proposals no longer authorise anything")
        # 'executing' is left behind only by an execution that crashed mid-write; a retry reconciles it.
        expected = ("decided", "executing") if p["outcome"] != "amendment" else ("decided", "signed", "executing")
        if row["state"] not in expected:
            raise Refused(f"contract is {row['state']}; this proposal cannot run now")
        return c, row

    def confirm_message(self, p: dict) -> bytes:
        """What the owner signs to confirm proposal ``p`` (the text the card shows).

        For an action a look fired it covers, besides the contract, the look and the action, a hash chain over
        every look on the experiment up to and including that look: Flagsmith's numbers, the counted flag and
        the decision (``signing.evidence_hash``), so a later edit to any of those looks, or a dropped look,
        breaks the owner's signature. An amendment's immediate action names the proposal id instead.
        """
        if not p["look_id"]:
            return signing.confirm_message(p["contract_hash"], p["id"], p["action"])
        lk = self.store.look(p["look_id"])
        looks = [] if not lk else [x for x in self.store.looks(lk["environment"], lk["experiment_id"])
                                   if x["seq"] <= lk["seq"]]
        evidence = signing.evidence_hash((x["seq"], x["id"], x["contract_hash"], x["snapshot"], bool(x["counted"]),
                                          x["decision"]) for x in looks)
        return signing.confirm_message(p["contract_hash"], p["look_id"], p["action"], evidence)

    def _autonomy_valid(self, c: ct.Contract, p: dict) -> bool:
        """An autonomous proposal is valid only for a look-fired outcome whose action the signed clause lists."""
        return (self._autonomous(p) and bool(p["look_id"]) and p["outcome"] != "amendment"
                and c.autonomous(p["action"]))

    def _confirm_valid(self, c: ct.Contract, p: dict, signature: str | None) -> bool:
        """The owner's tap verifies over the card's text (no other form, outside a replay of an old recording)."""
        msgs = [self.confirm_message(p)]
        if self.settings.replay_accepts_earlier_tap_form and p["look_id"]:
            msgs.append(signing.confirm_message(p["contract_hash"], p["look_id"], p["action"]))
        return any(signing.is_valid(c.owner.public_key, m, signature or "") for m in msgs)

    def confirm(self, pid: str, signer: str, signature: str) -> dict:
        p = self.store.proposal(pid)
        if not p:
            raise NotFound(f"no proposal {pid}")
        if p["state"] == "executed":
            return self._proposal_view(p)
        c, _ = self._governing(p)
        held = self._autonomous(p) and not self._autonomy_applies(p, c)
        if self._autonomous(p) and not held:
            # Nothing to sign: the owner already authorised this action in the contract's autonomy clause.
            return self.execute(pid)
        if p["state"] not in ("pending", "failed") and not (held and p["state"] == "confirmed"):
            raise Refused(f"this proposal is {p['state']}; there is nothing to confirm")
        if signer != c.owner.name:
            raise Refused(f"only the owner ({c.owner.name}) confirms the pre-signed action")
        try:
            if not self._confirm_valid(c, p, signature):
                signing.verify(c.owner.public_key, self.confirm_message(p), signature)
            passkey.check_counter(self.store, c.owner.public_key, signature)
        except signing.SignatureError as exc:
            self.store.log_refusal("confirm", str(exc), p["contract_hash"], self.clock())
            raise Refused(f"confirmation signature rejected: {exc}") from exc
        # Only from the state checked above: an execution that finished meanwhile is never set back.
        if not self.store.cas_proposal(pid, ("pending", "failed", "confirmed"), self.clock(), state="confirmed",
                                       confirm_signer=signer, confirm_signature=signature):
            now = self.store.proposal(pid)
            if now and now["state"] == "executed":
                return self._proposal_view(now)
            raise Conflict(f"this proposal became {now['state'] if now else 'missing'} while the confirmation "
                           "was checked; nothing was changed")
        return self.execute(pid)

    def execute(self, pid: str, requested_action: str | None = None) -> dict:
        p = self.store.proposal(pid)
        if not p:
            raise NotFound(f"no proposal {pid}")
        h = p["contract_hash"]
        now = self.clock()
        if requested_action is not None and requested_action != p["action"]:
            self.store.log_refusal("execute", f"asked for {requested_action}, contract says {p['action']}", h, now)
            raise Refused(f"the contract authorises {p['action']!r} for this outcome, not {requested_action!r}")
        if p["state"] == "executed":
            return self._proposal_view(p)
        # One execution per experiment at a time in this process; the contract-state claim below
        # covers anything else (an amendment or a second worker).
        ref = self._load(h)[0].experiment
        with self._lock_for(ref, kind="write"):
            try:
                return self._execute_locked(pid)
            finally:
                self._judge_deferred(ref)

    def _execute_locked(self, pid: str) -> dict:
        p = self.store.proposal(pid)
        h = p["contract_hash"]
        if p["state"] == "executed":
            return self._proposal_view(p)
        # Re-check everything at the moment of execution, from stored evidence.
        c, row = self._governing(p)
        auto = self._autonomy_applies(p, c)
        if self._autonomous(p) and not auto and not p.get("confirm_signature"):
            # Signed autonomy covers it, but the Flagsmith flag says "ask" (or could not be read): tap first.
            read = self.autonomy_read(c.experiment.environment, c.owner.name)
            words = read.words() if read else "the autonomy flag holds it back"
            self.store.log_refusal("execute", f"waiting for the owner's one-tap confirmation ({words})", h,
                                   self.clock())
            raise Refused(f"waiting for the owner's one-tap confirmation: {words}, so even this keep_control "
                          "waits for the owner's signed tap", autonomy=read.to_dict() if read else None,
                          confirm_url=self.link(f"/card/{p['look_id'] or p['id']}", h))
        if p["state"] not in ("confirmed", "failed"):
            self.store.log_refusal("execute", "waiting for the owner's one-tap confirmation", h, self.clock())
            raise Refused("waiting for the owner's one-tap confirmation",
                          confirm_url=self.link(f"/card/{p['look_id'] or p['id']}", h))
        if not self._fully_signed(c, h):
            raise Refused("the governing contract's signatures no longer verify")
        if auto:
            if not self._autonomy_valid(c, p):
                self.store.log_refusal("execute", f"{p['action']} is not listed in the signed autonomy clause",
                                       h, self.clock())
                raise Refused(f"the signed contract does not let {p['action']!r} run without the owner's tap")
        elif p["confirm_signer"] != c.owner.name or not self._confirm_valid(c, p, p["confirm_signature"]):
            raise Refused("the confirmation signature does not verify")
        if self._authorised_action(c, p["outcome"]) != p["action"]:
            raise Refused("this action is not the one the contract assigns to the outcome")
        lk = None
        if p["look_id"]:
            lk = self.store.look(p["look_id"])
            if not lk or lk["outcome"] != p["outcome"] or lk["contract_hash"] != h:
                raise Refused("the look behind this proposal does not show this outcome")
        ref = c.experiment
        ship = None
        if p["action"] == "ship_treatment":
            winner = (lk or {}).get("decision", {}).get("winner") if lk else None
            if c.comparisons > 1:
                # Several treatments: ship exactly the one the look found crossing its boundary.
                if winner not in ref.treatments:
                    raise Refused("this contract has several treatments and the look behind the proposal names "
                                  "no winning treatment, so there is nothing it can ship")
                ship = winner
            else:
                ship = ref.treatment
        exp = self._fs.get_experiment(ref.environment, ref.experiment)
        earlier = [ew for ew in self.store.expected_writes(ref.environment, ref.experiment)
                   if ew["kind"] == "complete" and ew["proposal_id"] == pid]
        reconcile = exp.status not in ("running", "paused")
        if reconcile and not (earlier and self._completed_as(exp, ship)):
            raise Conflict(f"experiment is {exp.status}; nothing to complete")
        health = None if reconcile else self.health.check_ship(c, exp, p["action"])
        if health and health.get("blocked"):
            self.store.log_refusal("execute", health["detail"], h, self.clock())
            raise Refused(health["detail"], feature_health={k: v for k, v in health.items() if k != "detail"})
        # Claim the contract for this write. The claim fails if an amendment superseded it, or a
        # deviation froze it, since the checks above ran; an amendment cannot supersede it after.
        prior = row["state"] if row["state"] != "executing" else "decided"
        if not self.store.cas_contract_state(h, (row["state"],), "executing"):
            now_state = (self.store.contract_row(h) or {}).get("state")
            self.store.log_refusal("execute", f"contract became {now_state} during the checks", h, self.clock())
            raise Refused(f"contract is now {now_state}; it changed while this execution was being checked, "
                          "so nothing was sent to Flagsmith")
        try:
            res = self._send_complete(c, h, p, exp, ship, earlier, reconcile)
        except BaseException:
            self.store.cas_contract_state(h, ("executing",), prior)
            raise
        how = ("under the autonomy clause the owner signed (no tap needed)" if auto
               else "after the owner's signed confirmation")
        line = (f"{MARK} Contract {short_hash(h)} fired: {p['outcome'].replace('_', ' ')}. "
                f"Executed '{p['action'].replace('_', ' ')}' {how}; "
                f"flag {ref.flag} now serves {ship or CONTROL_KEY} to everyone.")
        try:
            self._append_hypothesis(c, h, line)
        except FlagsmithError as exc:
            log.warning("could not record the outcome on the experiment: %s", exc)
        result = {"flagsmith": res, "serving": ship or CONTROL_KEY, "flag": ref.flag,
                  "authorised_by": "signed_autonomy" if auto else "owner_tap",
                  "authorised_text": self.authorisation_text(c, p)}
        if health:
            result["feature_health"] = health
        with self.store.transaction():
            self.store.update_proposal(pid, self.clock(), state="executed", result=json.dumps(result))
            self.store.set_contract_state(h, "executed")
        self._emit("executed", {"hash": h, "action": p["action"], "serving": ship or CONTROL_KEY,
                                "autonomous": auto})
        self.health.after_execute(c, h, p["look_id"], p["action"], ship or CONTROL_KEY)
        if auto:
            self.notify_owner(pid, nt.FYI)
        return self._proposal_view(self.store.proposal(pid))

    def _send_complete(self, c: ct.Contract, h: str, p: dict, exp: ExperimentInfo, ship: str | None,
                       earlier: list[dict], reconcile: bool) -> dict:
        ref = c.experiment
        pid = p["id"]
        if reconcile:
            # A previous attempt landed even though its response never came back.
            self.store.set_expected_landed(earlier[-1]["id"], True)
            return {"reconciled": True, "response_status": exp.status}
        aid = self.store.log_action(environment=ref.environment, experiment_id=ref.experiment, kind="complete",
                                    contract_hash=h, proposal_id=pid, detail={"ship": ship or CONTROL_KEY},
                                    now=self.clock())
        ew = self._expect(ref, "complete", h, proposal_id=pid,
                          expect={"status": "completed", "ship": ship or CONTROL_KEY,
                                  "rollout_variant": (exp.variation(ship).option_id if ship else None)},
                          also=["flag_change", "rollout"])
        try:
            with self._write_in_flight(ref):
                res = self._fs.complete(ref.environment, ref.experiment, ship)
            self.store.set_expected_landed(ew, True)
            return res
        except FlagsmithError as exc:
            # The request may have reached Flagsmith; read back before calling it failed.
            try:
                after = self._fs.get_experiment(ref.environment, ref.experiment)
            except FlagsmithError:
                after = None
            if after is not None and self._completed_as(after, ship):
                self.store.set_expected_landed(ew, True)
                return {"reconciled": True, "response_status": after.status, "first_error": str(exc)}
            if after is not None and after.status in ("running", "paused"):
                self.store.set_expected_landed(ew, False)
            self.store.mark_action_failed(aid)
            self.store.update_proposal(pid, self.clock(), state="failed",
                                       result=json.dumps({"error": str(exc), "retry": "call execute again"}))
            raise

    @staticmethod
    def _completed_as(exp: ExperimentInfo, ship: str | None) -> bool:
        """Did Flagsmith complete this experiment with exactly the decision we sent?"""
        if exp.status != "completed":
            return False
        decision = exp.raw.get("rollout_decision")
        if ship is None or ship == CONTROL_KEY:
            return decision == "control"
        v = exp.variation(ship)
        return decision == "variant" and v is not None and exp.raw.get("rollout_variant") == v.option_id

    def execute_for_contract(self, h: str, action: str) -> dict:
        """Agent path: run ``action`` for whatever outcome this contract has fired."""
        c, row = self._load(h)
        if c.amendment and row["state"] == "draft":
            # An amendment authorises nothing until both signers have signed it; say who is missing.
            missing = [r for r in ROLES if not self._signature_valid(c, h, r)]
            if not missing:  # both signed, but activation was refused (the amended contract had moved on)
                raise Refused("this amendment never took effect, so it authorises nothing; draft a new one")
            self.store.log_refusal("execute", f"amendment not signed by {', '.join(missing)}", h, self.clock())
            raise Refused("this amendment needs both the owner and the second signer before it authorises "
                          f"anything; still missing: {', '.join(missing)}",
                          needs=missing, supersedes=c.amendment.supersedes,
                          sign_urls={r: self.link(f"/sign/{h}?role={r}", h) for r in missing})
        props = [p for p in self.store.proposals_for(h) if p["state"] in ("pending", "confirmed", "executed", "failed")]
        if not props:
            self.store.log_refusal("execute", f"no fired outcome authorises {action}", h, self.clock())
            raise Refused(f"no look has fired this contract, so nothing authorises {action!r}")
        return self.execute(props[-1]["id"], requested_action=action)

    # -------------------------------------------------------------- amendments

    AMENDABLE = {"horizon", "primary_metric", "guardrails", "actions", "validity", "boundary", "design",
                 "require_guardrail_results_to_ship", "autonomy"}

    def amend(self, h: str, changes: dict, reason: str, action_now: str | None = None) -> dict:
        old, row = self._load(h)
        if row["state"] in ("superseded", "executed", "void"):
            raise Conflict(f"contract is {row['state']} and cannot be amended")
        if row["state"] == "executing":
            raise Conflict("this contract is carrying out its action right now; amend it once that finishes")
        if row["state"] == "deviated":
            # Lets two signers recover a contract frozen by a deviation, if the experiment is still running.
            exp = self._fs.get_experiment(old.experiment.environment, old.experiment.experiment)
            if exp.status not in ("running", "paused"):
                raise Conflict(f"contract is deviated and the experiment is {exp.status}; nothing left to govern")
        if not reason.strip():
            raise Invalid("an amendment needs a reason; it is written on the experiment")
        if action_now == "ship_treatment" and old.comparisons > 1:
            raise Invalid("this contract has several treatments; an amendment cannot say which one to ship now. "
                          "Only a look whose boundary crossing names the winner can ship a treatment.")
        bad = set(changes) - self.AMENDABLE
        if bad:
            raise Invalid(f"these fields cannot be amended: {sorted(bad)}")
        data = old.canonical()
        for k, v in changes.items():
            if isinstance(v, dict) and isinstance(data.get(k), dict):
                data[k] = {**data[k], **v}
            else:
                data[k] = v
        data["amendment"] = {"supersedes": h, "reason": reason}
        if action_now:
            data["amendment"]["action_now"] = action_now
        try:
            new = ct.with_regenerated_table(data)
        except ValidationError as exc:
            raise Invalid("amended contract does not validate", errors=_errors(exc)) from exc
        self._check_horizon_past_counted(old, new, Invalid)
        out = self.submit(new)
        out["sign_urls"] = {
            "owner": self.link(f"/sign/{new.hash}?role=owner", new.hash),
            "second_signer": self.link(f"/sign/{new.hash}?role=second_signer", new.hash),
        }
        return out

    def _check_horizon_past_counted(self, old: ct.Contract, new: ct.Contract, error: type[UlyssesError]) -> None:
        """An amended horizon must lie beyond every look already counted.

        A horizon moved to or below a counted look would put that look at or past the end of the new
        contract: nothing after it could be scheduled, and its alpha was spent against a horizon that no
        longer exists. An amendment that leaves the horizon as it was is not affected.
        """
        n = new.horizon.identities_per_arm
        if n == old.horizon.identities_per_arm:
            return
        top = self._max_counted(new.experiment)
        if top is not None and n <= top:
            raise error(f"the horizon cannot be amended to {n} identities per arm: the contract already counted a "
                        f"look at {top} identities per arm, so the new horizon must be larger than {top}",
                        next=f"amend the horizon to more than {top} identities per arm")

    def _activate_amendment(self, new: ct.Contract, h: str) -> None:
        old_h = new.amendment.supersedes  # type: ignore[union-attr]
        with self.store.transaction():
            old_c, old_row = self._load(old_h)
            # Looks may have been counted between drafting the amendment and its second signature.
            self._check_horizon_past_counted(old_c, new, Conflict)
            if old_row["state"] in ("superseded", "executed", "void"):
                raise Conflict(f"contract {short_hash(old_h)} is already {old_row['state']}; "
                               "this amendment stays a draft")
            if old_row["state"] == "executing":
                # Its pre-signed action is being sent to Flagsmith; superseding now would race it.
                raise Conflict(f"contract {short_hash(old_h)} is carrying out its action right now; this "
                               "amendment stays a draft (sign again once that finishes)")
            started = old_row["state"] in ("active", "decided", "deviated", "starting")
            # Every outstanding proposal of the superseded contract dies with it, whatever its state.
            for p in self.store.proposals_for(old_h):
                if p["state"] in ("pending", "confirmed", "failed"):
                    self.store.update_proposal(p["id"], self.clock(), state="void")
            self.store.set_contract_state(old_h, "superseded")
            self.store.set_contract_state(h, "active" if started else "signed")
            gov = self.store.governed_row(new.experiment.environment, new.experiment.experiment)
            if gov:
                self.store.set_governed(environment=gov["environment"], experiment_id=gov["experiment_id"],
                                        contract_hash=h, feature_id=gov["feature_id"], flag=gov["flag"],
                                        option_ids=gov["option_ids"], rollout=gov["rollout"])
            pid = None
            if new.amendment.action_now:  # type: ignore[union-attr]
                pid = self.store.add_proposal(contract_hash=h, look_id=None, outcome="amendment",
                                              action=new.amendment.action_now, state="pending",  # type: ignore[union-attr]
                                              now=self.clock())
                if started:
                    self.store.set_contract_state(h, "decided")
        if started:
            line = (f"{MARK} Amendment {h} supersedes {short_hash(old_h)}: {new.amendment.reason} "  # type: ignore[union-attr]
                    f"(signed by {new.owner.name} and {new.second_signer.name}).")
            try:
                self._append_hypothesis(new, h, line)
            except FlagsmithError as exc:
                log.warning("could not record the amendment on the experiment: %s", exc)
        if pid:
            self._emit("amended", {"hash": h, "proposal": pid})
            self.notify_owner(pid, nt.ASK)

    # ------------------------------------------------------- deviations and audit

    # Flagsmith writes "Experiment '<name>' <verb> for environment <env>". The name is free text, so it
    # can itself contain "' completed for": the verb is the one followed only by the environment.
    _LIFECYCLE_LOG = re.compile(
        r"^Experiment '(?P<name>.*)' (?P<verb>created|updated|running|paused|completed|deleted) "
        r"for environment (?P<env>[^']*)$", re.S)
    _ROLLOUT_LOG = re.compile(r"^Experiment '(?P<name>.*)' rollout set ", re.S | re.I)
    _LIFECYCLE_KIND = {"created": None, "updated": "update_hypothesis", "running": "start", "paused": "pause",
                       "completed": "complete", "deleted": "delete"}
    _VERBS = [
        (re.compile(r"' running for"), "start"),
        (re.compile(r"' completed for"), "complete"),
        (re.compile(r"' paused for"), "pause"),
        (re.compile(r"' updated for"), "update_hypothesis"),
        (re.compile(r"' deleted for"), "delete"),
        (re.compile(r"' rollout set", re.I), "rollout"),
    ]
    _FLAG_TYPES = {"FEATURE", "FEATURE_STATE", "EF_VERSION", "SEGMENT"}

    def classify(self, entry: AuditEntry) -> tuple[str | None, dict | None]:
        """(kind, governed row) for an audit entry about a governed experiment or its flag."""
        rtype = (entry.related_object_type or "").upper().replace(" ", "_")
        if rtype == "EXPERIMENT":
            return self._experiment_kind(entry.log or ""), self._governed_for_id(entry.related_object_id)
        if rtype in self._FLAG_TYPES:
            for g in self.store.governed_rows():
                if entry.environment and str(entry.environment) != str(g["environment"]):
                    continue  # the same flag name in another environment or project is not governed
                named = re.search(rf"(?<![\w-]){re.escape(g['flag'])}(?![\w-])", entry.log or "")
                same_feature = rtype == "FEATURE" and str(entry.related_object_id) == str(g["feature_id"])
                if named or same_feature:
                    return "flag_change", g
        return None, None

    def _experiment_kind(self, log_text: str) -> str | None:
        m = self._LIFECYCLE_LOG.match(log_text)
        if m:
            return self._LIFECYCLE_KIND[m.group("verb")]
        if self._ROLLOUT_LOG.match(log_text):
            return "rollout"
        # Another shape (an environment name with a quote in it): the last verb in the line is Flagsmith's.
        found = [(m.start(), k) for rx, k in self._VERBS for m in rx.finditer(log_text)]
        return max(found)[1] if found else None

    def _governed_for_id(self, experiment_id: Any) -> dict | None:
        try:
            eid = int(experiment_id)
        except (TypeError, ValueError):
            return None
        for g in self.store.governed_rows():
            if g["experiment_id"] == eid:
                return g
        for env, e in self.store.governed_experiments():
            if e == eid:
                rows = [r for r in self.store.contracts_for(env, e) if r["state"] != "draft"]
                if rows:
                    return {"environment": env, "experiment_id": e, "contract_hash": rows[-1]["hash"],
                            "feature_id": None, "flag": "", "option_ids": [], "rollout": None}
        return None

    def _entry_time(self, entry: AuditEntry) -> float:
        raw = (entry.raw or {}).get("created_date")
        if isinstance(raw, str):
            try:
                return _dt.datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
            except ValueError:
                pass
        return self.clock()

    def _read_back_matches(self, ew: dict, attempts: int = 1) -> bool | None:
        """Does Flagsmith now show what this expected write was meant to do? None if it cannot be read.

        ``attempts`` > 1 reads again a few times, for entries judged just after a write returned."""
        ok = self._read_back_once(ew)
        for _ in range(attempts - 1):
            if ok:
                break
            self.sleep(self.settings.poll_seconds)
            ok = self._read_back_once(ew)
        return ok

    def _read_back_once(self, ew: dict) -> bool | None:
        if ew.get("landed") == 1:
            return True
        try:
            exp = self._fs.get_experiment(ew["environment"], ew["experiment_id"])
        except FlagsmithError:
            return None
        ex = ew["expect"]
        if ew["kind"] == "complete":
            return self._completed_as(exp, None if ex.get("ship") == CONTROL_KEY else ex.get("ship"))
        if ew["kind"] == "start":
            return exp.status in ("running", "paused", "completed")
        if ew["kind"] == "update_hypothesis":
            return ex.get("contains", "") in exp.hypothesis
        return False

    def _match_expected(self, kind: str, gov: dict, entry: AuditEntry, attempts: int = 1) -> dict | None:
        """The service's own expected write this author-less entry corresponds to, if any.

        A primary entry (start, complete, hypothesis update) claims one expected write of the same kind,
        once, inside its validity window, and only if Flagsmith shows the intended effect. Side-effect
        entries (the rollout and flag-state rows Flagsmith writes while starting or completing) are
        accepted inside the window of a landed start or complete without consuming it.
        """
        t = self._entry_time(entry)
        skew = 60.0
        for ew in self.store.expected_writes(gov["environment"], gov["experiment_id"]):
            in_window = ew["created_at"] - skew <= t <= ew["valid_until"]
            if not in_window:
                continue
            if ew["kind"] == kind and ew["matched_audit_id"] is None:
                if ew["landed"] == 0:
                    continue
                ok = self._read_back_matches(ew, attempts)
                if ok and self.store.claim_expected_write(ew["id"], entry.id):
                    self.store.set_expected_landed(ew["id"], True)
                    return ew
            elif kind in ew["also"] and ew["landed"] != 0 and t <= ew["created_at"] + SIDE_EFFECT_WINDOW:
                # Flagsmith writes these rows inside the same request as the start or complete.
                if ew["landed"] == 1 or self._read_back_matches(ew, attempts):
                    return ew
        return None

    def _verify_lifecycle(self, kind: str, gov: dict) -> bool | None:
        """Before freezing a contract on a webhook's word, check Flagsmith really changed."""
        try:
            exp = self._fs.get_experiment(gov["environment"], gov["experiment_id"])
        except FlagsmithError as exc:
            if exc.status == 404:
                return kind == "delete"
            return None
        if kind == "complete":
            return exp.status == "completed"
        if kind == "pause":
            return exp.status == "paused"
        if kind == "start":
            return exp.status in ("running", "paused", "completed")
        if kind == "delete":
            return False
        return True

    def _rollout_changed(self, gov: dict) -> bool | None:
        """Does Flagsmith's rollout differ from the one recorded at the start? Moves the record on if so."""
        snap = gov.get("rollout")
        try:
            exp = self._fs.get_experiment(gov["environment"], gov["experiment_id"])
        except FlagsmithError:
            return None
        now_rollout = _rollout_of(exp)
        if snap is None or now_rollout is None:
            return True  # nothing to compare against: treat the entry as the evidence
        if now_rollout == snap:
            return False
        # Recorded once here, so the next look's state check does not count it again.
        self.store.set_governed(environment=gov["environment"], experiment_id=gov["experiment_id"],
                                contract_hash=gov["contract_hash"], feature_id=gov["feature_id"], flag=gov["flag"],
                                option_ids=gov["option_ids"], rollout=now_rollout)
        return True

    def _record_deviation(self, c: ct.Contract, h: str, *, audit_id: Any, log: str, author: str | None,
                          kind: str, source: str, freeze: bool) -> int:
        ref = c.experiment
        who = author or "an API key that is not the contract service"
        note = (f"{MARK} Deviation ({source}): {kind.replace('_', ' ')} by {who}, outside contract {short_hash(h)}."
                if kind != "delete" else None)
        did = self.store.add_deviation(environment=ref.environment, experiment_id=ref.experiment, contract_hash=h,
                                       audit_id=audit_id, log=log, author=author, now=self.clock(), kind=kind,
                                       source=source, note=note)
        if freeze:
            with self.store.transaction():
                # A contract that is mid-execution is not frozen under it: the write in flight finds
                # Flagsmith's real state for itself.
                if self.store.cas_contract_state(h, ("starting", "active", "decided"), "deviated"):
                    for p in self.store.proposals_for(h):
                        if p["state"] in ("pending", "confirmed", "failed"):
                            self.store.update_proposal(p["id"], self.clock(), state="void")
        self.drain_notes()
        self.health.after_deviation(c, h, kind, log)
        self._emit("deviation", {"hash": h, "log": log, "author": author, "kind": kind, "source": source})
        return did

    def drain_notes(self) -> int:
        """Write pending deviation notes onto their experiments; retried until they land."""
        written = 0
        for dv in self.store.pending_notes():
            if dv.get("experiment_id") is not None and self.write_in_flight(dv["environment"], dv["experiment_id"]):
                continue  # never PATCH over a lifecycle write in flight
            try:
                c, _ = self._load(dv["contract_hash"])
                self._append_hypothesis(c, dv["contract_hash"], dv["note"])
                self.store.set_note_state(dv["id"], "written")
                written += 1
            except FlagsmithError as exc:
                log.warning("deviation note still pending (%s)", exc)
                break
            except UlyssesError as exc:
                log.warning("deviation note cannot be written: %s", exc)
                self.store.set_note_state(dv["id"], "failed")
        return written

    def handle_audit(self, entry: AuditEntry, _attempts: int = 1) -> dict:
        """Classify one Flagsmith audit-log entry; record a deviation if it is not the service's own write."""
        self.store.keep_audit_entry(entry.id, {
            "id": entry.id, "log": entry.log, "author": entry.author,
            "related_object_type": entry.related_object_type, "related_object_id": entry.related_object_id,
            "environment": entry.environment, "created_date": (entry.raw or {}).get("created_date")}, self.clock())
        seen = self.store.audit_verdict(entry.id)
        if seen and seen["verdict"] != "unverified":
            self.drain_notes()
            return {"audit_id": entry.id, "verdict": seen["verdict"], "duplicate": True}
        kind, gov = self.classify(entry)
        if not kind or not gov:
            self.store.set_audit_verdict(entry.id, "ignored", None)
            return {"audit_id": entry.id, "verdict": "ignored"}
        if seen and self._overtaken(entry, gov):
            # A replay (or late retry) of an entry Flagsmith's state did not bear out, sent after the
            # service's own start or complete changed that state: today's state is evidence of the
            # service's write, not of this entry, so it stays unverified.
            return {"audit_id": entry.id, "verdict": "unverified", "duplicate": True,
                    "reason": "the service changed this experiment after the entry; its state no longer tests it"}
        if self.write_in_flight(gov["environment"], gov["experiment_id"]):
            # Judged once the service's own write returns; a read now would see the old state.
            with self._flight_guard:
                self._deferred.setdefault((gov["environment"], int(gov["experiment_id"])), {})[str(entry.id)] = entry
            return {"audit_id": entry.id, "verdict": "deferred",
                    "reason": "a service write to this experiment is in flight; judged when it returns"}
        h = gov["contract_hash"]
        c_row = self.store.contract_row(h)
        if kind == "flag_change" and c_row and c_row["state"] in ("executed", "void", "superseded"):
            # After the contract's own completion the flag is the team's again.
            ew = self._match_expected(kind, gov, entry, _attempts) if entry.author is None else None
            if ew is None:
                self.store.set_audit_verdict(entry.id, "ignored", None, detail={"reason": "after the contract ended"})
                return {"audit_id": entry.id, "verdict": "ignored"}
        if entry.author is None:
            ew = self._match_expected(kind, gov, entry, _attempts)
            if ew is not None:
                self.store.set_audit_verdict(entry.id, "authorised", None, expected_id=ew["id"],
                                             detail={"kind": kind, "contract": ew["contract_hash"]})
                return {"audit_id": entry.id, "verdict": "authorised", "expected_write": ew["id"],
                        "contract": ew["contract_hash"]}
        if kind == "rollout" and self._rollout_changed(gov) is not True:
            # Flagsmith's rollout still matches what the contract started (or cannot be read): the
            # entry alone is not evidence. A real change is still caught by the state check at each look.
            self.store.set_audit_verdict(entry.id, "unverified", None,
                                         detail={"kind": kind, "reason": "Flagsmith's rollout is unchanged"})
            return {"audit_id": entry.id, "verdict": "unverified", "contract": h}
        freeze = kind in ("complete", "start", "delete", "pause")
        if freeze:
            real = self._verify_lifecycle(kind, gov)
            if not real:
                # Flagsmith does not show the change (or cannot be read): record, change nothing.
                self.store.set_audit_verdict(entry.id, "unverified", None,
                                             detail={"kind": kind, "reason": "Flagsmith does not show this change"})
                return {"audit_id": entry.id, "verdict": "unverified", "contract": h}
        c, _ = self._load(h)
        did = self._record_deviation(c, h, audit_id=entry.id, log=entry.log, author=entry.author, kind=kind,
                                     source="audit webhook", freeze=freeze and kind != "pause")
        self.store.set_audit_verdict(entry.id, "deviation", None, detail={"kind": kind, "contract": h})
        return {"audit_id": entry.id, "verdict": "deviation", "deviation_id": did, "contract": h}

    def _overtaken(self, entry: AuditEntry, gov: dict) -> bool:
        """Did a lifecycle write of the service's own land after this entry was written?"""
        t = self._entry_time(entry)
        return any(ew["kind"] in ("start", "complete") and ew["landed"] == 1 and ew["created_at"] > t
                   for ew in self.store.expected_writes(gov["environment"], gov["experiment_id"]))

    def _audit_entries(self, project: int) -> list[AuditEntry]:
        """Flagsmith's audit log for the project, merged with the entries its webhook delivered.

        Open-source self-hosted Flagsmith returns no rows from the audit-log API
        (the free plan's audit_log_visibility_days is 0), but its organisation
        webhook still sends every entry, and the service keeps a copy of each.
        """
        merged: dict[str, AuditEntry] = {}
        try:
            for e in self._fs.audit_log(project):
                merged[str(e.id)] = e
        except FlagsmithError as exc:
            log.warning("audit-log API unavailable (%s); using webhook copies only", exc)
        for d in self.store.kept_audit_entries():
            merged.setdefault(str(d["id"]), AuditEntry(id=d["id"], log=d["log"], author=d["author"],
                                                      related_object_type=d["related_object_type"],
                                                      related_object_id=d["related_object_id"],
                                                      environment=d.get("environment"),
                                                      raw={"created_date": d.get("created_date")}))
        return sorted(merged.values(), key=lambda e: _sort_key(e.id))

    def sync_audit(self, project: int) -> list[dict]:
        out = [self.handle_audit(e) for e in self._audit_entries(project)]
        self.drain_notes()
        return out

    def audit_replay(self, project: int) -> dict:
        """Which lifecycle and flag changes on governed experiments a signed contract covers.

        Each entry is first attributed exactly once by ``handle_audit`` (an author-less entry must claim a
        specific expected write and Flagsmith must show its effect). The replay then reports from those
        stored verdicts and re-verifies the signatures behind each matched write.
        """
        self.sync_audit(project)
        verdicts = self.store.audit_verdicts()
        rows = []
        for e in self._audit_entries(project):
            kind, gov = self.classify(e)
            if kind not in ("start", "complete", "pause", "delete", "rollout", "flag_change"):
                continue
            v = verdicts.get(str(e.id)) or {}
            row: dict[str, Any] = {"audit_id": e.id, "log": e.log, "author": e.author, "kind": kind,
                                   "experiment": gov["experiment_id"] if gov else e.related_object_id}
            if not gov or v.get("verdict") == "ignored":
                row["verdict"] = "not governed"
                rows.append(row)
                continue
            if v.get("verdict") == "authorised" and v.get("expected_id"):
                ew = self.store.expected_write(v["expected_id"])
                h = ew["contract_hash"]
                c, _ = self._load(h)
                row["contract"] = h
                row["signed_by"] = c.owner.name
                if ew["kind"] != kind:
                    row["verdict"] = "side effect"
                    row["of"] = ew["kind"]
                    rows.append(row)
                    continue
                ok = self._signature_valid(c, h, "owner") and (kind != "complete" or self._fully_signed(c, h))
                if kind == "complete":
                    p = self.store.proposal(ew["proposal_id"]) if ew["proposal_id"] else None
                    if p and self._autonomous(p):
                        conf_ok = self._autonomy_valid(c, p)
                        row["authorised_by"] = "signed_autonomy"
                    else:
                        conf_ok = bool(p) and self._confirm_valid(c, p, p["confirm_signature"])
                        row["authorised_by"] = "owner_tap"
                    row["confirmed_by"] = p["confirm_signer"] if p else None
                    row["outcome"] = p["outcome"] if p else None
                    row["shipped"] = ew["expect"].get("ship")
                    ok = ok and conf_ok
                row["verdict"] = "signed" if ok else "signature invalid"
            else:
                row["verdict"] = v.get("verdict") or "unattributed"
            rows.append(row)
        counted = [r for r in rows if r["verdict"] not in ("not governed", "side effect")]
        return {
            "project": project,
            "rows": rows,
            "governed_lifecycle_changes": len(counted),
            "mapped_to_signed_contract": sum(1 for r in counted if r["verdict"] == "signed"),
            "deviations": sum(1 for r in counted if r["verdict"] == "deviation"),
            "unverified": sum(1 for r in counted if r["verdict"] == "unverified"),
            "invalid": sum(1 for r in counted if r["verdict"] == "signature invalid"),
            "side_effects": sum(1 for r in rows if r["verdict"] == "side effect"),
            "not_governed": sum(1 for r in rows if r["verdict"] == "not governed"),
        }

    # ------------------------------------------------------------------ agent reads

    def read_experiment(self, environment: str, experiment_id: int) -> dict:
        """Flagsmith's own view of an experiment for the agent: no key, no Flagsmith write.

        On an experiment a contract governs this read is one of the paths a look can be taken on: when the
        smaller arm has reached the next planned count, this read is that look (recorded, and it may fire),
        exactly as if ``look`` had been called. Otherwise, while the contract has not decided, the results
        come back without Flagsmith's chance to win and lift: identities, the sample-ratio p-value and the
        count of the next look only.
        """
        exp = self._fs.get_experiment(environment, experiment_id)
        try:
            snap = self._fs.get_results(environment, experiment_id)
        except FlagsmithError:
            snap = None
        try:
            rate = self._fs.exposure_rate_per_hour(environment, experiment_id)
        except FlagsmithError:
            rate = None
        look = self._look_from_read(environment, experiment_id, exp, snap)
        results = None if snap is None else {
            "as_of": snap.as_of, "identities": snap.identities, "srm_p_value": snap.srm_p_value,
            "metrics": {k: {"chance_to_win": m.chance_to_win, "lift": m.lift, "direction": m.direction}
                        for k, m in snap.metrics.items() if "@" not in k},
        }
        counted = bool(look and look["decision"]["counted"])
        if results is not None and not counted and self._hides_numbers(environment, experiment_id, exp.status):
            results = self._redact_snapshot(results)
            results["next_look_at_identities"] = None if not look else look["decision"]["next_look_at_identities"]
            results["note"] = ("A contract governs this experiment: Flagsmith's chance to win and lift are shown "
                               "only at counted looks. The first read at the next planned count is the look.")
        out = {
            "source": "Flagsmith REST API, read by the contract service",
            "experiment": {"id": exp.id, "name": exp.name, "status": exp.status, "hypothesis": exp.hypothesis,
                           "flag": exp.flag, "variations": [v.key for v in exp.variations],
                           "metrics": [{"name": m.name, "direction": m.direction,
                                        "expected_direction": m.expected_direction} for m in exp.metrics],
                           "rollout": _rollout_of(exp)},
            "results": results,
            "exposure_rate_per_arm_per_hour": rate,
        }
        if counted:
            out["look"] = look
        return out

    def _look_from_read(self, environment: str, experiment_id: int, exp: ExperimentInfo,
                        snap: ResultsSnapshot | None) -> dict | None:
        """Count a look on a plain read when the read reaches the next planned count (see read_experiment).

        Returns the look (``look_id``, ``card_url``, ``decision``, ``proposal``) when one was counted, the
        between-looks decision (not recorded) when not, or None when no active contract governs."""
        active = [r for r in self.store.contract_states(environment, experiment_id) if r["state"] == "active"]
        if not active or snap is None or exp.status not in ("running", "paused"):
            return None
        gov = active[-1]
        c, _ = self._load(gov["hash"])
        lock = self._lock_for(c.experiment)
        if not lock.acquire(blocking=False):
            return None  # a look is being taken right now; it does the counting
        try:
            got = self._analyse(c, gov["hash"], snap, refreshed=False, record_watch=False)
        finally:
            lock.release()
        if got is None:
            return None
        d, look_id, pid = got
        if not look_id:
            return {"hash": gov["hash"], "decision": {"counted": False,
                                                      "next_look_at_identities": d.next_look_at_identities}}
        out: dict[str, Any] = {"hash": gov["hash"], "decision": d.to_dict()}
        self._after_look(gov["hash"], d, look_id, pid, out)
        return out

    # ------------------------------------------------------------------ views

    def _looks_for_view(self, environment: str, experiment_id: int) -> list[dict]:
        """Stored looks, with between-looks numbers dropped while a contract has not decided."""
        looks = self.store.looks(environment, experiment_id)
        if self._hides_numbers(environment, experiment_id):
            looks = [lk if lk["counted"] else {**lk, "decision": self._redact_decision(lk["decision"]),
                                                "snapshot": self._redact_snapshot(lk["snapshot"])}
                     for lk in looks]
        return looks

    def alpha_ledger(self, environment: str, experiment_id: int, up_to_seq: int | None = None) -> dict:
        """Alpha spent so far against the signed alpha, with the boundary each counted look applied."""
        rows = []
        spent = 0.0
        for lk in self.store.looks(environment, experiment_id):
            if up_to_seq is not None and lk["seq"] > up_to_seq:
                break
            if not lk["counted"]:
                continue
            led = lk["decision"].get("ledger") or {}
            rows.append({"seq": lk["seq"], "look_number": lk["decision"].get("look_number"),
                         "contract": lk["contract_hash"], "identities": lk["identities_per_arm"],
                         "boundary_applied": led.get("boundary_applied", lk["decision"].get("boundary_z")),
                         "alpha_spent": led.get("alpha_spent")})
            if led.get("alpha_spent") is not None:
                spent = led["alpha_spent"]
        return {"looks": rows, "spent": spent}

    def experiment_view(self, environment: str, experiment_id: int) -> dict:
        rows = self.store.contracts_for(environment, experiment_id)
        return {
            "contracts": [{"hash": r["hash"], "state": r["state"], "supersedes": r["supersedes"]} for r in rows],
            "looks": [{"id": lk["id"], "seq": lk["seq"], "counted": bool(lk["counted"]), "outcome": lk["outcome"],
                       "look_number": lk["decision"].get("look_number"),
                       "identities_per_arm": lk["identities_per_arm"], "reason": lk["decision"]["reason"],
                       "guardrails": lk["decision"].get("guardrails", [])}
                      for lk in self._looks_for_view(environment, experiment_id)],
            "deviations": self.store.deviations(environment, experiment_id),
        }

    def look_view(self, look_id: str) -> dict:
        lk = self.store.look(look_id)
        if not lk:
            raise NotFound(f"no look {look_id}")
        if not lk["counted"] and self._hides_numbers(lk["environment"], lk["experiment_id"]):
            lk = {**lk, "decision": self._redact_decision(lk["decision"]),
                  "snapshot": self._redact_snapshot(lk["snapshot"])}
        c, row = self._load(lk["contract_hash"])
        props = [p for p in self.store.proposals_for(lk["contract_hash"]) if p["look_id"] == look_id]
        history = [
            {"seq": x["seq"], "counted": bool(x["counted"]), "outcome": x["outcome"],
             "look_number": x["decision"].get("look_number"),
             "identities_per_arm": x["identities_per_arm"], "chance_to_win": x["decision"]["chance_to_win"],
             "boundary_chance": x["decision"]["boundary_chance"], "z": x["decision"]["z"],
             "boundary_z": x["decision"]["boundary_z"], "guardrails": x["decision"].get("guardrails", [])}
            for x in self._looks_for_view(lk["environment"], lk["experiment_id"])
        ]
        ledger = self.alpha_ledger(lk["environment"], lk["experiment_id"], up_to_seq=lk["seq"])
        alpha = {"spent": ledger["spent"], "signed": c.boundary.alpha,
                 "left": max(c.boundary.alpha - ledger["spent"], 0.0),
                 "text": f"Alpha spent so far: {ledger['spent']:.4g} of the signed {c.boundary.alpha:g}",
                 "looks": ledger["looks"]}
        return {
            "alpha": alpha,
            "look": {k: lk[k] for k in ("id", "seq", "counted", "outcome", "identities_per_arm", "refreshed")},
            "decision": lk["decision"],
            "flagsmith": lk["snapshot"],
            "contract": {"hash": lk["contract_hash"], "state": row["state"], "summary": summarise(c),
                         "owner": c.owner.name, "second_signer": c.second_signer.name,
                         "planned": [p.model_dump() for p in c.boundary.planned]},
            "proposal": self._proposal_view(props[-1]) if props else None,
            "notice": self.notice(props[-1]["id"]) if props else None,
            "history": history,
            "confirm_message": None if not props else self.confirm_message(props[-1]).decode(),
        }

    def proposal_card(self, pid: str) -> dict:
        p = self.store.proposal(pid)
        if not p:
            raise NotFound(f"no proposal {pid}")
        c, row = self._load(p["contract_hash"])
        return {
            "proposal": self._proposal_view(p),
            # A proposal is either fired by a look (see its look card) or authorised by an amendment.
            "origin": "amendment" if p["outcome"] == "amendment" else "look",
            "contract": {"hash": p["contract_hash"], "state": row["state"], "summary": summarise(c),
                         "owner": c.owner.name, "amendment": c.amendment.model_dump() if c.amendment else None},
            "confirm_message": self.confirm_message(p).decode(),
            "notice": self.notice(pid),
        }

    # ---------------------------------------------------------- asking the owner

    def notify_owner(self, pid: str, kind: str) -> None:
        """Tell the owner about proposal ``pid``: ``ask`` when it waits for the tap, ``fyi`` when it ran under the
        signed autonomy clause. At most once per proposal and kind (the store records it, so a restart does
        not send again). A failed delivery is a service fault and changes nothing about the decision."""
        if self.notifier is None:
            return
        try:
            p = self.store.proposal(pid)
            if not p:
                return
            self.store.add_notification(proposal_id=pid, kind=kind, contract_hash=p["contract_hash"],
                                        channel=self.notifier.channel, now=self.clock())
        except Exception as exc:  # noqa: BLE001 - asking the owner never breaks the gate
            log.warning("owner notification not recorded: %s", exc)
            return
        self._dispatch(pid, kind, ("pending",))

    def retry_notifications(self, stale_after_seconds: float = 300.0) -> int:
        """Another round for messages that failed (or were cut off mid-send by a restart), up to the
        notifier's attempt limit. Returns how many were tried."""
        if self.notifier is None:
            return 0
        n = 0
        try:
            now = self.clock()
            for r in self.store.notifications(("pending", "failed", "sending")):
                if r["state"] == "sending" and now - r["updated_at"] < stale_after_seconds:
                    continue
                n += 1
                self._dispatch(r["proposal_id"], r["kind"], (r["state"],))
        except Exception as exc:  # noqa: BLE001
            log.warning("owner notification retry failed: %s", exc)
        return n

    def _dispatch(self, pid: str, kind: str, from_states: tuple[str, ...]) -> None:
        if self.notifier is not None and self.notifier.background:
            threading.Thread(target=self._deliver, args=(pid, kind, from_states), daemon=True,
                             name="ulysses-notify").start()
        else:
            self._deliver(pid, kind, from_states)

    def _deliver(self, pid: str, kind: str, from_states: tuple[str, ...]) -> None:
        n = self.notifier
        try:
            if n is None or not self.store.claim_notification(pid, kind, from_states, self.clock()):
                return  # already sent, given up, or another worker holds it
            row = self.store.notification(pid, kind) or {}
            attempts, error = int(row.get("attempts") or 0), None
            try:
                msg: nt.Message | None = self._owner_message(pid, kind)
            except Exception as exc:  # noqa: BLE001
                msg, error = None, f"message not built ({type(exc).__name__})"
            for i in range(n.attempts_per_try if msg else 0):
                if attempts >= n.max_attempts:
                    break
                attempts += 1
                try:
                    n.send(msg)  # type: ignore[arg-type]
                    self.store.finish_notification(pid, kind, state="sent", attempts=attempts, error=None,
                                                   now=self.clock())
                    return
                except nt.NotifyError as exc:
                    error = str(exc)
                    if i + 1 < n.attempts_per_try and attempts < n.max_attempts:
                        n.sleep(1.0)
            state = "gave_up" if attempts >= n.max_attempts or msg is None else "failed"
            self.store.finish_notification(pid, kind, state=state, attempts=attempts, error=error, now=self.clock())
            h = self.store.proposal(pid)["contract_hash"]
            c, _ = self._load(h)
            self._fault(c.experiment, h, "owner_notify_failed",
                        f"could not {'ask' if kind == nt.ASK else 'tell'} the owner about proposal {pid} "
                        f"({error}; attempt {attempts} of {n.max_attempts}"
                        f"{', giving up' if state == 'gave_up' else ', will retry'}). The decision is unchanged; "
                        "the card still shows the action and its state.", repaired=False)
        except Exception as exc:  # noqa: BLE001 - asking the owner never breaks the gate
            log.warning("owner notification failed: %s", exc)

    def _owner_message(self, pid: str, kind: str) -> nt.Message:
        p = self.store.proposal(pid)
        h = p["contract_hash"]
        c, _ = self._load(h)
        lk = self.store.look(p["look_id"]) if p["look_id"] else None
        dec = lk["decision"] if lk else None
        serving = None
        if p["action"] == "ship_treatment":
            serving = (dec or {}).get("winner") or c.experiment.treatment
        elif p["action"] == "keep_control":
            serving = c.experiment.control
        result = json.loads(p["result"]) if p.get("result") else {}
        if result.get("serving"):
            serving = result["serving"]
        if p["outcome"] == "amendment" and c.amendment:
            agent_text, label = c.amendment.reason, "Amendment reason"
        else:
            agent_text, label = c.hypothesis.split(MARK)[0], "Hypothesis"
        return nt.build(kind, experiment=c.experiment.experiment, flag=c.experiment.flag, owner=c.owner.name,
                        outcome=p["outcome"], action=p["action"], serving=serving, decision=dec,
                        card_url=self.link(f"/card/{p['look_id'] or p['id']}", h), agent_text=agent_text,
                        agent_label=label)

    def notice(self, pid: str) -> dict | None:
        """What the card says about asking the owner for proposal ``pid`` (None when there is nothing to say)."""
        p = self.store.proposal(pid)
        if not p:
            return None
        auto = self._autonomous(p)
        kind = nt.FYI if auto else nt.ASK
        try:
            owner = self._load(p["contract_hash"])[0].owner.name
        except UlyssesError:
            owner = "the owner"
        row = self.store.notification(pid, kind)
        if row is None:
            waiting = (not auto and p["state"] in ("pending", "failed")) or (auto and p["state"] == "executed")
            if self.notifier is not None or not waiting:
                return None
            return {"state": "off", "text": f"{owner} was not sent a message. To have the service ask the owner "
                    "when an action waits for a tap, set ULYSSES_NOTIFY_URL in .env (a Slack or Discord webhook, "
                    "an ntfy.sh topic, or any JSON webhook) and run `ulysses notify test`."}
        via = "ntfy" if row["channel"] == "ntfy" else "webhook"
        if row["state"] == "sent":
            text = (f"{owner} was told by message ({via}) that the agent ran "
                    f"'{p['action'].replace('_', ' ')}' on its own under the signed autonomy clause."
                    if auto else
                    f"{owner} was asked by message ({via}) to open this card and confirm. The message grants "
                    "nothing: only the owner's signed tap here runs the action.")
        elif row["state"] in ("pending", "sending"):
            text = f"Sending the message to {owner} ({via})."
        else:
            text = (f"The message to {owner} ({via}) could not be sent ({row['last_error'] or 'no answer'}; "
                    f"attempt {row['attempts']}). "
                    + ("The service gave up; " if row["state"] == "gave_up" else "The service retries; ")
                    + "it is recorded as a service fault and the decision is unchanged.")
        return {"state": row["state"], "channel": via, "attempts": row["attempts"], "text": text}

    def _emit(self, event: str, payload: dict) -> None:
        if self._notify:
            try:
                self._notify(event, payload)
            except Exception as exc:  # noqa: BLE001 - notifications never break the gate
                log.warning("notification failed: %s", exc)


def _sort_key(v: Any) -> tuple:
    try:
        return (0, int(v))
    except (TypeError, ValueError):
        return (1, str(v))


def _signed_split(exp: ExperimentInfo, arms: list[str]) -> ct.SampleRatio:
    """The split to sign: Flagsmith's rollout weights when they cover exactly these arms, else even."""
    live = flagsmith_split(exp)
    if live is not None and {k for k, v in live.items() if v > 0} == set(arms):
        return ct.SampleRatio(split={k: round(live[k], 4) for k in arms})
    return ct.SampleRatio(split=ct.equal_split(arms))


def _errors(exc: ValidationError) -> list[dict]:
    return [{"loc": ".".join(str(x) for x in e["loc"]), "msg": e["msg"]} for e in exc.errors()]


def summarise(c: ct.Contract) -> dict:
    act = c.actions
    return {
        "experiment": c.experiment.experiment,
        "environment": c.experiment.environment,
        "flag": c.experiment.flag,
        "arms": c.experiment.arms,
        "treatments": c.experiment.treatments,
        "comparisons": c.comparisons,
        "comparison_alpha": c.comparison_alpha,
        "multiplicity": (None if c.comparisons == 1 else
                         f"Bonferroni over {c.comparisons} treatment-vs-control comparisons: each has its own "
                         f"boundary at alpha {c.comparison_alpha:.4g}, so the chance of shipping any treatment "
                         f"that does nothing stays at most {c.boundary.alpha / 2:g}"),
        "sample_ratio": None if c.sample_ratio is None else {
            "split": c.sample_ratio.split, "p_threshold": c.sample_ratio.p_threshold,
            "min_total": c.sample_ratio.min_total,
            "text": ("A win is held while the chi-square test of Flagsmith's exposure counts against the split "
                     + ", ".join(f"{k} {v:g}%" for k, v in c.sample_ratio.split.items())
                     + f" gives p below {c.sample_ratio.p_threshold:g} (checked from "
                     f"{c.sample_ratio.min_total} identities)")},
        "hypothesis": c.hypothesis,
        "primary_metric": f"{c.primary_metric.name} should {c.primary_metric.direction}",
        "guardrails": [f"{g.name} {g.direction.replace('_', ' ')} (stop on a {g.alpha:.0%} one-sided "
                       "Pocock-type boundary at each look)" for g in c.guardrails],
        "require_guardrail_results_to_ship": c.require_guardrail_results_to_ship,
        "horizon": f"{c.horizon.identities_per_arm} identities per arm, up to {c.horizon.looks} looks",
        "boundary": f"Lan-DeMets O'Brien-Fleming, alpha {c.boundary.alpha} two-sided",
        "first_reachable_look": next((p.model_dump() for p in c.boundary.planned if p.z is not None), None),
        "final_look": c.boundary.planned[-1].model_dump(),
        "on_win": act.win, "on_loss": act.loss, "on_horizon": act.horizon,
        "on_guardrail_breach": act.guardrail_breach,
        "owner": c.owner.name, "second_signer": c.second_signer.name,
        "start_within_days": c.validity.start_within_days,
        "expires_after_days": c.validity.start_within_days,  # older name, kept for the pages
        "expiry": None if c.validity.expires_after is None else {
            "expires_after": c.validity.expires_after, "words": ct.duration_words(c.validity.expires_after),
            "text": (f"The contract expires {ct.duration_words(c.validity.expires_after)} after the experiment "
                     "starts. If no look has decided by then, the next look ends it with no decision and keeps "
                     "control; it never ships. If the experiment has not started "
                     f"{ct.duration_words(c.validity.expires_after)} after the owner signs, it can no longer "
                     "start.")},
        "design": c.design.model_dump() if c.design else None,
        "amendment": c.amendment.model_dump() if c.amendment else None,
        "autonomy": {"without_confirmation": [] if c.autonomy is None else list(c.autonomy.without_confirmation),
                     "outcomes": c.autonomous_outcomes()},
        "autonomy_text": autonomy_text(c),
        "health": None if c.health is None else {
            "block_ship_when_unhealthy": c.health.block_ship_when_unhealthy,
            "text": ("Shipping the treatment is refused while Flagsmith's Feature Health reports the flag "
                     "unhealthy in this environment, from any provider. Keeping control is never blocked."
                     if c.health.block_ship_when_unhealthy else "Feature Health is not checked before a ship.")},
    }


_OUTCOME_WORDS = {"guardrail_breach": "a guardrail breaks", "loss": "the experiment loses",
                  "horizon": "the experiment reaches its horizon without a decision", "win": "the treatment wins",
                  "expired": "the contract expires without a decision"}


def autonomy_text(c: ct.Contract) -> str:
    """The signed autonomy clause in one plain sentence, for the signing page and the cards."""
    owner = c.owner.name
    outcomes = c.autonomous_outcomes()
    if not outcomes:
        return f"Every action waits for {owner}'s signed tap; the agent carries out nothing on its own."
    words = [_OUTCOME_WORDS[o] for o in outcomes]
    when = words[0] if len(words) == 1 else ", ".join(words[:-1]) + " or " + words[-1]
    return f"The agent may keep control on its own when {when}; shipping always waits for {owner}'s tap."
