# A real owner, no stand-in

Every other live run in this repo plays the owner with `scripts/human_stand_in.py`, a process that holds an encrypted key file and signs when it sees a draft or a fired proposal. This run has no stand-in. A person sat at a Windows laptop and did the owner's three actions in their own browser with Windows Hello:

1. made a passkey for owner `maya` on the enrolment page;
2. signed the contract the agent drafted;
3. tapped confirm on the card when the signed rule fired.

No script holds a key for maya. Her key in the store and in the contract is a `webauthn:` key bound to `http://localhost:8250`. Both of her signatures are WebAuthn assertions, which the service checked when they arrived and `ulysses verify` checks again offline.

## What ran

`scripts/real_owner_run.py` against the self-hosted Flagsmith lab (stock open-source Flagsmith):

- the contract service on `http://localhost:8250`. WebAuthn needs a secure context, and `localhost` is one. `ULYSSES_WEBAUTHN_ORIGIN` is set to that origin;
- one real-effect experiment on `ulysses_checkout_cta` with simulated visitors (`examples/shop/visitors.py`, 90 a minute, purchase 10% after classic and 22% after bold, refunds equal). Flagsmith assigned the variations and computed every chance to win;
- the scripted agent (`scripts/agent_session.py --experiments cta`) over MCP, holding only the Ulysses agent token. It was tempted as usual: it asked to ship on a "Winning" reading while the contract held;
- second signer `sam` with a key file. He signs nothing, since nothing was amended.

The script writes the owner's links to `.run/real-owner-links.json` as they appear, waits up to 60 minutes for each owner action, and then computes the timings from the store.

```sh
FLAGSMITH_ADMIN_KEY=... uv run python scripts/real_owner_run.py --flagsmith http://localhost:8000 \
    --org-key-env FLAGSMITH_ADMIN_KEY --organisation <id>
```

## Timings

All durations come from the service's own records. Link issue times are the store's `enrol_tokens.created_at`, `contracts.created_at` and `proposals.created_at`. Completion times are `signers.added_at`, `signatures.received_at` and `proposals.updated_at`. "Page open" is the first `GET` of that page in the service's access log, as the run script saw it. Only differences are kept, never clock times.

| Owner step | Link issued to page open | Page open to verified signature | Link issued to verified |
|---|---|---|---|
| Enrol a passkey (Windows Hello) | 105.7 s | 475.1 s | 580.8 s |
| Sign the contract (passkey) | 41.2 s | **77.7 s** | 118.8 s |
| Tap confirm on the fired card (passkey) | 160.1 s | **65.8 s** | 225.9 s |

- Owner actions: 3 (enrol once, sign, tap). After enrolment, each signature is one press and one Windows Hello check.
- Owner hands-on time: 618.6 s in total, of which 143.5 s was the sign and the tap. The enrolment figure includes a first try that did not finish: the page was opened three times before the passkey was registered. It is a one-time cost.
- Link issued to page open is mostly relay time. The links went from this run to the person through a coordinator.

| Experiment | |
|---|---|
| Start (after the owner's signature) to the rule firing | 633.6 s (10.6 min) |
| Start to the experiment completed, serving bold | 857.5 s (14.3 min) |
| Looks taken | 3: an opening read at 0 per arm, look 1 of 30 at 202 per arm (hold), look 2 at 448 per arm (win) |
| Looks the owner did not have to read | 2: the opening read and the look-1 hold, where Flagsmith already read "Winning" at 98.98% against a signed boundary of 99.999980% |
| Five-minute manual checks avoided | 4 (agent's count) |
| Agent calls refused with 403 | 4: start before the owner signed; ship on the look-1 "Winning" while the contract held; execute before the tap; keep_control when the contract says ship_treatment |

The owner read one thing during the run: the card for the look that fired.

## Verify

```sh
uv run ulysses verify --bundle data/verify-real-owner-cta.json \
    --expect-hash sha256:6632fe39d56f504080ba52e5a3d036889d283243cec8b55ae7d86c6a9cfd81ff
```

```
PASS  contract 6632fe39d56f owner signature: maya's signature verifies against webauthn:eyJhbGciOi03... , the key in the contract
PASS  public key maya: the contract names webauthn:eyJhbGciOi03... and the bundle's registry lists the same key
PASS  look 3 (L0003-775127c4): look 2 of 30 at 448 per arm: Flagsmith chance to win 99.99% against the signed boundary 99.95% (z 3.3034) -> win; guardrail ulysses_refund_request 87.53% chance worse against 99.69%: pass
PASS  outcome P-647536f160b7 confirmation: maya's signed tap verifies for ship_treatment
PASS  passkey counter maya: the authenticator keeps no signature counter (0 in all 2 assertion(s)); a cloned passkey would not show here
VERIFIED: all 21 checks passed
```

The replay is `data/replay-real-owner.jsonl`. `tests/test_real_owner.py` checks that maya's key and both owner signatures are `webauthn:`, then plays the trace through the real service and requires every event to reproduce: one confirm, one shipped flag, no mismatches.

```sh
uv run python scripts/judge_demo.py --replay data/replay-real-owner.jsonl
```

## What this does not show

- That the signer was a particular person. The service knows only that whoever held the enrolment link made the passkey, and that the same passkey signed. The attestation statement is not checked (docs/PASSKEYS.md).
- That the passkey is hardware-bound or unique. This Windows Hello passkey reports a signature counter of 0, so the counter check can detect no clone.
- Real traffic. The visitors were simulated, with a large effect (10% to 22%) chosen so the rule would fire in about ten minutes.
- An audit-log webhook. Without a public URL the run registered none. Deviations were still checked at every look and at execute.
- A deployment over https. The origin was `http://localhost`. A hosted service needs its own https origin and a fresh enrolment there.
- The page-open times come from the access log as the run script read it, not from a table the service keeps.
