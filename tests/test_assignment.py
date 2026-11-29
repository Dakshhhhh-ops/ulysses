"""Re-deriving Flagsmith's arm assignment offline with flagsmith-flag-engine (ulysses.assignment)."""

import hashlib

from ulysses import assignment as a

FLAG = "checkout_cta"
ENV_KEY = "fixtureEnvKey123"


def _doc(weight: float = 50.0, completed_with: str | None = None) -> dict:
    """An environment document in Flagsmith's shape while an experiment runs (or after it completed)."""
    mv = lambda w, base: [{"id": base, "percentage_allocation": w,  # noqa: E731
                           "multivariate_feature_option": {"id": 38633, "key": "bold", "value": "bold"}}]
    default = {"feature": {"id": 11, "name": FLAG}, "enabled": True, "django_id": 1001,
               "featurestate_uuid": "u-1001", "feature_state_value": "classic", "feature_segment": None,
               "updated_at": "not-a-real-field-value",
               "multivariate_feature_state_values": mv(100.0 if completed_with == "bold" else 0.0, 501)}
    segments = []
    if completed_with is None:
        segments.append({"id": 9001, "name": "experiment-7-rollout", "created_at": "x",
                         "rules": [{"type": "ALL", "rules": [], "conditions": [
                             {"operator": "PERCENTAGE_SPLIT", "property_": "$.identity.key", "value": "100.0"}]}],
                         "feature_states": [{**default, "django_id": 2002, "featurestate_uuid": "u-2002",
                                             "feature_segment": {"priority": 0},
                                             "multivariate_feature_state_values": mv(weight, 502)}]})
    other = {"feature": {"id": 12, "name": "other_flag"}, "enabled": True, "django_id": 3003,
             "featurestate_uuid": "u-3003", "feature_state_value": "x", "multivariate_feature_state_values": []}
    return {"api_key": ENV_KEY, "name": "fixture", "updated_at": "x", "amplitude_config": {"api_key": "secret"},
            "project": {"id": 1, "name": "p", "segments": segments}, "feature_states": [default, other],
            "identity_overrides": []}


def _by_hand(identifier: str, weight: float) -> str:
    """Flagsmith's split, computed here without the engine: MD5 of '<feature state id>,<env key>_<identifier>'."""
    h = int(hashlib.md5(f"2002,{ENV_KEY}_{identifier}".encode()).hexdigest(), 16)
    pct = ((h % 9999) / 9998) * 100
    return "bold" if pct < weight else "control"


def test_engine_is_the_one_flagsmith_2_295_2_locks():
    assert a.engine_version() == a.FLAGSMITH_RELEASE_ENGINE == "11.1.2"


def test_engine_agrees_with_the_hash_worked_by_hand():
    doc = _doc(weight=30.0)
    got = [a.evaluate(doc, FLAG, f"visitor-{i}")["variant"] for i in range(400)]
    assert got == [_by_hand(f"visitor-{i}", 30.0) for i in range(400)]
    assert 0 < got.count("bold") < 400


def test_pruned_document_evaluates_the_same_and_carries_no_times_or_configs():
    doc = _doc()
    p = a.prune_document(doc, FLAG)
    text = str(p)
    assert "updated_at" not in text and "created_at" not in text and "secret" not in text and "other_flag" not in text
    for i in range(200):
        assert a.evaluate(p, FLAG, f"v{i}") == a.evaluate(doc, FLAG, f"v{i}")


def test_check_exposures_counts_matches_and_lists_mismatches():
    doc = a.prune_document(_doc(), FLAG)
    rows = [{"identity": f"v{i}", "served": _by_hand(f"v{i}", 50.0)} for i in range(40)]
    lines = []
    a.check_exposures({"environment_document": doc, "flag": FLAG, "exposures": rows}, None,
                      lambda *t: lines.append(t))
    assert lines[0][0] == "PASS" and lines[0][2].startswith("40 of 40 identities match Flagsmith's own engine")
    flipped = rows[:-1] + [{"identity": "v39", "served": "control" if rows[-1]["served"] == "bold" else "bold"}]
    lines = []
    a.check_exposures({"environment_document": doc, "flag": FLAG, "exposures": flipped}, None,
                      lambda *t: lines.append(t))
    assert lines[0][0] == "FAIL" and "39 of 40" in lines[0][2] and "v39" in lines[0][2]


def test_missing_identities_say_not_recorded_and_are_not_a_pass():
    lines = []
    a.check_exposures(None, FLAG, lambda *t: lines.append(t))
    assert lines[0][0] == a.INFO and "not recorded in this bundle" in lines[0][2]


class _Gw:
    def __init__(self, doc, lag=0):
        self.doc, self.lag, self.reads = doc, lag, 0

    def environment_document(self, environment):
        return self.doc

    def identity_flag(self, environment, identifier, flag):
        self.reads += 1
        if self.reads <= self.lag:  # Cloud's edge can lag the write
            return {"enabled": True, "value": "classic", "variant": "control"}
        r = a.evaluate(self.doc, flag, identifier)
        return {"enabled": r["enabled"], "value": r["value"], "variant": r["variant"]}


def test_read_back_after_ship_and_after_keep_control():
    for decided, ship in (("bold", "bold"), (None, "control")):
        doc = _doc(completed_with=decided or "none")
        rb = a.read_back(_Gw(doc, lag=2), ENV_KEY, FLAG, ship, wait=lambda s: None)
        assert rb["state"] == "read" and rb["served"] == ship and rb["matches"]
        assert rb["identity"].startswith(a.READBACK_PREFIX)
        assert a.read_back_words(rb, FLAG) == f"Read back: a new visitor now gets {ship}"
        lines = []
        a.check_read_back(lambda *t: lines.append(t), "outcome P-1", ship, FLAG, {"read_back": rb})
        assert [x[0] for x in lines] == ["PASS", "PASS"], lines


def test_read_back_that_serves_the_wrong_arm_fails():
    doc = _doc()  # still running: about half of new identities get bold
    rb = {"state": "read", "identity": "ulysses-readback-x", "served": "control", "expected": "bold"}
    lines = []
    a.check_read_back(lambda *t: lines.append(t), "outcome P-1", "bold", FLAG, {"read_back": rb})
    assert lines[0][0] == "FAIL"
    lines = []
    a.check_read_back(lambda *t: lines.append(t), "outcome P-1", "bold", FLAG, None)
    assert lines[0][0] == a.INFO and "not recorded" in lines[0][2]
    assert doc
