"""Passkeys (WebAuthn) as signer keys: the assertion's challenge is SHA-256 of exactly the text an Ed25519 key
signs, so a signature means the same thing; checked by the service and offline by `ulysses verify`.

Assertions come from a software authenticator (tests/passkey_soft.py); nothing here needs a browser.
"""

from __future__ import annotations

import copy
import hashlib
import json
from statistics import NormalDist

import pytest

from ulysses import passkey, signing
from ulysses import verify as vf
from ulysses.core import Refused, Settings, Ulysses
from ulysses.flagsmith.fake import FakeFlagsmith
from ulysses.signing import Keypair, SignatureError
from ulysses.store import Store

from .conftest import make_contract
from .passkey_soft import SoftAuthenticator

PHI = NormalDist().cdf
ORIGIN = "http://localhost:8000"
MSG = signing.contract_message("sha256:" + "ab" * 32, "owner")


# ---- the verifier on its own --------------------------------------------------------------------


@pytest.mark.parametrize("alg", [passkey.ALG_ES256, passkey.ALG_EDDSA, passkey.ALG_RS256])
def test_assertion_over_the_canonical_text_verifies(alg):
    a = SoftAuthenticator(ORIGIN, alg=alg)
    sig = a.sign(MSG)
    signing.verify(a.key, MSG, sig)
    assert signing.is_valid(a.key, MSG, sig)
    assert signing.decode_public(a.key).alg == alg


def test_challenge_is_sha256_of_exactly_the_signed_text():
    a = SoftAuthenticator(ORIGIN)
    sig = a.sign(MSG)
    cd = json.loads(passkey.decode_signature(sig).client_data_json)
    assert passkey.unb64u(cd["challenge"]) == hashlib.sha256(MSG).digest()
    # The same assertion does not verify for any other message: not another role, not one more byte.
    assert not signing.is_valid(a.key, signing.contract_message("sha256:" + "ab" * 32, "second_signer"), sig)
    assert not signing.is_valid(a.key, MSG + b" ", sig)


def test_tampered_challenge_is_refused():
    a = SoftAuthenticator(ORIGIN)
    other = signing.confirm_message("sha256:" + "ab" * 32, "L1", "ship_treatment")
    with pytest.raises(SignatureError, match="different challenge"):
        signing.verify(a.key, MSG, a.sign(MSG, challenge=passkey.challenge_for(other)))
    # Signing the raw text instead of its hash is refused too.
    with pytest.raises(SignatureError, match="different challenge"):
        signing.verify(a.key, MSG, a.sign(MSG, challenge=MSG))


def test_wrong_origin_is_refused():
    a = SoftAuthenticator(ORIGIN)
    with pytest.raises(SignatureError, match="origin"):
        signing.verify(a.key, MSG, a.sign(MSG, origin="http://localhost:9999"))
    with pytest.raises(SignatureError, match="origin"):
        signing.verify(a.key, MSG, a.sign(MSG, origin="https://evil.example"))


def test_wrong_rp_id_type_flags_and_cross_origin_are_refused():
    a = SoftAuthenticator(ORIGIN)
    with pytest.raises(SignatureError, match="relying party"):
        signing.verify(a.key, MSG, a.sign(MSG, rp_id="evil.example"))
    with pytest.raises(SignatureError, match="type"):
        signing.verify(a.key, MSG, a.sign(MSG, kind="webauthn.create"))
    with pytest.raises(SignatureError, match="UV"):
        signing.verify(a.key, MSG, a.sign(MSG, flags=passkey.FLAG_UP))
    with pytest.raises(SignatureError, match="UP"):
        signing.verify(a.key, MSG, a.sign(MSG, flags=passkey.FLAG_UV))
    with pytest.raises(SignatureError, match="cross-origin"):
        signing.verify(a.key, MSG, a.sign(MSG, cross_origin=True))


def test_tampered_assertion_parts_are_refused():
    a = SoftAuthenticator(ORIGIN)
    sig = a.sign(MSG)
    obj = json.loads(passkey.unb64u(sig[len("webauthn:"):]))
    # Flip one bit of the authenticator data (the counter): the signature no longer matches.
    auth = bytearray(passkey.unb64u(obj["authenticatorData"]))
    auth[36] ^= 1
    bad = dict(obj, authenticatorData=passkey.b64u(bytes(auth)))
    enc = "webauthn:" + passkey.b64u(json.dumps(bad).encode())
    with pytest.raises(SignatureError, match="does not match"):
        signing.verify(a.key, MSG, enc)
    # Someone else's passkey signature over the same text does not verify against this key.
    b = SoftAuthenticator(ORIGIN)
    assert not signing.is_valid(a.key, MSG, b.sign(MSG))
    # An Ed25519 signature is not a passkey signature, and the reverse.
    kp = Keypair.generate()
    assert not signing.is_valid(a.key, MSG, kp.sign(MSG))
    assert not signing.is_valid(kp.public, MSG, sig)
    for junk in ("", "webauthn:", "webauthn:!!", "webauthn:" + passkey.b64u(b"{}")):
        assert not signing.is_valid(a.key, MSG, junk)


def test_key_string_has_one_canonical_form_and_is_validated():
    a = SoftAuthenticator(ORIGIN)
    k = passkey.decode_key(a.key)
    assert k.rp_id == "localhost" and k.origin == ORIGIN
    body = json.loads(passkey.unb64u(a.key[len("webauthn:"):]))
    respaced = "webauthn:" + passkey.b64u(json.dumps(body, indent=1).encode())
    with pytest.raises(SignatureError, match="canonical"):
        passkey.decode_key(respaced)
    for change in ({"origin": "http://evil.example"}, {"origin": "https://other.example"}, {"alg": -8},
                   {"rp_id": "LOCALHOST"}, {"v": 2}):
        k2 = "webauthn:" + passkey.b64u(passkey._canon(body | change))
        with pytest.raises(SignatureError):
            passkey.decode_key(k2)
    assert passkey.describe(a.key).startswith("passkey ES256 ")


def test_registration_builds_the_key_and_checks_the_ceremony():
    a = SoftAuthenticator(ORIGIN, counter=3)
    reg = passkey.verify_registration(**a.register("tok-1"), token="tok-1", origin=ORIGIN)
    assert reg.key == a.key and reg.counter == 3
    with pytest.raises(SignatureError, match="different challenge"):
        passkey.verify_registration(**a.register("tok-1"), token="tok-2", origin=ORIGIN)
    with pytest.raises(SignatureError, match="origin"):
        passkey.verify_registration(**a.register("tok-1", origin="http://localhost:1"), token="tok-1",
                                    origin=ORIGIN)
    with pytest.raises(SignatureError, match="UV"):
        passkey.verify_registration(**a.register("tok-1", flags=passkey.FLAG_UP | passkey.FLAG_AT),
                                    token="tok-1", origin=ORIGIN)
    with pytest.raises(SignatureError, match="https"):
        passkey.verify_registration(**a.register("tok-1"), token="tok-1", origin="http://example.com")


def test_cbor_round_trip_and_refusals():
    v = {1: 2, 3: -7, -1: 1, "t": "x", "b": b"\x00" * 40, "l": [1, -300, 70000, 2 ** 40], "n": None, "y": True}
    assert passkey.cbor_loads(passkey.cbor_dumps(v)) == v
    for bad in (b"", b"\x5f", b"\xa1\x01", b"\x01\x02", b"\xfb" + bytes(8), b"\xa2\x01\x01\x01\x02"):
        with pytest.raises(SignatureError):
            passkey.cbor_loads(bad)


# ---- the service, with maya on a passkey ------------------------------------------------------------


@pytest.fixture
def pk_keys():
    return {"maya": SoftAuthenticator(ORIGIN), "sam": Keypair.generate(), "mallory": Keypair.generate()}


@pytest.fixture
def pk_world(clock, pk_keys):
    fs = FakeFlagsmith(clock=clock)
    fs.add_experiment(1)
    store = Store(":memory:")
    svc = Ulysses(store, fs, Settings(public_url="http://test", refresh_wait_seconds=0, poll_seconds=0),
                  clock=clock, sleep=lambda s: clock.advance(s))
    svc.register_signer("maya", pk_keys["maya"].key)
    svc.register_signer("sam", pk_keys["sam"].public)
    return svc, fs, store


def _run_to_win(svc, fs, keys, clock):
    h = svc.submit(make_contract(keys, n=1000, looks=10))["hash"]
    sig = keys["maya"].sign(signing.contract_message(h, "owner"))
    assert svc.sign(h, "owner", "maya", sig)["state"] == "signed"
    svc.start_under_contract(h)
    fs.set_results(1, 300, 305, 0.97, guardrails={"refunds": 0.4})
    assert svc.look(h)["decision"]["outcome"] == "hold"
    clock.advance(301)
    fs.set_results(1, 400, 402, PHI(4.0), guardrails={"refunds": 0.45})
    out = svc.look(h)
    assert out["decision"]["outcome"] == "win"
    return h, out["proposal"]


def test_passkey_signs_the_contract_and_taps_the_ship(pk_world, pk_keys, clock):
    svc, fs, store = pk_world
    h, p = _run_to_win(svc, fs, pk_keys, clock)
    card = svc.proposal_card(p["id"])
    out = svc.confirm(p["id"], "maya", pk_keys["maya"].sign(card["confirm_message"].encode()))
    assert out["state"] == "executed"
    assert passkey.CounterBook(store).last(pk_keys["maya"].key) == 2


def test_service_refuses_a_replayed_counter(pk_world, pk_keys, clock):
    svc, fs, store = pk_world
    h, p = _run_to_win(svc, fs, pk_keys, clock)
    msg = svc.proposal_card(p["id"])["confirm_message"].encode()
    # An assertion over the right text whose counter is not above the contract signature's (1): refused.
    with pytest.raises(Refused, match="counter"):
        svc.confirm(p["id"], "maya", pk_keys["maya"].sign(msg, counter=1))
    assert store.proposal(p["id"])["state"] == "pending"
    assert svc.confirm(p["id"], "maya", pk_keys["maya"].sign(msg, counter=7))["state"] == "executed"


def test_service_refuses_wrong_origin_and_tampered_challenge(pk_world, pk_keys, clock):
    svc, fs, store = pk_world
    h, p = _run_to_win(svc, fs, pk_keys, clock)
    msg = svc.proposal_card(p["id"])["confirm_message"].encode()
    with pytest.raises(Refused, match="origin"):
        svc.confirm(p["id"], "maya", pk_keys["maya"].sign(msg, origin="https://phish.example"))
    # A tap signed before the evidence line was added (the earlier, shorter text) is not this card's text.
    row = store.proposal(p["id"])
    short = signing.confirm_message(row["contract_hash"], row["look_id"], row["action"])
    with pytest.raises(Refused, match="rejected"):
        svc.confirm(p["id"], "maya", pk_keys["maya"].sign(short))
    assert store.proposal(p["id"])["state"] == "pending"


def test_authenticator_without_a_counter_is_accepted(clock):
    a = SoftAuthenticator(ORIGIN, counter=None)
    store = Store(":memory:")
    book = passkey.CounterBook(store)
    for _ in range(3):
        passkey.check_counter(store, a.key, a.sign(MSG))
    assert book.last(a.key) == 0
    with pytest.raises(SignatureError):
        book.accept(a.key, 5) or book.accept(a.key, 0)


def test_enrolment_link_takes_a_passkey(pk_world):
    svc, fs, store = pk_world
    a = SoftAuthenticator(ORIGIN)
    tok = svc.enrol_token("ola")
    reg = passkey.verify_registration(**a.register(tok), token=tok, origin=ORIGIN)
    assert svc.enrol_with_token(tok, reg.key)["public_key"] == a.key
    assert store.signer("ola")["public_key"] == a.key


# ---- offline: `ulysses verify` on a bundle --------------------------------------------------------


@pytest.fixture
def pk_bundle(pk_world, pk_keys, clock):
    svc, fs, store = pk_world
    h, p = _run_to_win(svc, fs, pk_keys, clock)
    svc.confirm(p["id"], "maya", pk_keys["maya"].sign(svc.proposal_card(p["id"])["confirm_message"].encode()))
    return h, vf.export_bundle(store, "env-key", 1, flagsmith=vf.flagsmith_state(fs, "env-key", 1),
                               traffic={"kind": "fixture", "detail": "test double of Flagsmith"})


def _status(checks, name):
    return [c for c in checks if c.name == name or c.name.endswith(name)][0].status


def test_passkey_bundle_verifies_offline(pk_bundle, pk_keys):
    h, bundle = pk_bundle
    assert not vf.find_timestamps(bundle)
    checks = vf.verify_bundle(json.loads(vf.dumps(bundle)), expect_hash=h)
    assert not [c for c in checks if c.status == "FAIL"], [c.line() for c in checks if c.status == "FAIL"]
    text, code = vf.summary(checks)
    assert code == 0, text
    assert _status(checks, f"contract {h[7:19]} owner signature") == "PASS"
    assert _status(checks, "confirmation") == "PASS" and _status(checks, "evidence") == "PASS"
    counter = [c for c in checks if c.name == "passkey counter maya"]
    assert counter and counter[0].status == "PASS" and "tap" in counter[0].reason
    # The bundle carries the assertion parts the verifier re-checks.
    sig = bundle["outcomes"][0]["confirm_signature"]
    assert passkey.decode_signature(sig).authenticator_data and sig.startswith("webauthn:")


def test_passkey_bundle_with_a_replayed_counter_fails(pk_bundle, pk_keys):
    h, bundle = pk_bundle
    b = copy.deepcopy(bundle)
    o = b["outcomes"][0]
    # Re-sign the same tap text with a counter equal to the contract signature's (1): signature valid, counter not.
    old = passkey.decode_signature(o["confirm_signature"])
    cd = json.loads(old.client_data_json)
    msg_hash = passkey.unb64u(cd["challenge"])
    o["confirm_signature"] = pk_keys["maya"].sign(b"", challenge=msg_hash, counter=1)
    checks = vf.verify_bundle(b, expect_hash=h)
    assert _status(checks, "confirmation") == "PASS"
    assert [c for c in checks if c.name == "passkey counter maya"][0].status == "FAIL"
    assert vf.summary(checks)[1] == 1


def test_passkey_bundle_with_a_tampered_tap_fails(pk_bundle, pk_keys):
    h, bundle = pk_bundle
    b = copy.deepcopy(bundle)
    o = b["outcomes"][0]
    o["confirm_signature"] = pk_keys["maya"].sign(b"some other text")
    checks = vf.verify_bundle(b, expect_hash=h)
    assert _status(checks, "confirmation") == "FAIL"
    b2 = copy.deepcopy(bundle)
    obj = json.loads(passkey.unb64u(b2["outcomes"][0]["confirm_signature"][len("webauthn:"):]))
    cd = json.loads(passkey.unb64u(obj["clientDataJSON"]))
    cd["origin"] = "https://phish.example"
    obj["clientDataJSON"] = passkey.b64u(json.dumps(cd).encode())
    b2["outcomes"][0]["confirm_signature"] = "webauthn:" + passkey.b64u(json.dumps(obj).encode())
    assert _status(vf.verify_bundle(b2, expect_hash=h), "confirmation") == "FAIL"


def test_ed25519_bundles_get_no_passkey_lines(world, keys, clock):
    from .test_verify import _won

    svc, fs, store = world
    _won(svc, fs, keys, clock)
    bundle = vf.export_bundle(store, "env-key", 1, flagsmith=vf.flagsmith_state(fs, "env-key", 1))
    assert not [c for c in vf.verify_bundle(bundle) if c.name.startswith("passkey")]


# ---- over HTTP: the enrolment link and the pages ----------------------------------------------------


def test_enrol_passkey_over_http_then_sign_and_tap(pk_world, pk_keys, clock):
    from fastapi.testclient import TestClient

    from ulysses.service.app import create_app

    from .conftest import read_all

    svc, fs, store = pk_world
    client = TestClient(create_app(svc, agent_token="agent-token-0123456789abcdef"), base_url="http://localhost")
    ola = SoftAuthenticator("http://localhost")
    tok = svc.enrol_token("ola")
    page = client.get(f"/enrol/{tok}")
    assert page.status_code == 200 and "Create a passkey for ola" in page.text
    # Wrong origin in the request: refused, and the link is not spent.
    r = client.post("/human/enrol-passkey", json={"token": tok, **ola.register(tok)},
                    headers={"Origin": "http://elsewhere"})
    assert r.status_code == 400 and "origin" in r.text
    r = client.post("/human/enrol-passkey", json={"token": tok, **ola.register(tok)},
                    headers={"Origin": "http://localhost"})
    assert r.status_code == 200, r.text
    assert r.json()["public_key"] == ola.key and "ulysses_session" in r.cookies
    assert client.post("/human/enrol-passkey", json={"token": tok, **ola.register(tok)},
                       headers={"Origin": "http://localhost"}).status_code == 403  # used once

    # The sign page names the passkey, and a passkey signature over its exact text signs the contract.
    h, p = _run_to_win(svc, fs, pk_keys, clock)
    read_all(client, svc)
    page = client.get(f"/card/{p['id']}")
    assert page.status_code == 200 and "passkey ES256" in page.text and "signWithPasskey" in page.text
    msg = svc.proposal_card(p["id"])["confirm_message"]
    assert msg in page.text
    r = client.post("/human/confirm", json={"proposal_id": p["id"], "signer": "maya",
                                            "signature": pk_keys["maya"].sign(msg.encode())})
    assert r.status_code == 200 and r.json()["state"] == "executed", r.text


def test_sign_page_shows_the_passkey(pk_world, pk_keys):
    from fastapi.testclient import TestClient

    from ulysses.service.app import create_app

    from .conftest import read_all

    svc, fs, store = pk_world
    client = read_all(TestClient(create_app(svc, agent_token="agent-token-0123456789abcdef")), svc)
    h = svc.submit(make_contract(pk_keys, n=1000, looks=10))["hash"]
    page = client.get(f"/sign/{h}")
    assert page.status_code == 200
    assert passkey.describe(pk_keys["maya"].key) in page.text
    assert signing.contract_message(h, "owner").decode() in page.text
    r = client.post("/human/sign", json={"hash": h, "role": "owner", "signer": "maya",
                                         "signature": pk_keys["maya"].sign(signing.contract_message(h, "owner"))})
    assert r.status_code == 200 and r.json()["state"] == "signed"


def test_passkey_signs_a_key_rotation_and_its_counter_is_checked(pk_world, pk_keys):
    svc, fs, store = pk_world
    new = Keypair.generate()
    msg = svc.rotation_message("maya", new.public)
    with pytest.raises(Refused):
        svc.rotate_signer_key("maya", new.public, pk_keys["maya"].sign(msg, origin="https://phish.example"))
    passkey.CounterBook(store).accept(pk_keys["maya"].key, 9)  # the service already saw counter 9
    with pytest.raises(Refused, match="counter"):
        svc.rotate_signer_key("maya", new.public, pk_keys["maya"].sign(msg, counter=9))
    out = svc.rotate_signer_key("maya", new.public, pk_keys["maya"].sign(msg, counter=10))
    assert out["replaced"] == pk_keys["maya"].key and store.signer("maya")["public_key"] == new.public
