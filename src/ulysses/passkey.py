"""Passkeys (WebAuthn) as a second kind of signer key, next to Ed25519.

A passkey signs the same canonical text an Ed25519 key signs. The browser cannot hand an arbitrary message to
an authenticator, so the text goes in as the WebAuthn challenge: the challenge is the SHA-256 of exactly the
bytes ``signing.contract_message`` / ``confirm_message`` / ... return. A passkey signature therefore means what an
Ed25519 signature over that text means, and nothing else.

Key string, as it appears in a contract's ``public_key`` and in the service's registry::

    webauthn:<base64url, no padding, of the canonical JSON
              {"alg": -7, "cose": <b64url COSE_Key>, "cred_id": <b64url>, "origin": "https://...", "rp_id": "...",
               "v": 1}>

The relying party id and the exact origin the passkey was enrolled on are part of the key, so the contract's hash
covers them and an offline verifier needs nothing but the contract to check an assertion.

Signature string, as stored for a contract signature or a confirmation tap (and copied into the bundle)::

    webauthn:<base64url, no padding, of the JSON
              {"authenticatorData": <b64url>, "clientDataJSON": <b64url>, "signature": <b64url>}>

An assertion verifies when every one of these holds:

- ``clientDataJSON`` is JSON with ``type`` ``webauthn.get``, ``challenge`` equal to SHA-256 of the message,
  ``origin`` equal to the key's origin, and ``crossOrigin`` not true;
- ``authenticatorData`` starts with SHA-256 of the key's ``rp_id``, has the user-present and user-verified flags
  set and no attested-credential data, and is exactly 37 bytes unless it carries extension data;
- the signature over ``authenticatorData || SHA-256(clientDataJSON)`` verifies with the COSE key
  (ES256 on P-256, EdDSA on Ed25519, or RS256).

The signature counter is checked by the service (``CounterBook``: each assertion of a credential must carry a
counter above the last one it accepted, unless the authenticator keeps no counter and always reports 0) and in
bundles (``bundle_counter_checks``).

Enrolment checks the registration's ``clientDataJSON`` (type ``webauthn.create``, challenge SHA-256 of
``ulysses/v1/enrol-passkey\\n<token>``, the origin) and its authenticator data (rp id hash, UP, UV, attested
credential data with a supported COSE key). The attestation statement is not verified: the enrolment link is what
authorises a key, exactly as it is for a browser Ed25519 key. Nothing here proves which authenticator model holds
the key.
"""

from __future__ import annotations

import base64
import hashlib
import json
import struct
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .signing import SignatureError, message

KEY_PREFIX = "webauthn:"
SIG_PREFIX = "webauthn:"
PURPOSE_ENROL = "enrol-passkey"

ALG_ES256 = -7
ALG_EDDSA = -8
ALG_RS256 = -257
ALG_NAMES = {ALG_ES256: "ES256", ALG_EDDSA: "EdDSA", ALG_RS256: "RS256"}

FLAG_UP = 0x01
FLAG_UV = 0x04
FLAG_AT = 0x40
FLAG_ED = 0x80

SIG_FIELDS = ("authenticatorData", "clientDataJSON", "signature")


# ---- base64url --------------------------------------------------------------------------


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64u(text: str) -> bytes:
    if not isinstance(text, str):
        raise SignatureError("expected a base64url string")
    if any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_" for c in text):
        raise SignatureError("not base64url (unpadded)")
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except Exception as exc:  # noqa: BLE001
        raise SignatureError(f"not base64url: {exc}") from exc


# ---- a minimal CBOR (RFC 8949) reader and writer: what COSE keys and attestation objects use -----------


def cbor_decode(data: bytes, pos: int = 0, depth: int = 0) -> tuple[Any, int]:
    """Decode one definite-length CBOR item at ``pos``; returns ``(value, next position)``.

    Supports unsigned and negative integers, byte and text strings, arrays, maps, false, true and null.
    Indefinite lengths, tags and floats are refused: no COSE key or WebAuthn attestation object needs them.
    """
    if depth > 16:
        raise SignatureError("CBOR nested too deeply")
    if pos >= len(data):
        raise SignatureError("CBOR ends early")
    ib = data[pos]
    major, info = ib >> 5, ib & 0x1F
    pos += 1
    if info < 24:
        arg = info
    elif info in (24, 25, 26, 27):
        n = 1 << (info - 24)
        if pos + n > len(data):
            raise SignatureError("CBOR ends early")
        arg = int.from_bytes(data[pos:pos + n], "big")
        pos += n
    else:
        raise SignatureError("indefinite-length or reserved CBOR item")
    if major == 0:
        return arg, pos
    if major == 1:
        return -1 - arg, pos
    if major in (2, 3):
        if pos + arg > len(data):
            raise SignatureError("CBOR string runs past the end")
        raw = data[pos:pos + arg]
        pos += arg
        if major == 2:
            return bytes(raw), pos
        try:
            return raw.decode("utf-8"), pos
        except UnicodeDecodeError as exc:
            raise SignatureError("CBOR text is not UTF-8") from exc
    if major == 4:
        out = []
        for _ in range(arg):
            v, pos = cbor_decode(data, pos, depth + 1)
            out.append(v)
        return out, pos
    if major == 5:
        m: dict = {}
        for _ in range(arg):
            k, pos = cbor_decode(data, pos, depth + 1)
            if isinstance(k, (list, dict)):
                raise SignatureError("CBOR map key must be an integer or string")
            v, pos = cbor_decode(data, pos, depth + 1)
            if k in m:
                raise SignatureError("CBOR map repeats a key")
            m[k] = v
        return m, pos
    if major == 7 and info in (20, 21, 22):
        return {20: False, 21: True, 22: None}[info], pos
    raise SignatureError(f"unsupported CBOR item (major type {major})")


def cbor_loads(data: bytes) -> Any:
    v, end = cbor_decode(data)
    if end != len(data):
        raise SignatureError("trailing bytes after CBOR item")
    return v


def _head(major: int, n: int) -> bytes:
    if n < 24:
        return bytes([(major << 5) | n])
    for info, size in ((24, 1), (25, 2), (26, 4), (27, 8)):
        if n < (1 << (8 * size)):
            return bytes([(major << 5) | info]) + n.to_bytes(size, "big")
    raise ValueError("integer too large for CBOR")


def cbor_dumps(v: Any) -> bytes:
    """Encode ints, bytes, str, lists, dicts, bools and None (used by the software authenticator in tests)."""
    if v is True:
        return b"\xf5"
    if v is False:
        return b"\xf4"
    if v is None:
        return b"\xf6"
    if isinstance(v, int):
        return _head(0, v) if v >= 0 else _head(1, -1 - v)
    if isinstance(v, bytes):
        return _head(2, len(v)) + v
    if isinstance(v, str):
        b = v.encode("utf-8")
        return _head(3, len(b)) + b
    if isinstance(v, list):
        return _head(4, len(v)) + b"".join(cbor_dumps(x) for x in v)
    if isinstance(v, dict):
        return _head(5, len(v)) + b"".join(cbor_dumps(k) + cbor_dumps(x) for k, x in v.items())
    raise TypeError(f"cannot CBOR-encode {type(v).__name__}")


# ---- COSE keys --------------------------------------------------------------------------


def cose_public_key(cose: bytes):
    """The ``cryptography`` public key and COSE algorithm of a COSE_Key, for the algorithms accepted here."""
    k = cbor_loads(cose)
    if not isinstance(k, dict):
        raise SignatureError("COSE key is not a map")
    kty, alg = k.get(1), k.get(3)
    if alg == ALG_ES256:
        x, y = k.get(-2), k.get(-3)
        if kty != 2 or k.get(-1) != 1 or not isinstance(x, bytes) or not isinstance(y, bytes) \
                or len(x) != 32 or len(y) != 32:
            raise SignatureError("ES256 COSE key must be EC2 on P-256 with 32-byte x and y")
        try:
            pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), b"\x04" + x + y)
        except ValueError as exc:
            raise SignatureError(f"ES256 COSE key is not a point on P-256: {exc}") from exc
        return pub, alg
    if alg == ALG_EDDSA:
        x = k.get(-2)
        if kty != 1 or k.get(-1) != 6 or not isinstance(x, bytes) or len(x) != 32:
            raise SignatureError("EdDSA COSE key must be OKP on Ed25519 with a 32-byte x")
        return Ed25519PublicKey.from_public_bytes(x), alg
    if alg == ALG_RS256:
        n, e = k.get(-1), k.get(-2)
        if kty != 3 or not isinstance(n, bytes) or not isinstance(e, bytes) or len(n) < 256:
            raise SignatureError("RS256 COSE key must be RSA with a modulus of at least 2048 bits")
        try:
            return rsa.RSAPublicNumbers(int.from_bytes(e, "big"), int.from_bytes(n, "big")).public_key(), alg
        except ValueError as exc:
            raise SignatureError(f"RS256 COSE key is not a valid RSA key: {exc}") from exc
    raise SignatureError(f"unsupported COSE algorithm {alg!r} (accepted: ES256, EdDSA, RS256)")


def _verify_raw(pub, alg: int, sig: bytes, data: bytes) -> None:
    try:
        if alg == ALG_ES256:
            pub.verify(sig, data, ec.ECDSA(hashes.SHA256()))
        elif alg == ALG_EDDSA:
            pub.verify(sig, data)
        else:
            pub.verify(sig, data, padding.PKCS1v15(), hashes.SHA256())
    except (InvalidSignature, ValueError) as exc:
        raise SignatureError("passkey signature does not match") from exc


# ---- the key string -----------------------------------------------------------------------


def _canon(obj: dict) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _check_origin(origin: str, rp_id: str) -> None:
    parts = urlsplit(origin)
    if parts.scheme not in ("https", "http") or not parts.hostname or parts.path or parts.query \
            or parts.fragment or parts.username:
        raise SignatureError(f"origin {origin!r} must be scheme://host[:port]")
    if parts.scheme == "http" and parts.hostname not in ("localhost", "127.0.0.1"):
        raise SignatureError("a passkey origin must be https (http only for localhost)")
    host = parts.hostname
    if not (host == rp_id or host.endswith("." + rp_id)):
        raise SignatureError(f"origin {origin!r} is not within the relying party id {rp_id!r}")


@dataclass(frozen=True)
class PasskeyKey:
    alg: int
    cose: bytes
    cred_id: bytes
    rp_id: str
    origin: str

    def encode(self) -> str:
        return KEY_PREFIX + b64u(_canon({"v": 1, "alg": self.alg, "cose": b64u(self.cose),
                                         "cred_id": b64u(self.cred_id), "rp_id": self.rp_id,
                                         "origin": self.origin}))

    @property
    def public(self):
        return cose_public_key(self.cose)[0]

    @property
    def alg_name(self) -> str:
        return ALG_NAMES.get(self.alg, str(self.alg))


def is_passkey(public_key: str) -> bool:
    return isinstance(public_key, str) and public_key.startswith(KEY_PREFIX)


def decode_key(text: str) -> PasskeyKey:
    """Parse and fully validate a ``webauthn:`` key string. Only its one canonical spelling is accepted, so two
    different strings are never the same key."""
    if not is_passkey(text):
        raise SignatureError(f"passkey must start with {KEY_PREFIX!r}")
    raw = unb64u(text[len(KEY_PREFIX):])
    try:
        obj = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise SignatureError("passkey body is not JSON") from exc
    if not isinstance(obj, dict) or set(obj) != {"v", "alg", "cose", "cred_id", "rp_id", "origin"} or obj["v"] != 1:
        raise SignatureError("passkey must hold exactly v=1, alg, cose, cred_id, rp_id and origin")
    if not all(isinstance(obj[f], str) for f in ("cose", "cred_id", "rp_id", "origin")) \
            or not isinstance(obj["alg"], int) or isinstance(obj["alg"], bool):
        raise SignatureError("passkey fields have the wrong types")
    key = PasskeyKey(alg=obj["alg"], cose=unb64u(obj["cose"]), cred_id=unb64u(obj["cred_id"]),
                     rp_id=obj["rp_id"], origin=obj["origin"])
    if not key.cred_id or len(key.cred_id) > 1023:
        raise SignatureError("credential id must be 1 to 1023 bytes")
    if not key.rp_id or key.rp_id != key.rp_id.lower() or any(c in key.rp_id for c in "/:@ "):
        raise SignatureError(f"relying party id {key.rp_id!r} must be a lowercase host name")
    _check_origin(key.origin, key.rp_id)
    _, alg = cose_public_key(key.cose)
    if alg != key.alg:
        raise SignatureError("passkey alg does not match its COSE key")
    if key.encode() != text:
        raise SignatureError("passkey string is not in its canonical form")
    return key


def describe(public_key: str) -> str:
    """A short human label: ``passkey ES256 <first 8>…<last 8 of the credential id>`` at <rp id>."""
    k = decode_key(public_key)
    cid = b64u(k.cred_id)
    return f"passkey {k.alg_name} {cid[:8]}…{cid[-8:]} on {k.rp_id}"


# ---- assertions ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Assertion:
    authenticator_data: bytes
    client_data_json: bytes
    signature: bytes

    def encode(self) -> str:
        return SIG_PREFIX + b64u(json.dumps({"authenticatorData": b64u(self.authenticator_data),
                                             "clientDataJSON": b64u(self.client_data_json),
                                             "signature": b64u(self.signature)},
                                            separators=(",", ":")).encode("ascii"))

    @property
    def counter(self) -> int:
        return struct.unpack(">I", self.authenticator_data[33:37])[0]

    @property
    def flags(self) -> int:
        return self.authenticator_data[32]


def is_passkey_signature(signature: str) -> bool:
    return isinstance(signature, str) and signature.startswith(SIG_PREFIX)


def decode_signature(text: str) -> Assertion:
    if not is_passkey_signature(text):
        raise SignatureError(f"a passkey signature must start with {SIG_PREFIX!r}")
    raw = unb64u(text[len(SIG_PREFIX):])
    try:
        obj = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise SignatureError("passkey signature body is not JSON") from exc
    if not isinstance(obj, dict) or set(obj) != set(SIG_FIELDS):
        raise SignatureError("a passkey signature holds exactly authenticatorData, clientDataJSON and signature")
    a = Assertion(*(unb64u(obj[f]) for f in SIG_FIELDS))
    if len(a.authenticator_data) < 37:
        raise SignatureError("authenticatorData is shorter than 37 bytes")
    if len(a.client_data_json) > 4096 or len(a.signature) > 1024:
        raise SignatureError("passkey signature fields are too long")
    return a


def challenge_for(msg: bytes) -> bytes:
    """The WebAuthn challenge a passkey signs for ``msg``: SHA-256 of exactly those bytes."""
    return hashlib.sha256(msg).digest()


def _client_data(cdj: bytes, kind: str, challenge: bytes, origin: str) -> dict:
    try:
        cd = json.loads(cdj.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise SignatureError("clientDataJSON is not JSON") from exc
    if not isinstance(cd, dict):
        raise SignatureError("clientDataJSON is not a JSON object")
    if cd.get("type") != kind:
        raise SignatureError(f"clientDataJSON type is {cd.get('type')!r}, expected {kind!r}")
    try:
        got = unb64u(cd.get("challenge"))
    except SignatureError as exc:
        raise SignatureError("clientDataJSON challenge is not base64url") from exc
    if got != challenge:
        raise SignatureError("the passkey signed a different challenge: not SHA-256 of this exact text")
    if cd.get("origin") != origin:
        raise SignatureError(f"the passkey signed on origin {cd.get('origin')!r}, the key was enrolled on {origin!r}")
    if cd.get("crossOrigin") is True:
        raise SignatureError("the passkey signed inside a cross-origin frame")
    return cd


def _rp_and_flags(auth: bytes, rp_id: str) -> int:
    if auth[:32] != hashlib.sha256(rp_id.encode("utf-8")).digest():
        raise SignatureError(f"authenticatorData is for a different relying party than {rp_id!r}")
    flags = auth[32]
    if not flags & FLAG_UP:
        raise SignatureError("the authenticator did not report the user present (UP flag clear)")
    if not flags & FLAG_UV:
        raise SignatureError("the authenticator did not verify the user (UV flag clear: no biometric or PIN)")
    return flags


def verify_assertion(public_key: str, msg: bytes, signature: str) -> Assertion:
    """Raise ``SignatureError`` unless ``signature`` is a passkey assertion over ``msg`` by ``public_key``.

    Returns the parsed assertion (its ``counter`` is for the caller's counter check)."""
    key = decode_key(public_key)
    a = decode_signature(signature)
    _client_data(a.client_data_json, "webauthn.get", challenge_for(msg), key.origin)
    flags = _rp_and_flags(a.authenticator_data, key.rp_id)
    if flags & FLAG_AT:
        raise SignatureError("an assertion carries no attested credential data (AT flag set)")
    if not flags & FLAG_ED and len(a.authenticator_data) != 37:
        raise SignatureError("authenticatorData has trailing bytes without the extension flag")
    if flags & FLAG_ED:
        cbor_loads(a.authenticator_data[37:])  # the extensions map must be one well-formed CBOR item
    pub, alg = cose_public_key(key.cose)
    _verify_raw(pub, alg, a.signature, a.authenticator_data + hashlib.sha256(a.client_data_json).digest())
    return a


# ---- enrolment ----------------------------------------------------------------------------


def enrol_message(token: str) -> bytes:
    """The text whose SHA-256 is the registration challenge for an enrolment link's token."""
    return message(PURPOSE_ENROL, token)


def rp_id_for(origin: str) -> str:
    host = urlsplit(origin).hostname
    if not host:
        raise SignatureError(f"no host in origin {origin!r}")
    return host.lower()


@dataclass(frozen=True)
class Registration:
    key: str
    counter: int


def verify_registration(attestation_object: str, client_data_json: str, *, token: str, origin: str) -> Registration:
    """Check a ``navigator.credentials.create`` result for an enrolment link and build the key string.

    The relying party id is the origin's host. The attestation statement is read but not verified (see the
    module docstring)."""
    rp_id = rp_id_for(origin)
    _check_origin(origin, rp_id)
    cdj = unb64u(client_data_json)
    _client_data(cdj, "webauthn.create", challenge_for(enrol_message(token)), origin)
    att = cbor_loads(unb64u(attestation_object))
    if not isinstance(att, dict) or not isinstance(att.get("authData"), bytes) or not isinstance(att.get("fmt"), str):
        raise SignatureError("attestationObject must be a map with fmt and authData")
    auth = att["authData"]
    if len(auth) < 37 + 18:
        raise SignatureError("registration authData is too short to hold a credential")
    flags = _rp_and_flags(auth, rp_id)
    if not flags & FLAG_AT:
        raise SignatureError("registration authData carries no credential (AT flag clear)")
    counter = struct.unpack(">I", auth[33:37])[0]
    n = struct.unpack(">H", auth[53:55])[0]
    cred_id = auth[55:55 + n]
    if len(cred_id) != n or not n:
        raise SignatureError("credential id runs past the end of authData")
    _, end = cbor_decode(auth, 55 + n)
    cose = auth[55 + n:end]
    rest = auth[end:]
    if rest:
        if not flags & FLAG_ED:
            raise SignatureError("registration authData has trailing bytes without the extension flag")
        cbor_loads(rest)
    _, alg = cose_public_key(cose)
    key = PasskeyKey(alg=alg, cose=cose, cred_id=cred_id, rp_id=rp_id, origin=origin)
    return Registration(key=key.encode(), counter=counter)


# ---- signature counters ---------------------------------------------------------------------


class CounterBook:
    """The last signature counter the service accepted for each passkey, in the service's own store.

    A credential's assertion is refused when its counter is not above the last accepted one. An authenticator
    that keeps no counter reports 0 every time; that is accepted only while every accepted counter for the
    credential has been 0 (WebAuthn level 3, section 7.2, step 21)."""

    TABLE = ("CREATE TABLE IF NOT EXISTS passkey_counters (public_key TEXT PRIMARY KEY, "
             "counter INTEGER NOT NULL)")

    def __init__(self, store):
        self.store = store
        store._exec(self.TABLE)

    def last(self, public_key: str) -> int | None:
        row = self.store._one("SELECT counter FROM passkey_counters WHERE public_key=?", (public_key,))
        return None if row is None else int(row["counter"])

    def accept(self, public_key: str, counter: int) -> None:
        """Record ``counter`` for the key, or raise ``SignatureError`` if it does not move forward."""
        with self.store._lock:
            last = self.last(public_key)
            if last is None:
                self.store._exec("INSERT INTO passkey_counters(public_key, counter) VALUES (?,?)",
                                 (public_key, counter))
                return
            if counter == 0 and last == 0:
                return
            if counter <= last:
                raise SignatureError(f"passkey signature counter {counter} is not above the last accepted "
                                     f"{last}: a replayed assertion or a cloned authenticator")
            self.store._exec("UPDATE passkey_counters SET counter=? WHERE public_key=?", (counter, public_key))


def check_counter(store, public_key: str, signature: str) -> None:
    """For a passkey signature that already verified: enforce and record its counter. No-op for Ed25519."""
    if not is_passkey(public_key):
        return
    CounterBook(store).accept(public_key, decode_signature(signature).counter)


def bundle_counter_checks(bundle: dict) -> list[tuple[str, str, str]]:
    """One ``passkey counter <signer>`` line per passkey in a bundle; nothing for a bundle with none.

    The order the bundle implies is each contract in chain order, its signatures, then its outcomes'
    confirmation taps (a contract is signed before any of its outcomes can be tapped). Non-zero counters must
    rise strictly along it; an authenticator without a counter must report 0 in every assertion.
    """
    from . import contract as ct

    seqs: dict[str, tuple[str, list[tuple[str, int]]]] = {}
    outcomes = bundle.get("outcomes") or []
    for c_entry in bundle.get("contracts") or []:
        try:
            c = ct.from_toml(c_entry.get("toml") or "")
        except Exception:  # noqa: BLE001 - the contract hash line reports it
            continue
        keys = {"owner": c.owner, "second_signer": c.second_signer}
        for s in c_entry.get("signatures") or []:
            named = keys.get(s.get("role"))
            sig = s.get("signature") or ""
            if named and is_passkey(named.public_key) and is_passkey_signature(sig):
                try:
                    n = decode_signature(sig).counter
                except SignatureError:
                    continue  # the signature line fails it
                seqs.setdefault(named.public_key, (named.name, []))[1].append((f"contract {c_entry.get('hash', '')[7:19]} {s.get('role')}", n))
        for p in outcomes:
            sig = p.get("confirm_signature") or ""
            if p.get("contract_hash") == c_entry.get("hash") and is_passkey(c.owner.public_key) \
                    and is_passkey_signature(sig):
                try:
                    n = decode_signature(sig).counter
                except SignatureError:
                    continue
                seqs.setdefault(c.owner.public_key, (c.owner.name, []))[1].append((f"tap {p.get('id')}", n))
    out = []
    for _key, (name, seq) in seqs.items():
        counters = [n for _, n in seq]
        label = ", ".join(f"{w} {n}" for w, n in seq)
        if all(n == 0 for n in counters):
            out.append(("PASS", f"passkey counter {name}",
                        f"the authenticator keeps no signature counter (0 in all {len(seq)} assertion(s)); "
                        "a cloned passkey would not show here"))
        elif all(b > a for a, b in zip(counters, counters[1:])) and 0 not in counters:
            out.append(("PASS", f"passkey counter {name}", f"rises in the order the bundle implies: {label}"))
        else:
            out.append(("FAIL", f"passkey counter {name}",
                        f"does not rise strictly in the order the bundle implies ({label}): a replayed assertion "
                        "or a cloned authenticator"))
    return out
