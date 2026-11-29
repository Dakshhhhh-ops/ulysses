# Signing with a passkey

An owner or second signer can sign the contract and tap the ship with a passkey: Touch ID, Windows Hello, a phone or a security key. There is no key file to keep and no passphrase to type. Each signature is one fingerprint, face or PIN check on the signer's own device.

A passkey is a second kind of signer key next to Ed25519. Nothing else changes: the same contracts, the same messages, the same pages, and `ulysses verify` checks a passkey signature offline from the bundle alone. Ed25519 keys and every existing bundle work exactly as before.

![The sign panel when the contract names a passkey](screenshots/passkey-sign.png)

## Enrol

1. The operator makes an enrolment link, as for any signer: `uv run ulysses signer enrol maya`.
2. Maya opens it and presses **Create a passkey for maya**. Her browser asks for her fingerprint, face or PIN and makes the passkey on her device (or her phone, by QR code).
3. The page sends the registration to `POST /human/enrol-passkey`. The service checks it and registers Maya's key as a `webauthn:` key string. The link is spent, as with a browser key.

The key string holds the passkey's COSE public key, its credential id, the relying party id (the host name) and the exact origin it was made on, as canonical JSON:

```
webauthn:<base64url of {"alg":-7,"cose":"...","cred_id":"...","origin":"https://ulysses.example.com","rp_id":"ulysses.example.com","v":1}>
```

A contract drafted for Maya names this string as her `public_key`, so the contract hash covers the key, the host and the origin.

A passkey is bound to the origin it was enrolled on. Sign on the same address. Behind a proxy, set `ULYSSES_WEBAUTHN_ORIGIN` to the public origin (for example `https://ulysses.example.com`) before enrolling. Browsers allow WebAuthn only on https, or on `http://localhost`.

## Sign and tap

On the sign page and on the action card, a contract that names a passkey shows **Sign as maya with passkey** and **Confirm as maya with passkey**. The text shown is the same canonical text an Ed25519 key signs:

```
ulysses/v1/sign-contract
sha256:<contract hash>
owner
```

A passkey cannot sign arbitrary text, so the page gives the authenticator the SHA-256 of exactly those bytes as the WebAuthn challenge. The service recomputes the text, hashes it and compares it with the challenge the passkey signed. A passkey signature therefore means what an Ed25519 signature over the same text means, no more and no less: a contract signature cannot be used as a tap, a tap for one look cannot be used for another, and a tap still covers the evidence chain over every look up to the one that fired.

The signature the page sends is `webauthn:<base64url of {"authenticatorData", "clientDataJSON", "signature"}>`. The service stores it like any other signature, and `ulysses export-bundle` copies it into the bundle unchanged.

## What is checked

On every passkey signature, by the service and by `ulysses verify` (`ulysses/passkey.py`, a small verifier with no extra dependency):

- `clientDataJSON.type` is `webauthn.get`; its `challenge` is SHA-256 of the exact message; its `origin` equals the origin in the key; `crossOrigin` is not true;
- `authenticatorData` starts with SHA-256 of the key's rp id; the user-present (UP) and user-verified (UV) flags are set; it carries no attested credential data;
- the signature over `authenticatorData || SHA-256(clientDataJSON)` verifies with the COSE key: ES256 (P-256), EdDSA (Ed25519) or RS256 (RSA, 2048 bits or more, which Windows Hello may use);
- the signature counter: the service refuses an assertion whose counter is not above the last one it accepted for that passkey. In a bundle, `ulysses verify` adds one `passkey counter <signer>` line and fails it when the counters do not rise in the order the bundle implies.

At enrolment the service checks that the registration's challenge is SHA-256 of `ulysses/v1/enrol-passkey\n<token>` (so it was made for this link), the origin, the rp id hash, the UP, UV and attested-credential flags, and that the COSE key is one of the three algorithms.

## Limits

- The attestation statement is not verified. The enrolment link authorises the key, as it does for a browser Ed25519 key. Nothing proves which authenticator holds a passkey, or that it is hardware-bound.
- Many synced passkeys (iCloud Keychain, Google Password Manager) report a signature counter of 0 every time. The counter check then detects nothing, and the verifier says so on the `passkey counter` line. A synced passkey can sign from any device signed in to its account.
- The challenge is the hash of the message, not a random server nonce. A passkey signature proves the same thing an Ed25519 signature proves (this key signed this text), and it is no fresher than one. Replays are stopped the same way as for Ed25519: by the purpose prefix and the hashes in each message, and because execution happens once per proposal.
- A key file cannot sign for a passkey, so `ulysses sign` and `ulysses confirm` do not work for a passkey signer. The pages hide the command-line fallback for a passkey.
- Rotating from a passkey works through `POST /human/rotate` (the current passkey signs the rotation message), but there is no page for it yet.

## Tests

- `tests/test_passkey.py` uses a software authenticator (`tests/passkey_soft.py`) to make real ES256, EdDSA and RS256 assertions. It covers a tampered challenge, a wrong origin, a wrong rp id, missing UP or UV, a cross-origin frame, a registration response used as an assertion, a replayed counter (service and bundle), a tampered tap in a bundle, enrolment over HTTP, and an Ed25519 bundle that gets no passkey lines.
- `tests/test_passkey_browser.py` runs the whole flow in Chromium with a DevTools virtual authenticator (CTAP2, internal transport, user verification on). It enrols on the link page, signs the contract on the sign page, taps the ship on the card, then exports the bundle and checks that it comes out `VERIFIED` when pinned by the contract hash. It is skipped without Playwright. Run it with:

```sh
uv run --with playwright pytest -q tests/test_passkey_browser.py
```

`ULYSSES_PASSKEY_SCREENSHOT=docs/screenshots/passkey-sign.png` also writes the screenshot above from that run.
