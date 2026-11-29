"""The passkey enrolment route: an enrolment link's page registers a WebAuthn credential instead of a browser
Ed25519 key (see ``ulysses.passkey``).

The origin the passkey is bound to is ``ULYSSES_WEBAUTHN_ORIGIN`` when the operator sets it (behind a proxy, set it
to the public origin, e.g. ``https://ulysses.example.com``); otherwise the request's ``Origin`` header, which a
browser sets on the page's own POST. Either way it must equal the origin in the signed ``clientDataJSON``.
"""

from __future__ import annotations

import os

from fastapi import Request
from pydantic import BaseModel

from .. import passkey
from ..core import Invalid
from ..signing import SignatureError


class EnrolPasskeyBody(BaseModel):
    token: str
    attestation_object: str
    client_data_json: str


def expected_origin(request: Request) -> str:
    return (os.environ.get("ULYSSES_WEBAUTHN_ORIGIN") or request.headers.get("origin") or "").rstrip("/")


def register(app, svc, session_cookie: str) -> None:
    @app.post("/human/enrol-passkey")
    def human_enrol_passkey(request: Request, body: EnrolPasskeyBody):
        origin = expected_origin(request)
        if not origin:
            raise Invalid("no Origin header and no ULYSSES_WEBAUTHN_ORIGIN: cannot tell which origin the passkey "
                          "is for")
        try:
            reg = passkey.verify_registration(body.attestation_object, body.client_data_json, token=body.token,
                                              origin=origin)
        except SignatureError as exc:
            raise Invalid(f"passkey enrolment refused: {exc}") from exc
        out = svc.enrol_with_token(body.token, reg.key)
        book = passkey.CounterBook(svc.store)
        if book.last(reg.key) is None:
            book.accept(reg.key, reg.counter)
        request.state.session_cookies = [(session_cookie, svc.signer_session(out["name"]),
                                          int(svc.settings.session_ttl_seconds))]
        return out
