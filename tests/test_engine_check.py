"""The engine check in `ulysses verify --bundle`: recorded identities re-derived with flagsmith-flag-engine."""

from __future__ import annotations

import json

import pytest

from ulysses import assignment as a
from ulysses import verify as vf
from ulysses.cli import main
from ulysses.core import Settings, Ulysses
from ulysses.flagsmith.fake import FakeFlagsmith
from ulysses.store import Store

from .test_assignment import FLAG, _by_hand, _doc
from .test_verify import _won

NAME = "identity assignment"


def _section(n: int = 30) -> dict:
    rows = [{"identity": f"visitor-{i}", "served": _by_hand(f"visitor-{i}", 50.0)} for i in range(n)]
    return {"environment_document": a.prune_document(_doc(), FLAG), "flag": FLAG, "source": "fixture",
            "identities_recorded": n, "exposures": rows, "recorded_with": a.engine_label()}


@pytest.fixture
def plain(world, keys, clock):
    svc, fs, store = world
    h = _won(svc, fs, keys, clock)
    return h, store, fs


def _line(checks):
    got = [c for c in checks if c.name == NAME]
    assert len(got) == 1, [c.line() for c in checks]
    return got[0]


def test_bundle_without_exposures_prints_exactly_what_it_did_before(plain):
    h, store, fs = plain
    bundle = vf.export_bundle(store, "env-key", 1, flagsmith=vf.flagsmith_state(fs, "env-key", 1))
    assert "assignments" not in bundle
    for kw in ({"expect_hash": h}, {}):
        on = vf.verify_bundle(bundle, engine_check=True, **kw)
        assert [c.line() for c in on] == [c.line() for c in vf.verify_bundle(bundle, **kw)]
        assert not [c for c in on if c.name == NAME]
    assert vf.summary(vf.verify_bundle(bundle, expect_hash=h, engine_check=True))[1] == 0


def test_empty_assignments_section_is_info_not_a_pass(plain):
    h, store, fs = plain
    bundle = vf.export_bundle(store, "env-key", 1, flagsmith=vf.flagsmith_state(fs, "env-key", 1))
    bundle["assignments"] = {"exposures": []}
    checks = vf.verify_bundle(bundle, expect_hash=h, engine_check=True)
    line = _line(checks)
    assert line.status == a.INFO and "not recorded in this bundle" in line.reason
    assert vf.summary(checks)[1] == 0  # INFO does not change VERIFIED


def test_recorded_exposures_pass_and_a_tampered_arm_fails(plain):
    h, store, fs = plain
    bundle = vf.export_bundle(store, "env-key", 1, flagsmith=vf.flagsmith_state(fs, "env-key", 1),
                              assignments=_section())
    assert bundle["assignments"]["exposures"]
    assert vf.find_timestamps(bundle) == []
    bundle = json.loads(vf.dumps(bundle))
    checks = vf.verify_bundle(bundle, expect_hash=h, engine_check=True)
    line = _line(checks)
    assert line.status == "PASS" and line.reason.startswith("30 of 30 identities match Flagsmith's own engine (")
    assert "flagsmith-flag-engine 11.1.2" in line.reason
    assert vf.summary(checks)[1] == 0
    row = bundle["assignments"]["exposures"][7]
    row["served"] = "control" if row["served"] == "bold" else "bold"
    checks = vf.verify_bundle(bundle, expect_hash=h, engine_check=True)
    line = _line(checks)
    assert line.status == "FAIL" and "29 of 30" in line.reason and "visitor-7" in line.reason
    assert vf.summary(checks)[1] == 1


def test_cli_export_attaches_the_exposure_log_next_to_the_store(tmp_path, keys, clock, capsys, monkeypatch):
    db = tmp_path / "svc.db"
    fs = FakeFlagsmith(clock=clock)
    fs.add_experiment(1)
    store = Store(db)
    svc = Ulysses(store, fs, Settings(public_url="http://test", refresh_wait_seconds=0, poll_seconds=0),
                  clock=clock, sleep=lambda s: clock.advance(s))
    svc.register_signer("maya", keys["maya"].public)
    svc.register_signer("sam", keys["sam"].public)
    _won(svc, fs, keys, clock)
    monkeypatch.chdir(tmp_path)
    plain = tmp_path / "plain.json"
    main(["export-bundle", "1", "--db", str(db), "--out", str(plain), "--no-flagsmith", "test double"])
    assert "assignments" not in json.loads(plain.read_text(encoding="utf-8"))
    log = a.ExposureLog(a.exposure_log_path(db, "env-key", 1))
    log.document(_doc(), FLAG, "fixture")
    for i in range(20):
        log.served(f"visitor-{i}", _by_hand(f"visitor-{i}", 50.0))
    out = tmp_path / "bundle.json"
    main(["export-bundle", "1", "--db", str(db), "--out", str(out), "--no-flagsmith", "test double",
          "--max-identities", "10"])
    b = json.loads(out.read_text(encoding="utf-8"))
    assert len(b["assignments"]["exposures"]) == 10 and b["assignments"]["identities_recorded"] == 20
    capsys.readouterr()
    with pytest.raises(SystemExit):
        main(["verify", "--bundle", str(out)])
    text = capsys.readouterr().out
    assert "PASS  identity assignment: 10 of 10 identities match Flagsmith's own engine" in text
    assert "evenly spaced 10 of the 20" in text


def test_log_with_two_documents_checks_each_identity_against_its_own(tmp_path):
    log = a.ExposureLog(tmp_path / "x.jsonl")
    log.document(_doc(weight=50.0), FLAG, "fixture")
    log.served("v1", _by_hand("v1", 50.0))
    log.document(_doc(completed_with="bold"), FLAG, "fixture")  # completed: everyone gets bold
    log.served("v2", "bold")
    sec = a.load_exposures(tmp_path / "x.jsonl")
    assert len(sec["environment_documents"]) == 2 and [r["document"] for r in sec["exposures"]] == [0, 1]
    lines = []
    a.check_exposures(sec, None, lambda *t: lines.append(t))
    assert lines[0][0] == "PASS" and "2 recorded environment documents" in lines[0][2]


class _Sdk:
    """The parts of flagsmith.Flagsmith the recorder touches."""

    environment_url = "http://fs/api/v1/environment-document/"
    offline_mode = False

    def __init__(self, doc):
        self.doc = doc

    def _get_json_response(self, url, method, body=None):
        return self.doc

    def update_environment(self):
        self._get_json_response(self.environment_url, "GET")


def test_sdk_recorder_writes_the_document_the_sdk_fetched_once(tmp_path):
    sdk = _Sdk(_doc())
    rec = a.SdkExposureRecorder(sdk, FLAG, a.ExposureLog(tmp_path / "e.jsonl"), "fixture")
    for i in range(5):
        rec.served(f"v{i}", _by_hand(f"v{i}", 50.0))
    lines = (tmp_path / "e.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 6 and "environment_document" in json.loads(lines[0])
    assert "secret" not in lines[0] and "updated_at" not in lines[0]
    out = []
    a.check_exposures(a.load_exposures(tmp_path / "e.jsonl"), None, lambda *t: out.append(t))
    assert out[0][0] == "PASS"
