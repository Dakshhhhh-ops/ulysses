// Ulysses signing surface: Ed25519 keys that never leave this browser.
// Keys are generated with WebCrypto as non-extractable and kept in IndexedDB
// under the signer's name. Only the public key and signatures are sent.

const KEY_DB = "ulysses-signing-keys";

function openDb() {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(KEY_DB, 1);
    req.onupgradeneeded = () => req.result.createObjectStore("keys");
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

async function idbDo(mode, fn) {
  const db = await openDb();
  return new Promise((resolve, reject) => {
    const store = db.transaction("keys", mode).objectStore("keys");
    const req = fn(store);
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

const b64 = (buf) => btoa(String.fromCharCode(...new Uint8Array(buf)));

export function webCryptoReady() {
  return !!(window.crypto && crypto.subtle && window.indexedDB && window.isSecureContext);
}

export async function keyNames() {
  try { return await idbDo("readonly", (s) => s.getAllKeys()); } catch { return []; }
}

export async function publicKeyOf(name) {
  const kp = await idbDo("readonly", (s) => s.get(name));
  if (!kp) return null;
  const raw = await crypto.subtle.exportKey("raw", kp.publicKey);
  return "ed25519:" + b64(raw);
}

export async function createKey(name) {
  const kp = await crypto.subtle.generateKey({ name: "Ed25519" }, false, ["sign", "verify"]);
  await idbDo("readwrite", (s) => s.put(kp, name));
  return publicKeyOf(name);
}

export async function signText(name, text) {
  const kp = await idbDo("readonly", (s) => s.get(name));
  if (!kp) throw new Error(`This browser holds no signing key for ${name}. Open your enrolment link first.`);
  const sig = await crypto.subtle.sign({ name: "Ed25519" }, kp.privateKey, new TextEncoder().encode(text));
  return b64(sig);
}

export async function postJson(url, body) {
  const r = await fetch(url, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  let data = null;
  try { data = await r.json(); } catch { data = { detail: r.statusText }; }
  if (!r.ok) {
    const msg = data && (data.detail || data.error) ? (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail)) : r.statusText;
    throw new Error(msg);
  }
  return data;
}

export function say(el, text, kind = "info") {
  el.textContent = text;
  el.dataset.kind = kind;
  el.hidden = false;
}

// ---- Passkeys (WebAuthn): Touch ID, Windows Hello, a phone or a security key ------------------------
// A passkey cannot sign arbitrary text, so the text goes in as the challenge: SHA-256 of exactly the
// bytes an Ed25519 key would sign. The service and `ulysses verify` check that (ulysses/passkey.py).

const b64u = (buf) => b64(buf).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
const unb64u = (s) => Uint8Array.from(atob(s.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((s.length + 3) % 4)),
  (c) => c.charCodeAt(0));
const sha256 = async (text) => new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text)));

export function passkeyReady() {
  return !!(window.PublicKeyCredential && navigator.credentials && window.isSecureContext && crypto.subtle);
}

export function isPasskey(key) {
  return typeof key === "string" && key.startsWith("webauthn:");
}

export function passkeyInfo(key) {
  return JSON.parse(new TextDecoder().decode(unb64u(key.slice("webauthn:".length))));
}

export async function createPasskey(name, token) {
  const cred = await navigator.credentials.create({ publicKey: {
    rp: { id: location.hostname, name: "Ulysses" },
    user: { id: crypto.getRandomValues(new Uint8Array(16)), name, displayName: name },
    challenge: await sha256(`ulysses/v1/enrol-passkey\n${token}`),
    pubKeyCredParams: [{ type: "public-key", alg: -7 }, { type: "public-key", alg: -8 }, { type: "public-key", alg: -257 }],
    authenticatorSelection: { residentKey: "preferred", userVerification: "required" },
    attestation: "none",
    timeout: 120000,
  } });
  return { attestation_object: b64u(cred.response.attestationObject), client_data_json: b64u(cred.response.clientDataJSON) };
}

export async function signWithPasskey(key, text) {
  const info = passkeyInfo(key);
  if (info.origin !== location.origin) {
    throw new Error(`This passkey was enrolled on ${info.origin}; open this page there to sign with it.`);
  }
  const cred = await navigator.credentials.get({ publicKey: {
    challenge: await sha256(text),
    rpId: info.rp_id,
    allowCredentials: [{ type: "public-key", id: unb64u(info.cred_id) }],
    userVerification: "required",
    timeout: 120000,
  } });
  const r = cred.response;
  const body = JSON.stringify({ authenticatorData: b64u(r.authenticatorData), clientDataJSON: b64u(r.clientDataJSON),
    signature: b64u(r.signature) });
  return "webauthn:" + b64u(new TextEncoder().encode(body));
}

export function passkeyLabel(key) {
  try {
    const i = passkeyInfo(key);
    const alg = { "-7": "ES256", "-8": "EdDSA", "-257": "RS256" }[String(i.alg)] || String(i.alg);
    return `passkey ${alg} ${i.cred_id.slice(0, 8)}…${i.cred_id.slice(-8)} on ${i.rp_id}`;
  } catch { return "passkey"; }
}
