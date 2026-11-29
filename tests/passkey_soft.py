"""A software WebAuthn authenticator for tests: makes registrations and assertions the way a browser and a
platform authenticator would, with ES256 (P-256), EdDSA or RS256 keys."""

from __future__ import annotations

import hashlib
import json
import os
import struct

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization

from ulysses import passkey


class SoftAuthenticator:
    def __init__(self, origin: str = "http://localhost:8000", alg: int = passkey.ALG_ES256,
                 counter: int | None = 0, rp_id: str | None = None):
        self.origin = origin
        self.rp_id = rp_id or passkey.rp_id_for(origin)
        self.alg = alg
        self.counter = counter  # None: an authenticator with no counter (always reports 0)
        self.cred_id = os.urandom(16)
        if alg == passkey.ALG_ES256:
            self._priv = ec.generate_private_key(ec.SECP256R1())
        elif alg == passkey.ALG_EDDSA:
            self._priv = Ed25519PrivateKey.generate()
        else:
            self._priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    # ---- COSE --------------------------------------------------------------------------------

    def cose(self) -> bytes:
        pub = self._priv.public_key()
        if self.alg == passkey.ALG_ES256:
            nums = pub.public_numbers()
            return passkey.cbor_dumps({1: 2, 3: -7, -1: 1, -2: nums.x.to_bytes(32, "big"),
                                       -3: nums.y.to_bytes(32, "big")})
        if self.alg == passkey.ALG_EDDSA:
            raw = pub.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
            return passkey.cbor_dumps({1: 1, 3: -8, -1: 6, -2: raw})
        nums = pub.public_numbers()
        return passkey.cbor_dumps({1: 3, 3: -257, -1: nums.n.to_bytes(256, "big"), -2: nums.e.to_bytes(3, "big")})

    @property
    def key(self) -> str:
        return passkey.PasskeyKey(alg=self.alg, cose=self.cose(), cred_id=self.cred_id, rp_id=self.rp_id,
                                  origin=self.origin).encode()

    public = key  # the same attribute name a signing.Keypair has, so the shared fixtures take either

    # ---- ceremonies ----------------------------------------------------------------------------

    def _next_counter(self) -> int:
        if self.counter is None:
            return 0
        self.counter += 1
        return self.counter

    def _sign(self, data: bytes) -> bytes:
        if self.alg == passkey.ALG_ES256:
            return self._priv.sign(data, ec.ECDSA(hashes.SHA256()))
        if self.alg == passkey.ALG_EDDSA:
            return self._priv.sign(data)
        return self._priv.sign(data, padding.PKCS1v15(), hashes.SHA256())

    @staticmethod
    def client_data(kind: str, challenge: bytes, origin: str, cross_origin: bool = False) -> bytes:
        return json.dumps({"type": kind, "challenge": passkey.b64u(challenge), "origin": origin,
                           "crossOrigin": cross_origin}, separators=(",", ":")).encode()

    def auth_data(self, counter: int, flags: int = passkey.FLAG_UP | passkey.FLAG_UV, rp_id: str | None = None,
                  extra: bytes = b"") -> bytes:
        return hashlib.sha256((rp_id or self.rp_id).encode()).digest() + bytes([flags]) + struct.pack(">I", counter) + extra

    def register(self, token: str, *, origin: str | None = None, challenge: bytes | None = None,
                 flags: int = passkey.FLAG_UP | passkey.FLAG_UV | passkey.FLAG_AT) -> dict:
        cdj = self.client_data("webauthn.create", challenge or passkey.challenge_for(passkey.enrol_message(token)),
                               origin or self.origin)
        attested = bytes(16) + struct.pack(">H", len(self.cred_id)) + self.cred_id + self.cose()
        auth = self.auth_data(self.counter or 0, flags, extra=attested)
        att = passkey.cbor_dumps({"fmt": "none", "attStmt": {}, "authData": auth})
        return {"attestation_object": passkey.b64u(att), "client_data_json": passkey.b64u(cdj)}

    def sign(self, msg: bytes, *, origin: str | None = None, challenge: bytes | None = None,
             flags: int = passkey.FLAG_UP | passkey.FLAG_UV, counter: int | None = None, rp_id: str | None = None,
             kind: str = "webauthn.get", cross_origin: bool = False) -> str:
        """An assertion over ``msg`` (challenge SHA-256 of it), as the signature string the pages send."""
        cdj = self.client_data(kind, challenge if challenge is not None else passkey.challenge_for(msg),
                               origin or self.origin, cross_origin)
        auth = self.auth_data(self._next_counter() if counter is None else counter, flags, rp_id)
        sig = self._sign(auth + hashlib.sha256(cdj).digest())
        return passkey.Assertion(auth, cdj, sig).encode()
