"""The live run with a real owner (docs/REAL-OWNER.md): a person enrolled a passkey with Windows Hello, signed
the contract and tapped the ship in their own browser. No stand-in. The replay must reproduce every event, and
both of the owner's signatures must be passkey (webauthn:) signatures."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from ulysses.replay import Replayer, load_trace

ROOT = Path(__file__).resolve().parents[1]
TRACE = ROOT / "data" / "replay-real-owner.jsonl"
DATE_OR_TIME = re.compile(r"\d{4}-\d{2}-\d{2}|\d{1,2}:\d{2}(:\d{2})?\b")


@pytest.mark.skipif(not TRACE.exists(), reason="the real-owner recording is not shipped")
def test_real_owner_trace_replays_with_passkey_signatures(tmp_path):
    header, events = load_trace(TRACE)
    for line in TRACE.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        free = {k: v for k, v in row.items() if k not in ("signature", "public_key", "canonical", "hash")}
        assert not DATE_OR_TIME.search(json.dumps(free)), free
    owner = next(e for e in events if e["event"] == "signer" and e["name"] == "maya")
    assert owner["public_key"].startswith("webauthn:")
    sigs = [e for e in events if e["event"] == "signature" and e.get("role", "owner") == "owner"]
    taps = [e for e in events if e["event"] == "confirm"]
    assert sigs and taps
    assert all(e["signature"].startswith("webauthn:") for e in sigs + taps)
    r = Replayer(header, events, tmp_path / "replay", public_url="http://127.0.0.1:1", speed=10.0,
                 base=10**9)
    steps = list(r.steps())
    assert r.mismatches == [], [s.text for s in r.mismatches]
    assert len([s for s in steps if s.kind == "look"]) == header["counts"]["look"]
    assert [s.kind for s in steps].count("confirm") == 1
    assert len(r.fs.served) == 1
