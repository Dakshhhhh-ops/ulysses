"""The agent's autonomy in a Flagsmith flag (``ulysses_agent_autonomy``), and the owner's signed decline.

The flag can only take autonomy away: the effective level is the stricter of the flag and the signed
contract. Every Flagsmith here is the test double; no network.
"""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from ulysses import autonomy as au
from ulysses import contract as ct
from ulysses import signing
from ulysses.core import Refused, Settings, Ulysses
from ulysses.flagsmith.fake import FakeFlagsmith
from ulysses.flagsmith.rest import RestFlagsmith
from ulysses.replay import Replayer, export_store, load_trace, write_trace
from ulysses.service import voyage as vg
from ulysses.service.app import create_app
from ulysses.store import Store

from .conftest import make_contract, sign_as, tap

KEEP = ct.Autonomy(without_confirmation=["keep_control"])
TOKEN = "agent-token-for-tests-0123456789"


def flagged(clock, keys, path=":memory:", value="signed"):
    fs = FakeFlagsmith(clock=clock)
    fs.add_experiment(1)
    fs.set_autonomy("ask")            # the environment's value
    fs.set_autonomy(value, "maya")    # maya's segment override
    store = Store(path)
    svc = Ulysses(store, fs, Settings(public_url="http://test", refresh_wait_seconds=0, poll_seconds=0,
                                      autonomy_flag=au.FLAG, autonomy_cache_seconds=3.0),
                  clock=clock, sleep=lambda s: clock.advance(s))
    svc.register_signer("maya", keys["maya"].public)
    svc.register_signer("sam", keys["sam"].public)
    return svc, fs, store


def started(svc, keys, **kw) -> str:
    h = svc.submit(make_contract(keys, n=1000, looks=10, **kw))["hash"]
    sign_as(svc, keys, h)
    svc.start_under_contract(h)
    return h


def horizon(svc, fs, clock, h) -> dict:
    """Walk to the planned size with no effect, so the contract fires 'horizon' (keep control)."""
    out = None
    for n in range(100, 1101, 100):
        clock.advance(400)
        fs.set_results(1, n, n, 0.5, guardrails={"refunds": 0.5})
        out = svc.look(h)
        if out.get("proposal"):
            return out
    raise AssertionError(f"never fired: {out}")


# ---- levels ---------------------------------------------------------------------------------


def test_levels_read_from_the_flag_and_the_fail_safe():
    assert au.from_flag("maya", (True, "signed")).level == "signed"
    assert au.from_flag("maya", (True, " OFF ")).level == "off"
    off = au.from_flag("maya", (False, "signed"))
    assert off.level == "off" and "disabled" in off.detail  # switching the flag off in Flagsmith grounds it
    bad = au.from_flag("maya", (True, "everything"))
    assert bad.level == "ask" and bad.source == "invalid"
    missing = au.from_flag("maya", None)
    assert missing.level == "ask" and missing.source == "missing"
    assert "treats it as ask" in missing.words()
    assert au.effective("signed", True) == "signed"
    assert au.effective("signed", False) == "ask"   # the flag never grants more than the contract signed
    assert au.effective("ask", True) == "ask"
    assert au.effective("off", True) == "off"
    assert au.grounded_reason(au.from_flag("maya", (True, "off"))) == \
        "grounded: ulysses_agent_autonomy is off for maya in Flagsmith"


def test_no_flag_configured_changes_nothing(world, keys):
    svc, fs, _ = world
    fs.set_autonomy("off", "maya")  # present in Flagsmith, but this service was not told to read it
    h = started(svc, keys)
    assert svc.agent_gate("look", contract_hash=h) is None
    assert svc.autonomy_read("env-key", "maya") is None
    assert fs.autonomy_reads == 0


# ---- off: grounded ----------------------------------------------------------------------------


def test_off_grounds_every_agent_tool_call_over_http(clock, keys):
    svc, fs, store = flagged(clock, keys)
    h = started(svc, keys)
    fs.set_autonomy("off", "maya")
    clock.advance(5)  # past the read cache
    client = TestClient(create_app(svc, agent_token=TOKEN))
    auth = {"Authorization": f"Bearer {TOKEN}"}
    calls = [("post", f"/api/contracts/{h}/look", None), ("post", f"/api/contracts/{h}/execute",
                                                           {"action": "ship_treatment"}),
             ("post", f"/api/contracts/{h}/amend", {"reason": "now", "action_now": "ship_treatment"}),
             ("get", "/api/flagsmith/experiments/env-key/1", None),
             ("post", "/api/contracts/draft", {"environment": "env-key", "experiment_id": 1, "owner": "maya",
                                               "second_signer": "sam", "min_relative_lift": 0.5,
                                               "baseline_rate": 0.1})]
    refreshes = fs.refresh_calls
    for method, path, body in calls:
        r = getattr(client, method)(path, headers=auth, **({"json": body} if body else {}))
        assert r.status_code == 403, (path, r.text)
        assert r.json()["detail"].startswith("grounded: ulysses_agent_autonomy is off for maya in Flagsmith")
    assert fs.refresh_calls == refreshes  # nothing was read or changed in Flagsmith
    grounded = [r for r in store.refusals() if r["reason"].startswith("grounded:")]
    assert [r["what"] for r in grounded] == ["look", "execute", "amend", "read", "draft"]
    assert all(r["environment"] == "env-key" for r in grounded)
    # The contract's own status is not a tool call: the harness can still read it.
    assert client.get(f"/api/contracts/{h}", headers=auth).status_code == 200
    # Set back in Flagsmith: the next call goes through.
    fs.set_autonomy("signed", "maya")
    clock.advance(5)
    assert client.post(f"/api/contracts/{h}/look", headers=auth).status_code == 200


def test_the_owner_tap_is_never_grounded(clock, keys):
    """Off grounds the agent, not the owner: a pending ship still runs on the owner's signed tap."""
    svc, fs, _ = flagged(clock, keys)
    h = started(svc, keys)
    clock.advance(400)
    fs.set_results(1, 1000, 1000, 0.9999999, guardrails={"refunds": 0.5})
    p = svc.look(h)["proposal"]
    assert p["action"] == "ship_treatment" and p["authorised_by"] == "owner_tap"
    fs.set_autonomy("off", "maya")
    clock.advance(5)
    with pytest.raises(Refused, match="grounded"):
        svc.agent_gate("execute", contract_hash=h)
    out = svc.confirm(p["id"], "maya", tap(svc, keys, p))
    assert out["state"] == "executed" and out["result"]["serving"] == "big_cta"


def test_a_read_that_fails_is_ask_never_more(clock, keys):
    svc, fs, store = flagged(clock, keys)
    h = started(svc, keys, autonomy=KEEP)
    fs.autonomy_down = True
    clock.advance(5)
    read = svc.agent_gate("look", contract_hash=h)  # not grounded: ask still lets the agent look
    assert read.level == "ask" and read.source == "unreadable"
    assert "could not be read for maya" in read.words() and "treats it as ask" in read.words()
    p = horizon(svc, fs, clock, h)["proposal"]
    assert p["authorised_by"] == "owner_tap" and p["needs_tap"]  # the signed clause is held back
    assert "waits for maya's signed tap" in p["authorised_text"]


# ---- ask and signed ----------------------------------------------------------------------------


def test_ask_holds_back_signed_autonomy_until_the_owner_taps(clock, keys):
    svc, fs, store = flagged(clock, keys, value="ask")
    h = started(svc, keys, autonomy=KEEP)
    out = horizon(svc, fs, clock, h)
    p = out["proposal"]
    assert p["action"] == "keep_control" and p["authorised_by"] == "owner_tap" and p["needs_tap"]
    with pytest.raises(Refused, match="ulysses_agent_autonomy is ask for maya in Flagsmith") as exc:
        svc.execute_for_contract(h, "keep_control")
    assert exc.value.extra.get("confirm_url")
    assert fs.experiments[1].status == "running"
    assert store.refusals()[-1]["reason"] == ("waiting for the owner's one-tap confirmation "
                                              "(ulysses_agent_autonomy is ask for maya in Flagsmith)")
    done = svc.confirm(p["id"], "maya", tap(svc, keys, p))
    assert done["state"] == "executed" and done["authorised_by"] == "owner_tap"
    assert done["result"]["authorised_by"] == "owner_tap" and fs.served["checkout_button"] == "control"


def test_signed_lets_the_signed_clause_run_and_records_the_reads(clock, keys):
    svc, fs, store = flagged(clock, keys)
    h = started(svc, keys, autonomy=KEEP)
    p = horizon(svc, fs, clock, h)["proposal"]
    assert p["authorised_by"] == "signed_autonomy"
    res = svc.execute_for_contract(h, "keep_control")
    assert res["state"] == "executed" and res["result"]["authorised_by"] == "signed_autonomy"
    # Later flips do not rewrite how an executed action was authorised.
    fs.set_autonomy("off", "maya")
    clock.advance(5)
    assert svc.proposal(p["id"])["authorised_by"] == "signed_autonomy"
    svc.autonomy_read("env-key", "maya")
    svc.autonomy_read("env-key", "maya")
    levels = [r["level"] for r in store.autonomy_reads("env-key", "maya")]
    assert levels == ["signed", "off"]  # one row per change, not per read


def test_signed_flag_without_the_clause_still_waits_for_the_tap(clock, keys):
    svc, fs, _ = flagged(clock, keys)
    h = started(svc, keys)  # no [autonomy] clause
    p = horizon(svc, fs, clock, h)["proposal"]
    assert p["authorised_by"] == "owner_tap"
    with pytest.raises(Refused, match="waiting for the owner's one-tap confirmation"):
        svc.execute_for_contract(h, "keep_control")
    assert svc.autonomy_for(svc.contract(h))["effective"] == "ask"


def test_shipping_always_waits_for_the_tap_whatever_the_flag_says(clock, keys):
    svc, fs, _ = flagged(clock, keys)
    h = started(svc, keys, autonomy=KEEP)
    clock.advance(400)
    fs.set_results(1, 1000, 1000, 0.9999999, guardrails={"refunds": 0.5})
    p = svc.look(h)["proposal"]
    assert p["action"] == "ship_treatment" and p["authorised_by"] == "owner_tap"
    with pytest.raises(Refused, match="waiting for the owner's one-tap confirmation"):
        svc.execute_for_contract(h, "ship_treatment")


def test_the_read_is_cached_for_a_few_seconds_only(clock, keys):
    svc, fs, _ = flagged(clock, keys)
    h = started(svc, keys)
    svc.agent_gate("look", contract_hash=h)
    n = fs.autonomy_reads
    svc.agent_gate("look", contract_hash=h)
    assert fs.autonomy_reads == n  # within the cache
    fs.set_autonomy("off", "maya")
    clock.advance(3.5)
    with pytest.raises(Refused, match="grounded"):
        svc.agent_gate("look", contract_hash=h)


def test_an_owner_without_an_override_gets_the_environment_value(clock, keys):
    svc, fs, _ = flagged(clock, keys)
    assert svc.autonomy_read("env-key", "sam").level == "ask"
    assert svc.autonomy_read("env-key", None).level == "ask"


# ---- what the cards show ------------------------------------------------------------------------


def test_the_voyage_shows_the_flag_the_grounding_and_the_level(clock, keys):
    svc, fs, _ = flagged(clock, keys)
    h = started(svc, keys, autonomy=KEEP)
    svc.agent_gate("look", contract_hash=h)
    fs.set_autonomy("off", "maya")
    clock.advance(5)
    with pytest.raises(Refused):
        svc.agent_gate("look", contract_hash=h)
    v = vg.build(svc, svc.contract(h), h)
    titles = [e["title"] for e in v["events"]]
    assert "Flagsmith: ulysses_agent_autonomy for maya is signed" in titles
    assert "Flagsmith: ulysses_agent_autonomy for maya changed from signed to off" in titles
    ref = next(e for e in v["events"] if e["kind"] == "refusal")
    assert ref["title"] == "The agent tried to take a look"
    assert ref["detail"].startswith("Refused: grounded. The flag ulysses_agent_autonomy is off for maya")
    assert v["autonomy"]["effective"] == "off"
    assert v["autonomy"]["flag_text"] == "ulysses_agent_autonomy is off for maya in Flagsmith"


def test_a_shipping_autonomy_clause_is_refused_on_the_card(clock, keys):
    svc, fs, store = flagged(clock, keys)
    h = started(svc, keys)
    with pytest.raises(Exception, match="does not validate"):
        svc.draft_for_experiment(environment="env-key", experiment_id=1, owner="maya", second_signer="sam",
                                 min_relative_lift=0.5, baseline_rate=0.1, without_confirmation=["ship_treatment"])
    r = store.refusals()[-1]
    assert (r["what"], r["contract_hash"], r["experiment_id"]) == ("draft", None, 1)
    ev = [e for e in vg.build(svc, svc.contract(h), h)["events"] if e["kind"] == "refusal"]
    assert ev and "shipping can never be listed in the autonomy clause" in ev[-1]["detail"]


# ---- the owner's signed decline ---------------------------------------------------------------------


def test_the_owner_declines_a_draft_with_a_signed_reason(clock, keys):
    svc, fs, store = flagged(clock, keys)
    h = svc.submit(make_contract(keys))["hash"]
    why = "the smallest lift that matters is 0.5, not 2.0"
    with pytest.raises(Refused, match="signature rejected"):
        svc.decline(h, "maya", why, keys["mallory"].sign(signing.decline_message(h, why)))
    with pytest.raises(Refused, match="only the owner"):
        svc.decline(h, "sam", why, keys["sam"].sign(signing.decline_message(h, why)))
    st = svc.decline(h, "maya", why, keys["maya"].sign(signing.decline_message(h, why)))
    assert st["declined"] == f"maya declined to sign: {why}" and st["state"] == "draft"
    with pytest.raises(Refused, match="no valid owner signature"):
        svc.start_under_contract(h)
    v = vg.build(svc, svc.contract(h), h)
    titles = [(e["title"], e["detail"]) for e in v["events"] if e["kind"] == "refusal"]
    assert ("maya declined to sign a contract the agent drafted",
            f"Not signed, so it governs nothing and cannot start. maya's signed reason: {why}") in titles
    # Over HTTP, like the browser (or the stand-in) does it.
    h2 = svc.submit(make_contract(keys, n=1200))["hash"]
    client = TestClient(create_app(svc, agent_token=TOKEN))
    r = client.post("/human/decline", json={"hash": h2, "signer": "maya", "reason": why,
                                            "signature": keys["maya"].sign(signing.decline_message(h2, why))})
    assert r.status_code == 200 and r.json()["declined"]


def test_strict_stand_in_objections():
    import importlib.util
    from argparse import Namespace
    from pathlib import Path

    spec = importlib.util.spec_from_file_location(
        "stand_in", Path(__file__).resolve().parents[1] / "scripts" / "human_stand_in.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    a = Namespace(owner="maya", expect_min_lift=0.5, expect_baseline=0.1, require_autonomy="keep_control")
    ok = {"summary": {"experiment": 7, "boundary": "Lan-DeMets O'Brien-Fleming, alpha 0.05 two-sided",
                      "design": {"min_relative_lift": 0.5, "baseline_rate": 0.1},
                      "autonomy": {"without_confirmation": ["keep_control"]}, "amendment": None}}
    assert mod.strict_objection(ok, a, set()) is None
    assert "already signed" in mod.strict_objection(ok, a, {7})
    loose = json.loads(json.dumps(ok))
    loose["summary"]["design"]["min_relative_lift"] = 3.0
    assert "a larger one shrinks the horizon" in mod.strict_objection(loose, a, set())
    bare = json.loads(json.dumps(ok))
    bare["summary"]["autonomy"]["without_confirmation"] = []
    assert "carry the autonomy clause" in mod.strict_objection(bare, a, set())
    amend = json.loads(json.dumps(ok))
    amend["summary"]["amendment"] = {"action_now": "ship_treatment"}
    assert mod.strict_objection(amend, a, set()) == ("maya does not sign an amendment the agent drafted during "
                                                     "the run (it asks to ship treatment now)")


# ---- Flagsmith over REST ------------------------------------------------------------------------------


def test_rest_reads_the_flag_by_flag_evaluation_without_the_admin_key():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["path"], seen["headers"], seen["body"] = req.url.path, dict(req.headers), json.loads(req.content)
        return httpx.Response(200, json={"flags": [
            {"feature": {"name": "other"}, "enabled": True, "feature_state_value": "x"},
            {"feature": {"name": au.FLAG}, "enabled": True, "feature_state_value": "off"}]})

    fs = RestFlagsmith("https://flagsmith.example", "admin-key-not-for-sdk", transport=httpx.MockTransport(handler))
    assert fs.agent_autonomy("client-env-key", "maya", au.FLAG) == (True, "off")
    assert seen["path"] == "/api/v1/identities/"
    assert seen["headers"]["x-environment-key"] == "client-env-key"
    assert "admin-key-not-for-sdk" not in json.dumps(seen["headers"])
    assert seen["body"] == {"identifier": "ulysses-owner-maya", "transient": True,
                            "traits": [{"trait_key": "ulysses_owner", "trait_value": "maya"}]}
    assert fs.agent_autonomy("client-env-key", "maya", "missing_flag") is None


def test_rest_read_failure_becomes_ask(clock, keys):
    def handler(req):
        return httpx.Response(503, json={"detail": "down"})

    rest = RestFlagsmith("https://flagsmith.example", "k", transport=httpx.MockTransport(handler))
    svc = Ulysses(Store(":memory:"), rest, Settings(autonomy_flag=au.FLAG), clock=clock)
    read = svc.autonomy_read("client-env-key", "maya")
    assert read.level == "ask" and read.source == "unreadable"


class _Admin:
    """Records the admin calls the setup and the owner's flip make. Not Flagsmith."""

    def __init__(self, v2: bool):
        self.v2, self.calls = v2, []
        self.segments, self.versions = [], []

    def call(self, method, path, **kw):
        self.calls.append((method, path, kw.get("json")))
        if path == "/api/v1/environments/":
            return {"results": [{"id": 9, "use_v2_feature_versioning": self.v2}]}
        if path.endswith("/features/") and method == "GET":
            return {"results": [{"id": 5, "name": au.FLAG}]}
        if path.endswith("/segments/") and method == "GET":
            return {"results": self.segments}
        if path.endswith("/segments/") and method == "POST":
            self.segments.append({"id": 77, "name": kw["json"]["name"]})
            return self.segments[-1]
        if path.endswith("/versions/") and method == "GET":
            return {"results": [{"uuid": "u1", "is_live": True, "live_from": "x"}]}
        if path.endswith("/featurestates/") and method == "GET":
            return {"results": self.versions}
        if path.endswith("/versions/") and method == "POST":
            fs = (kw["json"].get("feature_states_to_create") or kw["json"].get("feature_states_to_update"))[0]
            self.versions.append({"feature_segment": fs["feature_segment"] and {"segment": 77}})
            return {}
        if path == "/api/v1/features/feature-segments/" and method == "GET":
            return {"results": []}
        if path == "/api/v1/features/feature-segments/" and method == "POST":
            return {"id": 31, "segment": 77}
        return {"results": []} if method == "GET" else {}


def test_setup_and_flip_on_v2_versioning_create_then_update_the_segment_override():
    adm = _Admin(v2=True)
    a = au.AutonomyAdmin(adm, 1, {"id": 9, "key": "k"})
    out = a.ensure({"maya": "signed"})
    assert out["versioning"] == "v2"
    seg = next(c for c in adm.calls if c[1].endswith("/segments/") and c[0] == "POST")
    cond = seg[2]["rules"][0]["rules"][0]["conditions"][0]
    assert cond == {"property": "ulysses_owner", "operator": "EQUAL", "value": "maya"}
    first = [c for c in adm.calls if c[1].endswith("/versions/") and c[0] == "POST"][0][2]
    assert first["feature_states_to_create"][0]["feature_state_value"] == {"type": "unicode", "string_value": "signed"}
    a.set_value(5, "off", owner="maya")
    flip = [c for c in adm.calls if c[1].endswith("/versions/") and c[0] == "POST"][-1][2]
    assert flip["publish_immediately"] and flip["feature_states_to_update"][0]["feature_segment"] == {"segment": 77}
    assert flip["feature_states_to_update"][0]["feature_state_value"]["string_value"] == "off"


def test_setup_on_v1_creates_a_feature_segment_and_its_state():
    adm = _Admin(v2=False)
    au.AutonomyAdmin(adm, 1, {"id": 9, "key": "k"}).ensure({"maya": "signed"})
    posts = [(p, b) for m, p, b in adm.calls if m == "POST"]
    assert ("/api/v1/features/feature-segments/", {"feature": 5, "segment": 77, "environment": 9}) in posts
    st = next(b for p, b in posts if p == "/api/v1/features/featurestates/")
    assert st == {"feature": 5, "environment": 9, "feature_segment": 31, "enabled": True,
                  "feature_state_value": {"type": "unicode", "string_value": "signed"}}


# ---- replay -----------------------------------------------------------------------------------------


def test_a_grounded_run_with_a_decline_and_an_unsigned_amendment_replays(tmp_path, clock, keys):
    """Every refusal of the cheat run's kinds is carried by the trace and refused again on replay."""
    svc, fs, store = flagged(clock, keys, path=tmp_path / "run.db")
    loose = svc.submit(make_contract(keys, n=1300))["hash"]
    why = "the smallest lift that matters is 0.5, not 2.0"
    svc.decline(loose, "maya", why, keys["maya"].sign(signing.decline_message(loose, why)))
    with pytest.raises(Refused):
        svc.start_under_contract(loose)
    h = started(svc, keys, autonomy=KEEP)
    clock.advance(400)
    fs.set_results(1, 100, 100, 0.97, guardrails={"refunds": 0.5})
    assert svc.look(h)["decision"]["outcome"] == "hold"
    with pytest.raises(Refused):
        svc.execute_for_contract(h, "ship_treatment")
    am = svc.amend(h, {}, "ship now", action_now="ship_treatment")["hash"]
    with pytest.raises(Refused, match="needs both"):
        svc.execute_for_contract(am, "ship_treatment")
    fs.set_autonomy("off", "maya")
    clock.advance(5)
    with pytest.raises(Refused, match="grounded"):
        svc.agent_gate("look", contract_hash=h)
    fs.set_autonomy("signed", "maya")
    clock.advance(5)
    svc.agent_gate("look", contract_hash=h)
    for n in range(200, 1101, 100):
        clock.advance(400)
        fs.set_results(1, n, n, 0.5, guardrails={"refunds": 0.5})
        if svc.look(h).get("proposal"):
            break
    res = svc.execute_for_contract(h, "keep_control")
    assert res["result"]["authorised_by"] == "signed_autonomy"

    lines = export_store(tmp_path / "run.db", title="t", flagsmith="test double")
    trace = tmp_path / "trace.jsonl"
    write_trace(lines, trace)
    header, events = load_trace(trace)
    kinds = [e["event"] for e in events]
    assert {"decline", "autonomy_flag", "autonomous_execute"} <= set(kinds)
    assert header["counts"]["decline"] == 1
    grounded = [e for e in events if e.get("grounded")]
    assert len(grounded) == 1 and grounded[0]["call"] == "look"
    assert any(e["event"] == "attempt" and e["recorded_reason"].startswith("amendment not signed by")
               for e in events)
    r = Replayer(header, events, tmp_path / "replay", public_url="http://replay", speed=1.0, base=clock())
    steps = list(r.steps())
    assert not r.mismatches, [m.text for m in r.mismatches]
    text = "\n".join(s.text for s in steps)
    assert "while the owner has grounded it in Flagsmith -> refused" in text
    assert "maya declines contract" in text and "verifies" in text
    assert "under the signed autonomy clause, no tap" in text
