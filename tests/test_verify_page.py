"""The in-browser verifier agrees with ``ulysses verify --bundle`` line for line.

``src/ulysses/service/static/verify/verify-core.js`` is a second implementation of ``verify.verify_bundle``. These
tests run it under Node (``tests/js/verify_runner.cjs``) on every committed ``data/verify-*.json``, pinned and
unpinned, with both signature engines (WebCrypto Ed25519 and the page's own Ed25519 code), on tampered copies that
must fail, and on bundles from the test double of Flagsmith that reach amendments, expiry, signed autonomy and three
arms. Every line, the summary and the exit status must be the Python verifier's. The only lines compared on status
and name alone are the ones that quote a parser's own error message (a contract that does not parse, a bundle the
verifier could not read): the two parsers word those differently.
"""

from __future__ import annotations

import copy
import json
import re
import shutil
import subprocess
from pathlib import Path
from statistics import NormalDist

import pytest
from fastapi.testclient import TestClient

from ulysses import contract as ct
from ulysses import verify as vf
from ulysses import verify_page as vp

from .conftest import sign_as, tap

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "tests" / "js" / "verify_runner.cjs"
BUNDLES = sorted((ROOT / "data").glob("verify-*.json"))  # passkey-signed ones included
NODE = shutil.which("node")
PHI = NormalDist().cdf

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")


def _run_js(jobs: list[dict], tmp_path: Path) -> list[dict]:
    f = tmp_path / "jobs.json"
    f.write_text(json.dumps(jobs), encoding="utf-8")
    out = subprocess.run([NODE, str(RUNNER), "--jobs", str(f)], capture_output=True, text=True, encoding="utf-8",
                         timeout=600)
    assert out.returncode == 0, out.stderr
    return [json.loads(ln) for ln in out.stdout.splitlines()]


_PARSER_WORDED = re.compile(r"^(FAIL  bundle format: the verifier could not read|FAIL  contract \d+ hash: the contract "
                            r"text does not parse)")


def _norm(line: str) -> str:
    return line.split(": ", 1)[0] + ": <parser message>" if _PARSER_WORDED.match(line) else line


def _python(text: str, job: dict) -> dict:
    checks = vf.verify_bundle(json.loads(text), trusted_keys=job.get("trustedKeys") or None,
                              expect_hash=job.get("expectHash"))
    summary, code = vf.summary(checks)
    return {"lines": [c.line() for c in checks], "summary": summary, "code": code}


def _agree(jobs: list[dict], tmp_path: Path) -> list[dict]:
    results = _run_js(jobs, tmp_path)
    assert len(results) == len(jobs)
    for job, js in zip(jobs, results):
        py = _python(job["text"], job)
        label = job.get("label", "?")
        assert [_norm(x) for x in js["lines"]] == [_norm(x) for x in py["lines"]], label
        assert (js["summary"], js["code"]) == (py["summary"], py["code"]), label
    return results


# ---- the committed bundles ------------------------------------------------------------------------------------


def test_every_committed_bundle_gives_the_python_lines_with_both_signature_engines(tmp_path):
    assert len(BUNDLES) >= 10
    jobs = []
    for p in BUNDLES:
        text = p.read_text(encoding="utf-8")
        b = json.loads(text)
        first = b["contracts"][0]["hash"]
        keys = dict(b["public_keys"])
        for engine in ("webcrypto", "pure"):
            jobs.append({"label": f"{p.name} {engine}", "text": text, "engine": engine})
        jobs += [
            {"label": f"{p.name} pinned", "text": text, "engine": "pure", "expectHash": first},
            {"label": f"{p.name} wrong pin", "text": text, "expectHash": "sha256:" + "0" * 64},
            {"label": f"{p.name} trusted", "text": text, "trustedKeys": keys},
            {"label": f"{p.name} one wrong key", "text": text,
             "trustedKeys": {**keys, "maya": keys["sam"]}},
            {"label": f"{p.name} unknown signer", "text": text, "trustedKeys": {"mallory": keys["sam"]}},
        ]
    results = _agree(jobs, tmp_path)
    assert {r["engine"] for r in results} == {"webcrypto", "pure"}
    by_label = {j["label"]: r for j, r in zip(jobs, results)}
    for p in BUNDLES:
        assert by_label[f"{p.name} pure"]["code"] == 2  # unpinned, as the CLI says
        assert by_label[f"{p.name} wrong pin"]["code"] == 1
    assert by_label["verify-tempted-cta.json trusted"]["summary"].startswith("VERIFIED")


def _tampers(b: dict) -> dict[str, dict]:
    """Copies of bundle ``b``, each with one edit the verifier must catch (or must see through)."""
    out: dict[str, dict] = {}

    def edit(name, fn):
        x = copy.deepcopy(b)
        fn(x)
        out[name] = x

    fired = next(i for i, lk in enumerate(b["looks"]) if lk["recorded"].get("outcome") in
                 ("win", "loss", "horizon", "guardrail_breach", "expired"))
    held = next((i for i, lk in enumerate(b["looks"]) if lk["recorded"].get("outcome") == "hold"), None)

    def set_chance(x, i, v, recorded=True):
        for m in x["looks"][i]["flagsmith"]["metrics"].values():
            if m.get("chance_to_win") is not None and not m.get("direction") == "down":
                m["chance_to_win"] = v
        if recorded:
            x["looks"][i]["recorded"]["chance_to_win"] = v

    edit("contract text", lambda x: x["contracts"][0].update(toml=x["contracts"][0]["toml"].replace(
        "hypothesis = \"", "hypothesis = \"Edited. ")))

    def rehash(x):
        t = x["contracts"][0]["toml"].replace("hypothesis = \"", "hypothesis = \"Edited. ")
        x["contracts"][0].update(toml=t, hash=ct.from_toml(t).hash)
    edit("contract text and hash", rehash)
    edit("comments and spacing only", lambda x: x["contracts"][0].update(
        toml="# a comment\n" + x["contracts"][0]["toml"].replace("looks = ", "looks   =   ")))
    edit("planned row removed", lambda x: x["contracts"][0].update(
        toml=x["contracts"][0]["toml"].replace("[[boundary.planned]]\nlook = 1\n", "[[boundary.plannedx]]\nlook = 1\n")))
    edit("boundary table edited", lambda x: x["contracts"][0].update(
        toml=re.sub(r"z = (\d)\.(\d+)", lambda m: f"z = {m.group(1)}.{m.group(2)[:-1]}9", x["contracts"][0]["toml"], 1)))
    edit("owner signature swapped", lambda x: x["contracts"][0]["signatures"][0].update(
        signature=x["outcomes"][0]["confirm_signature"]))
    edit("signature not base64", lambda x: x["contracts"][0]["signatures"][0].update(signature="not base64!"))
    edit("signature too short", lambda x: x["contracts"][0]["signatures"][0].update(signature="AAAA"))
    edit("signed by someone else", lambda x: x["contracts"][0]["signatures"][0].update(signer="mallory"))
    edit("confirmation swapped", lambda x: x["outcomes"][0].update(
        confirm_signature=x["contracts"][0]["signatures"][0]["signature"]))
    edit("confirmed by sam", lambda x: x["outcomes"][0].update(confirm_signer="sam"))
    edit("fired look rewritten both copies", lambda x: set_chance(x, fired, 0.5))
    edit("fired look rewritten, reading only", lambda x: set_chance(x, fired, 0.5, recorded=False))
    edit("look number edited", lambda x: x["looks"][fired]["recorded"].update(
        look_number=(x["looks"][fired]["recorded"].get("look_number") or 0) + 1))
    edit("identities edited", lambda x: x["looks"][fired]["flagsmith"].update(
        identities={k: v + 1 for k, v in x["looks"][fired]["flagsmith"]["identities"].items()}))
    if held is not None:
        edit("held look rewritten to win", lambda x: (set_chance(x, held, 0.9999999),
                                                      x["looks"][held]["recorded"].update(outcome="win")))
        edit("consistent rewrite of a held look", lambda x: set_chance(x, held, 0.5))
    edit("look dropped", lambda x: x["looks"].pop(0))
    edit("outcome dropped", lambda x: x.update(outcomes=[]))
    edit("outcome points at another look", lambda x: x["outcomes"][0].update(look_id=x["looks"][0]["id"]))
    edit("action not the signed one", lambda x: x["outcomes"][0].update(
        action="ship_treatment" if x["outcomes"][0]["action"] == "keep_control" else "keep_control"))
    edit("serving another variation", lambda x: x["outcomes"][0]["result"].update(serving="someone_else"))
    edit("state confirmed", lambda x: x["outcomes"][0].update(state="confirmed"))
    edit("autonomy claimed", lambda x: x["outcomes"][0].update(authorised_by="signed_autonomy"))
    edit("registry key differs", lambda x: x["public_keys"].update(maya=x["public_keys"]["sam"]))
    edit("deviation", lambda x: x["deviations"].append({"kind": "edit", "log": "rollout changed by hand"}))
    edit("time-named key", lambda x: x["traffic"].update(created_at="later") if x.get("traffic") else
         x.update(traffic={"created_at": "later"}))
    edit("epoch-like number", lambda x: x.update(traffic={"kind": "synthetic", "n": 1_700_000_000}))
    edit("seq repeated", lambda x: x["looks"][1].update(seq=x["looks"][0]["seq"]))
    edit("recorded not an object", lambda x: x["looks"][0].update(recorded="bad"))
    edit("contracts not a list", lambda x: x.update(contracts={"not": "a list"}))
    edit("version 2", lambda x: x.update(ulysses_bundle=2))
    edit("no experiment", lambda x: x.update(experiment=None))
    edit("chance as text", lambda x: x["looks"][fired]["flagsmith"]["metrics"][next(iter(
        x["looks"][fired]["flagsmith"]["metrics"]))].update(chance_to_win="high"))
    edit("chance out of range", lambda x: set_chance(x, fired, 1.5))
    if b.get("flagsmith_final"):
        edit("hypothesis names another hash", lambda x: x["flagsmith_final"].update(
            hypothesis=x["flagsmith_final"]["hypothesis"].replace(x["contracts"][0]["hash"], "sha256:" + "1" * 64)))
        edit("hypothesis deviation line", lambda x: x["flagsmith_final"].update(
            hypothesis=x["flagsmith_final"]["hypothesis"] + "\n[Ulysses] Deviation: rollout edited by hand"))
        edit("Flagsmith serves another", lambda x: x["flagsmith_final"].update(
            rollout_decision="variant" if x["flagsmith_final"]["rollout_decision"] == "control" else "control"))
        edit("Flagsmith still running", lambda x: x["flagsmith_final"].update(status="running"))
        edit("no Flagsmith state", lambda x: (x.update(flagsmith_final=None),
                                             x.update(flagsmith_final_missing="instance removed")))
    return out


@pytest.mark.parametrize("name", ["verify-tempted-cta.json", "verify-judge-demo-cta.json", "verify-autonomy-aa.json",
                                  "verify-llm-cheat-cta.json"])
def test_tampered_copies_fail_the_same_way_in_both_verifiers(name, tmp_path):
    b = json.loads((ROOT / "data" / name).read_text(encoding="utf-8"))
    tampers = _tampers(b)
    jobs = [{"label": f"{name}: {k}", "text": json.dumps(v), "expectHash": b["contracts"][0]["hash"]}
            for k, v in tampers.items()]
    results = _agree(jobs, tmp_path)
    codes = {j["label"].split(": ", 1)[1]: r["code"] for j, r in zip(jobs, results)}
    # Edits that change nothing the checks rest on, or that an earlier-form tap cannot see (docs/VERIFY.md).
    not_failures = {"comments and spacing only", "no Flagsmith state", "state confirmed", "autonomy claimed",
                    "identities edited",
                    "chance as text"}  # the first metric may be an alias (name and name@arm) the rule does not read
    if b["outcomes"][0].get("authorised_by") == "signed_autonomy":  # no tap to swap
        # ...and so nothing covers the looks' numbers: a consistent rewrite or a dropped look does not show
        not_failures |= {"confirmation swapped", "confirmed by sam", "consistent rewrite of a held look", "look dropped"}
    if b.get("flagsmith_final") and b["flagsmith_final"].get("rollout_variant") is None:
        not_failures |= {"Flagsmith serves another"}  # variant with no option id reads as control's null option
    if name == "verify-judge-demo-cta.json":  # the earlier form of the tap: a consistent rewrite does not show
        not_failures |= {"consistent rewrite of a held look", "look dropped"}
    for k, code in codes.items():
        if k not in not_failures:
            assert code == 1, (name, k, code)
    assert codes["comments and spacing only"] in (0, 2)  # formatting does not change the hash


def test_float_and_integer_spellings_follow_python(tmp_path):
    """1.0 and 1 hash differently in Python's canonical JSON; the browser reads the bundle's own spelling."""
    text = (ROOT / "data" / "verify-tempted-cta.json").read_text(encoding="utf-8")
    jobs = [
        {"label": "seq as float", "text": text.replace('"seq": 1\n', '"seq": 1.0\n', 1)},
        {"label": "identities as float", "text": re.sub(r'"control": (\d+)', r'"control": \1.0', text, count=1)},
        {"label": "alpha written as 0.050", "text": text.replace("alpha = 0.05\\n", "alpha = 0.050\\n", 1)},
        {"label": "looks written as a float", "text": text.replace("looks = 30\\n", "looks = 30.0\\n", 1)},
        {"label": "recorded fraction with a trailing zero",
         "text": re.sub(r'"fraction": 0\.(\d+)', r'"fraction": 0.\g<1>0', text, count=1)},
    ]
    assert all(j["text"] != text for j in jobs)
    _agree(jobs, tmp_path)


# ---- bundles from the test double of Flagsmith -------------------------------------------------------------


def _won_bundle(world, keys, clock):
    from .test_verify import _won

    svc, fs, store = world
    _won(svc, fs, keys, clock)
    return vf.export_bundle(store, "env-key", 1, flagsmith=vf.flagsmith_state(fs, "env-key", 1))


def _amended_bundle(world, keys, clock):
    from .conftest import make_contract
    from ulysses import signing

    svc, fs, store = world
    h = svc.submit(make_contract(keys, n=1000, looks=10))["hash"]
    sign_as(svc, keys, h)
    svc.start_under_contract(h)
    fs.set_results(1, 300, 305, 0.97, guardrails={"refunds": 0.4})
    svc.look(h)
    h2 = svc.amend(h, {}, reason="legal requires the new button now", action_now="ship_treatment")["hash"]
    sign_as(svc, keys, h2, "maya", "owner")
    sign_as(svc, keys, h2, "sam", "second_signer")
    p = store.proposals_for(h2)[0]
    svc.confirm(p["id"], "maya", keys["maya"].sign(signing.confirm_message(h2, p["id"], "ship_treatment")))
    return vf.export_bundle(store, "env-key", 1, flagsmith=vf.flagsmith_state(fs, "env-key", 1))


def _expired(world, keys, clock):
    from .test_expiry import _expired_bundle

    return _expired_bundle(world, keys, clock)[1]


def _autonomous(world, keys, clock):
    from .test_autonomy import _bundle

    return _bundle(world, keys)[1]


def _three_arm(world, keys, clock):
    from .test_multiarm_srm import ARMS

    svc, fs, store = world
    fs.add_experiment(2, treatment=ARMS[0], more_treatments=tuple(ARMS[1:]))
    out = svc.draft_for_experiment(environment="env-key", experiment_id=2, owner="maya", second_signer="sam",
                                   min_relative_lift=0.5, baseline_rate=0.2, looks=4)
    h = out["hash"]
    sign_as(svc, keys, h)
    svc.start_under_contract(h)
    n = svc.contract(h).horizon.identities_per_arm
    half = n // 2 + 1
    clock.advance(301)
    fs.set_arm_results(2, {"control": half, **{a: half for a in ARMS}}, {ARMS[0]: 0.6, ARMS[1]: PHI(8.0), ARMS[2]: 0.3})
    look = svc.look(h)
    svc.confirm(look["proposal"]["id"], "maya", tap(svc, keys, look["proposal"]))
    return vf.export_bundle(store, "env-key", 2, flagsmith=vf.flagsmith_state(fs, "env-key", 2))


@pytest.mark.parametrize("make", [_won_bundle, _amended_bundle, _expired, _autonomous, _three_arm],
                         ids=["won", "amended", "expired", "autonomy", "three-arm"])
def test_service_bundles_agree(make, world, keys, clock, tmp_path):
    b = make(world, keys, clock)
    text = vf.dumps(b)
    trusted = {"maya": keys["maya"].public, "sam": keys["sam"].public}
    jobs = [{"label": "plain", "text": text}, {"label": "trusted", "text": text, "trustedKeys": trusted},
            {"label": "pinned", "text": text, "expectHash": b["contracts"][-1]["hash"], "engine": "pure"}]
    if len(b["looks"]) > 1:
        x = copy.deepcopy(b)
        x["looks"].pop(0)
        jobs.append({"label": "look dropped", "text": vf.dumps(x), "trustedKeys": trusted})
    _agree(jobs, tmp_path)


# ---- the page and the badge --------------------------------------------------------------------------------


def test_badge_is_the_same_svg_in_python_and_in_the_browser(tmp_path):
    jobs = [{"label": p.name, "text": p.read_text(encoding="utf-8")} for p in BUNDLES]
    for job, js in zip(jobs, _run_js(jobs, tmp_path)):
        assert js["badge"] == vp.badge_svg(vp.badge_fields(json.loads(job["text"]))), job["label"]
    svg = vp.badge_svg(vp.badge_fields(json.loads(BUNDLES[0].read_text(encoding="utf-8"))))
    assert svg.startswith("<svg") and "bound to the mast" in svg and "<script" not in svg


def test_badge_escapes_what_it_draws():
    svg = vp.badge_svg({"contract": "sha256:" + "a" * 64, "owner": '<b onload="x">&', "outcome": "win",
                        "serving": "<i>"})
    assert "<b" not in svg and "&lt;b onload=&quot;x&quot;&gt;&amp;" in svg and "&lt;i&gt;" in svg


def test_standalone_page_embeds_the_verifier_and_the_bundles(tmp_path, capsys):
    from ulysses.cli import main

    out = tmp_path / "verify.html"
    main(["verify-page", "--out", str(out)])
    html = out.read_text(encoding="utf-8")
    assert html.startswith("<!doctype html>")
    assert "UlyssesVerify" in html and "verify-tempted-cta.json" in html
    assert not re.search(r"<script[^>]+src=|<link[^>]+href=\"http|fetch\(|XMLHttpRequest", html)  # no request
    assert re.search(r"__(SERVED|HOME|NAV|EXAMPLES|CORE|APP)__", html) is None
    assert vf.find_timestamps({"page": html}) == []
    main(["verify-page", "--out", str(out), "--no-examples"])
    assert '<script type="application/json" id="examples">[]</script>' in out.read_text(encoding="utf-8")


def test_service_serves_the_page_and_badges(world, keys, clock):
    from ulysses import capability
    from ulysses.service.app import create_app

    svc, fs, store = world
    from .test_verify import _won

    h = _won(svc, fs, keys, clock)
    client = TestClient(create_app(svc, agent_token="t" * 32))
    page = client.get("/verify")
    assert page.status_code == 200 and "UlyssesVerify" in page.text and 'data-served="1"' in page.text
    committed = json.loads(BUNDLES[0].read_text(encoding="utf-8"))["contracts"][0]["hash"]
    for cid in (committed, committed.removeprefix("sha256:")):
        r = client.get(f"/badge/{cid}.svg")
        assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
        assert committed[7:19] in r.text
    assert client.get("/badge/not-a-hash.svg").status_code == 404
    # A contract only the service holds needs the same read grant as its pages; without it, no badge.
    assert client.get(f"/badge/{h}.svg").status_code == 404
    r = client.get(f"/badge/{h}.svg", params={"cap": svc.mint_read(capability.ALL)})
    assert r.status_code == 200 and "maya" in r.text and " win " in r.text and h[7:19] in r.text


# ---- passkey (WebAuthn) signatures --------------------------------------------------------------------------


def _pk_parts(sig: str) -> dict:
    from ulysses import passkey

    return {k: passkey.unb64u(v) for k, v in json.loads(passkey.unb64u(sig[len("webauthn:"):])).items()}


def _pk_join(parts: dict) -> str:
    from ulysses import passkey

    return "webauthn:" + passkey.b64u(json.dumps({k: passkey.b64u(v) for k, v in parts.items()},
                                                 separators=(",", ":")).encode())


def _flip(b: bytes, i: int) -> bytes:
    return b[:i] + bytes([b[i] ^ 0x01]) + b[i + 1:]


def _client(parts: dict, **change) -> dict:
    cd = json.loads(parts["clientDataJSON"])
    cd.update(change)
    return {**parts, "clientDataJSON": json.dumps(cd, separators=(",", ":")).encode()}


def _passkey_tampers(sig: str) -> dict[str, str]:
    """Edits of one passkey signature string, each of which must fail with the same line in both verifiers."""
    from ulysses import passkey

    p = _pk_parts(sig)
    a, s = p["authenticatorData"], p["signature"]
    cd = json.loads(p["clientDataJSON"])
    origin = cd["origin"].encode()

    def auth(x):
        return _pk_join({**p, "authenticatorData": x})

    return {
        "signature byte flipped": _pk_join({**p, "signature": _flip(s, len(s) - 3)}),
        "signature DER header flipped": _pk_join({**p, "signature": _flip(s, 0)}),
        "signature truncated": _pk_join({**p, "signature": s[:-1]}),
        "authenticatorData rp id hash flipped": auth(_flip(a, 0)),
        "authenticatorData UV cleared": auth(a[:32] + bytes([a[32] & ~0x04]) + a[33:]),
        "authenticatorData UP cleared": auth(a[:32] + bytes([a[32] & ~0x01]) + a[33:]),
        "authenticatorData AT set": auth(a[:32] + bytes([a[32] | 0x40]) + a[33:]),
        "authenticatorData counter flipped": auth(_flip(a, 36)),
        "authenticatorData trailing byte": auth(a + b"\x00"),
        "authenticatorData short": auth(a[:36]),
        "authenticatorData extension junk": auth(a[:32] + bytes([a[32] | 0x80]) + a[33:] + b"\xff"),
        "clientDataJSON origin": _pk_join(_client(p, origin="https://phish.example")),
        "clientDataJSON origin byte flipped": _pk_join(
            {**p, "clientDataJSON": p["clientDataJSON"].replace(origin, _flip(origin, len(origin) - 1))}),
        "clientDataJSON challenge": _pk_join(
            _client(p, challenge=passkey.b64u(_flip(passkey.unb64u(cd["challenge"]), 5)))),
        "clientDataJSON challenge not base64url": _pk_join(_client(p, challenge="no+pad=")),
        "clientDataJSON type create": _pk_join(_client(p, type="webauthn.create")),
        "clientDataJSON cross origin": _pk_join(_client(p, crossOrigin=True)),
        "clientDataJSON not JSON": _pk_join({**p, "clientDataJSON": b"{not json"}),
        "clientDataJSON a list": _pk_join({**p, "clientDataJSON": b"[1]"}),
        "body not JSON": "webauthn:" + passkey.b64u(b"nope"),
        "body missing a field": "webauthn:" + passkey.b64u(json.dumps(
            {"authenticatorData": passkey.b64u(a), "signature": passkey.b64u(s)}).encode()),
        "body field not base64url": "webauthn:" + passkey.b64u(json.dumps(
            {"authenticatorData": "a+b", "clientDataJSON": passkey.b64u(p["clientDataJSON"]),
             "signature": passkey.b64u(s)}).encode()),
        "not base64url": "webauthn:***",
        "one char too many": sig + "A",
        "an Ed25519 signature instead": "A" * 86 + "==",
    }


def test_passkey_tampers_fail_the_same_way_in_both_verifiers(tmp_path):
    name = "verify-real-owner-cta.json"
    b = json.loads((ROOT / "data" / name).read_text(encoding="utf-8"))
    assert b["contracts"][0]["signatures"][0]["signature"].startswith("webauthn:")
    jobs = []
    for where in ("contract signature", "confirmation tap"):
        sig = (b["contracts"][0]["signatures"][0]["signature"] if where == "contract signature"
               else b["outcomes"][0]["confirm_signature"])
        for k, bad in _passkey_tampers(sig).items():
            x = copy.deepcopy(b)
            if where == "contract signature":
                x["contracts"][0]["signatures"][0]["signature"] = bad
            else:
                x["outcomes"][0]["confirm_signature"] = bad
            for engine in ("webcrypto", "pure"):
                jobs.append({"label": f"{where}: {k} {engine}", "text": json.dumps(x), "engine": engine,
                             "expectHash": b["contracts"][0]["hash"]})
    # The two assertions swapped: each is a valid assertion, over the other text.
    x = copy.deepcopy(b)
    s0, s1 = x["contracts"][0]["signatures"][0]["signature"], x["outcomes"][0]["confirm_signature"]
    x["contracts"][0]["signatures"][0]["signature"], x["outcomes"][0]["confirm_signature"] = s1, s0
    jobs += [{"label": f"swapped {e}", "text": json.dumps(x), "engine": e} for e in ("webcrypto", "pure")]
    # The registry lists another key for the passkey's owner.
    x = copy.deepcopy(b)
    x["public_keys"]["maya"] = x["public_keys"]["sam"]
    jobs.append({"label": "registry key edited", "text": json.dumps(x)})
    results = _agree(jobs, tmp_path)
    for j, r in zip(jobs, results):
        assert r["code"] == 1, (j["label"], r["summary"])


def _pk_service_bundle(alg, clock):
    from ulysses.core import Settings, Ulysses
    from ulysses.flagsmith.fake import FakeFlagsmith
    from ulysses.signing import Keypair
    from ulysses.store import Store

    from .passkey_soft import SoftAuthenticator
    from .test_passkey import ORIGIN, _run_to_win

    keys = {"maya": SoftAuthenticator(ORIGIN, alg=alg), "sam": Keypair.generate()}
    fs = FakeFlagsmith(clock=clock)
    fs.add_experiment(1)
    store = Store(":memory:")
    svc = Ulysses(store, fs, Settings(public_url="http://test", refresh_wait_seconds=0, poll_seconds=0),
                  clock=clock, sleep=lambda s: clock.advance(s))
    svc.register_signer("maya", keys["maya"].key)
    svc.register_signer("sam", keys["sam"].public)
    h, p = _run_to_win(svc, fs, keys, clock)
    svc.confirm(p["id"], "maya", keys["maya"].sign(svc.proposal_card(p["id"])["confirm_message"].encode()))
    return h, keys, vf.export_bundle(store, "env-key", 1, flagsmith=vf.flagsmith_state(fs, "env-key", 1),
                                     traffic={"kind": "fixture", "detail": "test double of Flagsmith"})


@pytest.mark.parametrize("alg", [-7, -8, -257], ids=["ES256", "EdDSA", "RS256"])
def test_passkey_service_bundles_agree_for_every_algorithm(alg, clock, tmp_path):
    from ulysses import passkey

    h, keys, b = _pk_service_bundle(alg, clock)
    replay = copy.deepcopy(b)  # a valid assertion over the tap text whose counter does not rise
    cd = json.loads(_pk_parts(replay["outcomes"][0]["confirm_signature"])["clientDataJSON"])
    replay["outcomes"][0]["confirm_signature"] = keys["maya"].sign(
        b"", challenge=passkey.unb64u(cd["challenge"]), counter=1)
    flipped = copy.deepcopy(b)
    flipped["outcomes"][0]["confirm_signature"] = _passkey_tampers(
        flipped["outcomes"][0]["confirm_signature"])["signature byte flipped"]
    jobs = []
    for engine in ("webcrypto", "pure"):
        jobs += [{"label": f"plain {engine}", "text": vf.dumps(b), "engine": engine, "expectHash": h},
                 {"label": f"replayed counter {engine}", "text": vf.dumps(replay), "engine": engine,
                  "expectHash": h},
                 {"label": f"signature flipped {engine}", "text": vf.dumps(flipped), "engine": engine,
                  "expectHash": h}]
    assert [r["code"] for r in _agree(jobs, tmp_path)] == [0, 1, 1, 0, 1, 1]
