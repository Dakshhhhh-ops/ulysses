"""The agent's autonomy level, kept in a Flagsmith flag.

The owner sets how much the agent may do in Flagsmith itself, in the flag ``ulysses_agent_autonomy``,
segmented per owner (a segment on the trait ``ulysses_owner``) with the environment's value for everyone
else. The contract service reads it on every agent call, server-side, by evaluating the flag for the
contract owner's identity through Flagsmith's own flag evaluation (``POST /api/v1/identities/`` with the
environment's client key, transient, so no identity is stored). Values:

* ``off``: grounded. Every agent tool call is refused, with a reason that names the flag and the owner.
* ``ask``: the agent may read, look and propose, but every action waits for the owner's signed tap, even a
  ``keep_control`` the contract's signed ``[autonomy]`` clause would let run without one.
* ``signed``: the contract's signed ``[autonomy]`` clause applies as signed.

The effective level is the stricter of the flag and the signed contract: the flag can only take autonomy
away, never grant more than the owner signed, and shipping always needs the owner's tap whatever the flag
says. A disabled flag reads as ``off``. If the flag cannot be read (Flagsmith does not answer, the flag is
missing, or it holds a value that is not one of the three), the service treats it as ``ask`` and says so.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

FLAG = "ulysses_agent_autonomy"
TRAIT = "ulysses_owner"
LEVELS = ("off", "ask", "signed")  # strictest first
FAIL_SAFE = "ask"
ENVIRONMENT_IDENTITY = "ulysses-environment"  # whose flags are read when no owner is known (the env value)


def identity_for(owner: str | None) -> str:
    return f"ulysses-owner-{owner}" if owner else ENVIRONMENT_IDENTITY


def segment_name(owner: str) -> str:
    return f"ulysses-owner-{owner}"


@dataclass
class AutonomyRead:
    """What the service read from Flagsmith for one owner, and the level it applies."""

    level: str                 # off | ask | signed: what the flag allows (before the contract is applied)
    owner: str | None
    flag: str = FLAG
    value: Any = None          # the flag's value as Flagsmith served it
    enabled: bool | None = None
    source: str = "flagsmith"  # flagsmith | unreadable | missing | invalid
    detail: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def who(self) -> str:
        return self.owner or "this environment"

    def words(self) -> str:
        """One plain line: what the flag says and where it came from."""
        if self.source == "flagsmith":
            return f"{self.flag} is {self.level} for {self.who} in Flagsmith"
        return f"{self.flag} could not be read for {self.who} ({self.detail}), so the service treats it as {self.level}"


def from_flag(owner: str | None, served: tuple[bool, Any] | None, *, flag: str = FLAG) -> AutonomyRead:
    """The level a served flag means. ``served`` is (enabled, value), or None when the flag is not there."""
    if served is None:
        return AutonomyRead(FAIL_SAFE, owner, flag, source="missing",
                            detail=f"Flagsmith has no flag {flag} in this environment")
    enabled, value = served
    if not enabled:
        return AutonomyRead("off", owner, flag, value=value, enabled=False,
                            detail="the flag is disabled in Flagsmith")
    v = str(value).strip().lower() if value is not None else ""
    if v not in LEVELS:
        return AutonomyRead(FAIL_SAFE, owner, flag, value=value, enabled=True, source="invalid",
                            detail=f"its value {value!r} is not one of {', '.join(LEVELS)}")
    return AutonomyRead(v, owner, flag, value=value, enabled=True)


def unreadable(owner: str | None, why: str, *, flag: str = FLAG) -> AutonomyRead:
    return AutonomyRead(FAIL_SAFE, owner, flag, source="unreadable", detail=why)


def stricter(a: str, b: str) -> str:
    return a if LEVELS.index(a) <= LEVELS.index(b) else b


def effective(flag_level: str, contract_signs_autonomy: bool) -> str:
    """The stricter of the flag and the contract: the flag never grants more than the owner signed."""
    return stricter(flag_level, "signed" if contract_signs_autonomy else "ask")


def grounded_reason(read: AutonomyRead) -> str:
    """The refusal the service logs (and the agent is told) when the flag grounds the agent."""
    return f"grounded: {read.flag} is off for {read.who} in Flagsmith"


# ============================================================================ setup and flips (admin key)


def _results(data: Any) -> list:
    return data["results"] if isinstance(data, dict) and "results" in data else (data or [])


def _value(v: str) -> dict:
    return {"type": "unicode", "string_value": v}


class AutonomyAdmin:
    """Create the flag and the per-owner segment overrides, and change an owner's value (setup tooling and
    the owner's own hand in Flagsmith; it needs the organisation admin key, which no agent holds)."""

    def __init__(self, admin, project_id: int, environment: dict, flag: str = FLAG):
        self.a = admin  # ulysses.lab.Admin
        self.pid = int(project_id)
        self.env_id = int(environment["id"])
        self.env_key = environment["key"]
        self.flag = flag
        self._v2: bool | None = None

    def v2(self) -> bool:
        """Whether the environment uses Flagsmith's v2 feature versioning (Flagsmith Cloud does by default)."""
        if self._v2 is None:
            envs = _results(self.a.call("GET", "/api/v1/environments/", params={"project": self.pid}))
            row = next((e for e in envs if int(e["id"]) == self.env_id), {})
            self._v2 = bool(row.get("use_v2_feature_versioning"))
        return self._v2

    def feature(self, default: str) -> int:
        fs = _results(self.a.call("GET", f"/api/v1/projects/{self.pid}/features/", params={"search": self.flag}))
        f = next((x for x in fs if x["name"] == self.flag), None)
        if f is None:
            f = self.a.call("POST", f"/api/v1/projects/{self.pid}/features/", json={
                "name": self.flag, "type": "STANDARD", "initial_value": default, "default_enabled": True,
                "description": "Ulysses: how much the agent may do for each owner (off, ask, signed). The contract "
                               "service reads it on every agent call; it can only take autonomy away."})
        return int(f["id"])

    def segment(self, owner: str) -> int:
        name = segment_name(owner)
        sg = _results(self.a.call("GET", f"/api/v1/projects/{self.pid}/segments/", params={"q": name}))
        s = next((x for x in sg if x["name"] == name), None)
        if s is None:
            s = self.a.call("POST", f"/api/v1/projects/{self.pid}/segments/", json={
                "name": name, "project": self.pid,
                "rules": [{"type": "ALL", "conditions": [], "rules": [
                    {"type": "ANY", "rules": [], "conditions": [
                        {"property": TRAIT, "operator": "EQUAL", "value": owner}]}]}]})
        return int(s["id"])

    # ---- the feature states ----------------------------------------------------------

    def _live_states(self, fid: int) -> list[dict]:
        if self.v2():
            vs = _results(self.a.call("GET", f"/api/v1/environments/{self.env_id}/features/{fid}/versions/"))
            live = [v for v in vs if v.get("is_live")] or vs
            if not live:
                return []
            newest = max(live, key=lambda v: v.get("live_from") or v.get("created_at") or "")
            return _results(self.a.call(
                "GET", f"/api/v1/environments/{self.env_id}/features/{fid}/versions/{newest['uuid']}/featurestates/"))
        return _results(self.a.call("GET", "/api/v1/features/featurestates/",
                                    params={"environment": self.env_id, "feature": fid}))

    @staticmethod
    def _segment_of(fs: dict) -> int | None:
        seg = fs.get("feature_segment")
        if isinstance(seg, dict):
            return seg.get("segment")
        return None if seg is None else seg  # v1 lists the feature-segment id here, resolved by the caller

    def set_value(self, fid: int, value: str, *, owner: str | None = None, enabled: bool = True) -> None:
        """Set the environment's value (``owner`` None) or ``owner``'s segment override, creating it if needed."""
        sid = self.segment(owner) if owner else None
        if self.v2():
            states = self._live_states(fid)
            exists = any(self._segment_of(s) == sid for s in states) if sid else True
            fs = {"feature_segment": {"segment": sid} if sid else None, "enabled": enabled,
                  "feature_state_value": _value(value)}
            body = {"publish_immediately": True,
                    ("feature_states_to_update" if exists else "feature_states_to_create"): [fs]}
            self.a.call("POST", f"/api/v1/environments/{self.env_id}/features/{fid}/versions/", json=body)
            return
        # v1 (self-hosted default): one feature state per environment, one per feature segment.
        if sid is None:
            st = next((s for s in self._live_states(fid) if not s.get("feature_segment") and not s.get("identity")),
                      None)
            if st is None:
                raise RuntimeError(f"no environment feature state for {self.flag}")
            self.a.call("PATCH", f"/api/v1/environments/{self.env_key}/featurestates/{st['id']}/",
                        json={"enabled": enabled, "feature_state_value": value})
            return
        segs = _results(self.a.call("GET", "/api/v1/features/feature-segments/",
                                    params={"environment": self.env_id, "feature": fid}))
        fseg = next((x for x in segs if int(x.get("segment", -1)) == sid), None)
        if fseg is None:
            fseg = self.a.call("POST", "/api/v1/features/feature-segments/",
                               json={"feature": fid, "segment": sid, "environment": self.env_id})
        st = next((s for s in self._live_states(fid) if s.get("feature_segment") == fseg["id"]), None)
        if st is None:
            self.a.call("POST", "/api/v1/features/featurestates/", json={
                "feature": fid, "environment": self.env_id, "feature_segment": fseg["id"], "enabled": enabled,
                "feature_state_value": _value(value)})  # this endpoint wants the typed dict, not a bare string (400)
        else:
            self.a.call("PATCH", f"/api/v1/features/featurestates/{st['id']}/",
                        json={"enabled": enabled, "feature_state_value": _value(value)})

    def ensure(self, owners: dict[str, str], default: str = FAIL_SAFE) -> dict:
        """The flag with ``default`` for the environment and one segment override per owner."""
        fid = self.feature(default)
        for owner, value in owners.items():
            self.set_value(fid, value, owner=owner)
        return {"flag": self.flag, "feature_id": fid, "default": default, "owners": dict(owners),
                "versioning": "v2" if self.v2() else "v1"}


def read_served(http, environment_key: str, owner: str | None, flag: str = FLAG) -> tuple[bool, Any] | None:
    """Evaluate the flag for ``owner`` the way an SDK would; (enabled, value), or None if the flag is absent.

    ``http`` is an httpx.Client on the Flagsmith API root. Raises httpx errors and ValueError on a bad reply."""
    body: dict[str, Any] = {"identifier": identity_for(owner), "transient": True,
                            "traits": [{"trait_key": TRAIT, "trait_value": owner}] if owner else []}
    r = http.post("/api/v1/identities/", headers={"X-Environment-Key": environment_key}, json=body)
    r.raise_for_status()
    for f in r.json().get("flags") or []:
        if (f.get("feature") or {}).get("name") == flag:
            return bool(f.get("enabled")), f.get("feature_state_value")
    return None
