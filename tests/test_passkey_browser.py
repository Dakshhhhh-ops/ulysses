"""End to end in a real browser: enrol a passkey from the enrolment link, sign the contract with it, tap the
ship with it, then verify the exported bundle offline.

Chromium's virtual authenticator (DevTools ``WebAuthn.addVirtualAuthenticator``: CTAP2, internal transport, user
verification on) stands in for Touch ID or Windows Hello; the pages call the real ``navigator.credentials`` API.
Skipped when the Playwright package or a Chromium build is not installed (run it with
``uv run --with playwright pytest tests/test_passkey_browser.py``). ``ULYSSES_CHROMIUM`` picks a chrome executable;
``ULYSSES_PASSKEY_SCREENSHOT`` writes the sign page to that path.
"""

from __future__ import annotations

import os
import socket
import threading
import time
from statistics import NormalDist

import pytest

from ulysses import contract as ct
from ulysses import passkey
from ulysses import verify as vf
from ulysses.core import Settings, Ulysses
from ulysses.flagsmith.fake import FakeFlagsmith
from ulysses.service.app import create_app
from ulysses.signing import Keypair
from ulysses.store import Store


sync_api = pytest.importorskip("playwright.sync_api")
uvicorn = pytest.importorskip("uvicorn")
PHI = NormalDist().cdf


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def served(monkeypatch, tmp_path):
    monkeypatch.setenv("ULYSSES_CALIBRATION_DIR", str(tmp_path / "none"))
    monkeypatch.delenv("ULYSSES_WEBAUTHN_ORIGIN", raising=False)
    fs = FakeFlagsmith()
    fs.add_experiment(1)
    svc = Ulysses(Store(":memory:"), fs, Settings(public_url="http://localhost", refresh_wait_seconds=0,
                                                  poll_seconds=0), sleep=lambda s: None)
    sam = Keypair.generate()
    svc.register_signer("sam", sam.public)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(create_app(svc, agent_token="t" * 20), host="127.0.0.1", port=port,
                                           log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    try:
        # localhost, not 127.0.0.1: a WebAuthn relying party id is a host name, never an IP address.
        yield svc, fs, sam, f"http://localhost:{port}"
    finally:
        server.should_exit = True
        t.join(timeout=10)


def _contract(maya_key: str, sam_key: str) -> ct.Contract:
    return ct.draft(
        experiment=ct.ExperimentRef(project=1, environment="env-key", experiment=1, flag="checkout_button",
                                    treatment="big_cta"),
        hypothesis="The big button lifts purchases",
        primary_metric=ct.Metric(name="purchase", direction="increase"),
        guardrails=[ct.Guardrail(name="refunds", direction="not_increase")],
        horizon=ct.Horizon(identities_per_arm=1000, looks=10),
        owner=ct.Signer(name="maya", public_key=maya_key),
        second_signer=ct.Signer(name="sam", public_key=sam_key),
        alpha=0.05,
    )


def test_passkey_enrol_sign_tap_and_verify_in_chromium(served):
    svc, fs, sam, base = served
    tok = svc.enrol_token("maya")
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch(executable_path=os.environ.get("ULYSSES_CHROMIUM") or None)
        except Exception as exc:  # no Chromium build installed for this Playwright version
            pytest.skip(f"no Chromium for Playwright: {str(exc).splitlines()[0]}")
        try:
            ctx = browser.new_context(viewport={"width": 1280, "height": 1000}, reduced_motion="reduce")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            cdp = ctx.new_cdp_session(page)
            cdp.send("WebAuthn.enable")
            cdp.send("WebAuthn.addVirtualAuthenticator", {"options": {
                "protocol": "ctap2", "transport": "internal", "hasResidentKey": True,
                "hasUserVerification": True, "isUserVerified": True, "automaticPresenceSimulation": True}})

            # 1. Enrol: the link's page makes a passkey; the service stores its COSE key with the signer.
            page.goto(f"{base}/enrol/{tok}")
            page.click("#passkey-btn")
            page.wait_for_selector("#pk-msg[data-kind]", timeout=20000)
            assert page.get_attribute("#pk-msg", "data-kind") == "ok", page.text_content("#pk-msg")
            key = svc.store.signer("maya")["public_key"]
            assert passkey.is_passkey(key) and passkey.decode_key(key).origin == base

            # 2. Sign the contract with it (the enrolment set a session that reads maya's experiments).
            h = svc.submit(_contract(key, sam.public))["hash"]
            page.goto(f"{base}/sign/{h}")
            page.wait_for_function("() => !document.getElementById('sign-btn').disabled", timeout=20000)
            assert "with passkey" in page.text_content("#sign-btn")
            shot = os.environ.get("ULYSSES_PASSKEY_SCREENSHOT")
            if shot:
                page.locator("#sign-panel").scroll_into_view_if_needed()
                page.locator("#sign-panel").screenshot(path=shot)
            page.click("#sign-btn")
            page.wait_for_selector("#msg[data-kind]", timeout=20000)
            assert page.get_attribute("#msg", "data-kind") == "ok", page.text_content("#msg")
            assert svc.contract_status(h)["state"] == "signed"
            page.wait_for_event("load", timeout=20000)  # the sign page reloads itself after a signature

            # 3. The rule fires; the owner taps the ship with the same passkey.
            svc.start_under_contract(h)
            fs.set_results(1, 400, 402, PHI(4.0), guardrails={"refunds": 0.45})
            out = svc.look(h)
            assert out["decision"]["outcome"] == "win"
            pid = out["proposal"]["id"]
            page.goto(f"{base}/card/{pid}")
            page.wait_for_function("() => !document.getElementById('confirm-btn').disabled", timeout=20000)
            page.click("#confirm-btn")
            page.wait_for_selector("#msg[data-kind]", timeout=20000)
            assert page.get_attribute("#msg", "data-kind") == "ok", page.text_content("#msg")
            ctx.close()
        finally:
            browser.close()
    assert not errors, errors
    assert svc.store.proposal(pid)["state"] == "executed"

    # 4. Offline: the bundle carries the assertions and verifies against the contract alone.
    bundle = vf.export_bundle(svc.store, "env-key", 1, flagsmith=vf.flagsmith_state(fs, "env-key", 1))
    checks = vf.verify_bundle(bundle, expect_hash=h)
    assert vf.summary(checks)[1] == 0, [c.line() for c in checks if c.status != "PASS"]
    assert any(c.name == "passkey counter maya" and c.status == "PASS" for c in checks)
