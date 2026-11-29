/* Ulysses decision-bundle verifier, in the browser.
 *
 * A second, independent implementation of `ulysses verify --bundle` (src/ulysses/verify.py) that runs with no
 * server, no Flagsmith and no network: the bundle's contract TOML is parsed and validated, put in canonical form
 * and hashed with SHA-256; the Ed25519 signatures on each contract and on the owner's tap are checked; every look
 * is re-evaluated from Flagsmith's recorded numbers with the signed Lan-DeMets O'Brien-Fleming rule (the
 * boundary is recomputed by the same numerical integration as boundary.py); and the hash Flagsmith's hypothesis
 * names is matched against the contract text. It prints the same lines and the same verdict as the Python
 * verifier. tests/test_verify_page.py runs this file under Node over every committed data/verify-*.json and a
 * set of tampered copies and requires the two to agree.
 *
 * Plain script, no imports: the static page inlines it, Node loads it with vm. Everything it exports is on
 * globalThis.UlyssesVerify. The Ed25519 fallback, SHA-256, SHA-512, TOML reader and the statistics are written
 * here from their specifications (FIPS 180-4, RFC 8032, TOML 1.0) and are under this project's licence.
 */
(function (root) {
  "use strict";

  // ======================================================================== Python-compatible values
  // JSON and TOML numbers are read with a marker on their container saying which ones were written as floats,
  // because Python's canonical JSON writes 1.0 and 1 differently and the hash depends on it.
  const FLOATS = Symbol("floats");

  function markFloat(container, key) {
    if (!container[FLOATS]) Object.defineProperty(container, FLOATS, { value: new Set(), enumerable: false });
    container[FLOATS].add(String(key));
  }
  function unmarkFloat(container, key) {
    if (container[FLOATS]) container[FLOATS].delete(String(key));
  }
  function isFloatAt(container, key) {
    return !!(container && container[FLOATS] && container[FLOATS].has(String(key)));
  }
  // A Python int: a number not written as a float (bool is not an int here, as in verify._shape_problem).
  function isPyInt(container, key) {
    const v = container[key];
    return typeof v === "number" && Number.isInteger(v) && !isFloatAt(container, key);
  }

  class PyError extends Error {
    constructor(kind, msg) { super(msg); this.kind = kind; }
  }

  function pyFloatRepr(x) {
    if (!Number.isFinite(x)) {
      if (Number.isNaN(x)) return "nan";
      return x > 0 ? "inf" : "-inf";
    }
    if (x === 0) return Object.is(x, -0) ? "-0.0" : "0.0";
    const neg = x < 0;
    const e = Math.abs(x).toExponential(); // shortest round-trip digits
    const [mant, expS] = e.split("e");
    const digits = mant.replace(".", "");
    const exp = parseInt(expS, 10);
    let out;
    if (exp < -4 || exp >= 16) {
      out = digits[0] + (digits.length > 1 ? "." + digits.slice(1) : "") + "e" + (exp < 0 ? "-" : "+")
        + String(Math.abs(exp)).padStart(2, "0");
    } else if (exp >= 0) {
      if (digits.length <= exp + 1) out = digits + "0".repeat(exp + 1 - digits.length) + ".0";
      else out = digits.slice(0, exp + 1) + "." + digits.slice(exp + 1);
    } else {
      out = "0." + "0".repeat(-exp - 1) + digits;
    }
    return (neg ? "-" : "") + out;
  }

  // f"{x:.{n}f}": correctly rounded, half to even on an exact tie (toFixed breaks ties upwards).
  function pyFixed(x, n) {
    if (!Number.isFinite(x)) return pyFloatRepr(x);
    const s = x.toFixed(n);
    if (Math.abs(x) >= 1e21) return s;
    const exact = Math.abs(x).toFixed(100);
    const dot = exact.indexOf(".");
    if (/^50*$/.test(exact.slice(dot + 1 + n))) {
      // an exact tie: Python rounds half to even, toFixed rounds it away from zero
      const kept = exact.slice(0, n ? dot + 1 + n : dot);
      if (parseInt(kept[kept.length - 1], 10) % 2 === 0) return (x < 0 ? "-" : "") + kept;
    }
    return s;
  }
  function pyRound(x, n) { return parseFloat(pyFixed(x, n)); }

  function pyReprStr(s) {
    let q = "'";
    if (s.includes("'") && !s.includes('"')) q = '"';
    let out = "";
    for (const ch of s) {
      const c = ch.codePointAt(0);
      if (ch === "\\") out += "\\\\";
      else if (ch === q) out += "\\" + q;
      else if (ch === "\n") out += "\\n";
      else if (ch === "\r") out += "\\r";
      else if (ch === "\t") out += "\\t";
      else if (c < 0x20 || c === 0x7f) out += "\\x" + c.toString(16).padStart(2, "0");
      else out += ch;
    }
    return q + out + q;
  }
  // repr() of a JSON value; `isFloat` says a number was written as a float.
  function pyRepr(v, isFloat) {
    if (v === null || v === undefined) return "None";
    if (v === true) return "True";
    if (v === false) return "False";
    if (typeof v === "number") return isFloat || !Number.isInteger(v) ? pyFloatRepr(v) : String(v);
    if (typeof v === "string") return pyReprStr(v);
    if (Array.isArray(v)) return "[" + v.map((x, i) => pyRepr(x, isFloatAt(v, i))).join(", ") + "]";
    return "{" + Object.keys(v).map((k) => pyReprStr(k) + ": " + pyRepr(v[k], isFloatAt(v, k))).join(", ") + "}";
  }
  // str() of a value inside an f-string.
  function pyStr(v, isFloat) { return typeof v === "string" ? v : pyRepr(v, isFloat); }
  function pyTruthy(v) {
    if (v === null || v === undefined || v === false || v === 0 || v === "") return false;
    if (Array.isArray(v)) return v.length > 0;
    if (typeof v === "object") return Object.keys(v).length > 0;
    return true;
  }
  function pyTypeName(v) {
    if (v === null || v === undefined) return "NoneType";
    if (typeof v === "boolean") return "bool";
    if (typeof v === "number") return Number.isInteger(v) ? "int" : "float";
    if (typeof v === "string") return "str";
    if (Array.isArray(v)) return "list";
    return "dict";
  }
  // Python == for JSON scalars (True == 1, 1 == 1.0).
  function pyEq(a, b) {
    if (a === undefined) a = null;
    if (b === undefined) b = null;
    const num = (x) => (typeof x === "boolean" ? (x ? 1 : 0) : x);
    if ((typeof a === "number" || typeof a === "boolean") && (typeof b === "number" || typeof b === "boolean")) {
      return num(a) === num(b);
    }
    if (a === null || b === null) return a === b;
    if (typeof a !== typeof b) return false;
    if (typeof a !== "object") return a === b;
    return canonicalJSON(a) === canonicalJSON(b);
  }
  function requireNumber(v, what) {
    if (v !== null && v !== undefined && (typeof v !== "number" || typeof v === "boolean")) {
      throw new PyError("TypeError", `${what}: must be real number, not ${pyTypeName(v)}`);
    }
  }

  // ======================================================================== JSON with float markers
  function parseJSON(text) {
    let i = 0;
    const ws = () => { while (i < text.length && " \t\n\r".includes(text[i])) i++; };
    const fail = (m) => { throw new PyError("JSONDecodeError", `${m} at char ${i}`); };
    function value(container, key) {
      ws();
      const ch = text[i];
      if (ch === "{") {
        i++; const obj = {}; ws();
        if (text[i] === "}") { i++; return obj; }
        for (;;) {
          ws(); if (text[i] !== '"') fail("expecting property name");
          const k = str(); ws(); if (text[i] !== ":") fail("expecting ':'"); i++;
          obj[k] = value(obj, k); ws();
          if (text[i] === ",") { i++; continue; }
          if (text[i] === "}") { i++; return obj; }
          fail("expecting ',' or '}'");
        }
      }
      if (ch === "[") {
        i++; const arr = []; ws();
        if (text[i] === "]") { i++; return arr; }
        for (;;) {
          arr.push(value(arr, arr.length)); ws();
          if (text[i] === ",") { i++; continue; }
          if (text[i] === "]") { i++; return arr; }
          fail("expecting ',' or ']'");
        }
      }
      if (ch === '"') return str();
      if (text.startsWith("true", i)) { i += 4; return true; }
      if (text.startsWith("false", i)) { i += 5; return false; }
      if (text.startsWith("null", i)) { i += 4; return null; }
      if (text.startsWith("NaN", i)) { i += 3; markFloat(container, key); return NaN; }
      if (text.startsWith("Infinity", i)) { i += 8; markFloat(container, key); return Infinity; }
      if (text.startsWith("-Infinity", i)) { i += 9; markFloat(container, key); return -Infinity; }
      const m = /^-?(?:0|[1-9]\d*)(\.\d+)?([eE][-+]?\d+)?/.exec(text.slice(i, i + 400));
      if (!m) fail("expecting value");
      i += m[0].length;
      if (m[1] || m[2]) markFloat(container, key);
      return Number(m[0]);
    }
    function str() {
      i++; let out = "";
      for (;;) {
        if (i >= text.length) fail("unterminated string");
        const ch = text[i];
        if (ch === '"') { i++; return out; }
        if (ch === "\\") {
          const e = text[i + 1];
          const map = { '"': '"', "\\": "\\", "/": "/", b: "\b", f: "\f", n: "\n", r: "\r", t: "\t" };
          if (e in map) { out += map[e]; i += 2; continue; }
          if (e === "u") {
            const h = text.slice(i + 2, i + 6);
            if (!/^[0-9a-fA-F]{4}$/.test(h)) fail("invalid \\u escape");
            out += String.fromCharCode(parseInt(h, 16)); i += 6; continue;
          }
          fail("invalid escape");
        }
        if (ch.charCodeAt(0) < 0x20) fail("invalid control character");
        out += ch; i++;
      }
    }
    const holder = {};
    const v = value(holder, "v");
    ws();
    if (i !== text.length) fail("extra data");
    return v;
  }

  // ======================================================================== canonical JSON (canonical.py)
  function canonicalJSON(value) {
    function enc(v, isFloat) {
      if (v === null || v === undefined) return "null";
      if (v === true) return "true";
      if (v === false) return "false";
      if (typeof v === "number") {
        if (!Number.isFinite(v)) throw new PyError("ValueError", "Out of range float values are not JSON compliant");
        if (isFloat || !Number.isInteger(v)) return v === 0 ? "0.0" : pyFloatRepr(v);
        return String(v);
      }
      if (typeof v === "string") return JSON.stringify(v);
      if (Array.isArray(v)) return "[" + v.map((x, i) => enc(x, isFloatAt(v, i))).join(",") + "]";
      const keys = Object.keys(v).sort(cmpCodePoints);
      return "{" + keys.map((k) => JSON.stringify(k) + ":" + enc(v[k], isFloatAt(v, k))).join(",") + "}";
    }
    return enc(value, false);
  }
  function cmpCodePoints(a, b) {
    const A = Array.from(a), B = Array.from(b);
    for (let i = 0; i < Math.min(A.length, B.length); i++) {
      const x = A[i].codePointAt(0), y = B[i].codePointAt(0);
      if (x !== y) return x - y;
    }
    return A.length - B.length;
  }
  const utf8 = (s) => new TextEncoder().encode(s);
  function contentHash(value) { return "sha256:" + hex(sha256(utf8(canonicalJSON(value)))); }
  function shortHash(h, n = 12) { return String(h).replace(/^sha256:/, "").slice(0, n); }

  // ======================================================================== SHA-256, SHA-512 (FIPS 180-4)
  const K256 = new Uint32Array([
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5, 0xd807aa98,
    0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786,
    0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8,
    0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13,
    0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819,
    0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a,
    0x5b9cca4f, 0x682e6ff3, 0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7,
    0xc67178f2]);
  function sha256(bytes) {
    const len = bytes.length;
    const padLen = ((len + 9 + 63) >> 6) << 6;
    const buf = new Uint8Array(padLen);
    buf.set(bytes); buf[len] = 0x80;
    const bits = len * 8;
    const dv = new DataView(buf.buffer);
    dv.setUint32(padLen - 4, bits >>> 0); dv.setUint32(padLen - 8, Math.floor(bits / 0x100000000));
    const H = new Uint32Array([0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c,
      0x1f83d9ab, 0x5be0cd19]);
    const W = new Uint32Array(64);
    const rotr = (x, n) => (x >>> n) | (x << (32 - n));
    for (let off = 0; off < padLen; off += 64) {
      for (let t = 0; t < 16; t++) W[t] = dv.getUint32(off + 4 * t);
      for (let t = 16; t < 64; t++) {
        const s0 = rotr(W[t - 15], 7) ^ rotr(W[t - 15], 18) ^ (W[t - 15] >>> 3);
        const s1 = rotr(W[t - 2], 17) ^ rotr(W[t - 2], 19) ^ (W[t - 2] >>> 10);
        W[t] = (W[t - 16] + s0 + W[t - 7] + s1) >>> 0;
      }
      let [a, b, c, d, e, f, g, h] = H;
      for (let t = 0; t < 64; t++) {
        const S1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
        const ch = (e & f) ^ (~e & g);
        const t1 = (h + S1 + ch + K256[t] + W[t]) >>> 0;
        const S0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
        const mj = (a & b) ^ (a & c) ^ (b & c);
        const t2 = (S0 + mj) >>> 0;
        h = g; g = f; f = e; e = (d + t1) >>> 0; d = c; c = b; b = a; a = (t1 + t2) >>> 0;
      }
      H[0] += a; H[1] += b; H[2] += c; H[3] += d; H[4] += e; H[5] += f; H[6] += g; H[7] += h;
    }
    const out = new Uint8Array(32);
    const odv = new DataView(out.buffer);
    for (let i = 0; i < 8; i++) odv.setUint32(4 * i, H[i]);
    return out;
  }
  const K512 = [
    "428a2f98d728ae22", "7137449123ef65cd", "b5c0fbcfec4d3b2f", "e9b5dba58189dbbc", "3956c25bf348b538",
    "59f111f1b605d019", "923f82a4af194f9b", "ab1c5ed5da6d8118", "d807aa98a3030242", "12835b0145706fbe",
    "243185be4ee4b28c", "550c7dc3d5ffb4e2", "72be5d74f27b896f", "80deb1fe3b1696b1", "9bdc06a725c71235",
    "c19bf174cf692694", "e49b69c19ef14ad2", "efbe4786384f25e3", "0fc19dc68b8cd5b5", "240ca1cc77ac9c65",
    "2de92c6f592b0275", "4a7484aa6ea6e483", "5cb0a9dcbd41fbd4", "76f988da831153b5", "983e5152ee66dfab",
    "a831c66d2db43210", "b00327c898fb213f", "bf597fc7beef0ee4", "c6e00bf33da88fc2", "d5a79147930aa725",
    "06ca6351e003826f", "142929670a0e6e70", "27b70a8546d22ffc", "2e1b21385c26c926", "4d2c6dfc5ac42aed",
    "53380d139d95b3df", "650a73548baf63de", "766a0abb3c77b2a8", "81c2c92e47edaee6", "92722c851482353b",
    "a2bfe8a14cf10364", "a81a664bbc423001", "c24b8b70d0f89791", "c76c51a30654be30", "d192e819d6ef5218",
    "d69906245565a910", "f40e35855771202a", "106aa07032bbd1b8", "19a4c116b8d2d0c8", "1e376c085141ab53",
    "2748774cdf8eeb99", "34b0bcb5e19b48a8", "391c0cb3c5c95a63", "4ed8aa4ae3418acb", "5b9cca4f7763e373",
    "682e6ff3d6b2b8a3", "748f82ee5defb2fc", "78a5636f43172f60", "84c87814a1f0ab72", "8cc702081a6439ec",
    "90befffa23631e28", "a4506cebde82bde9", "bef9a3f7b2c67915", "c67178f2e372532b", "ca273eceea26619c",
    "d186b8c721c0c207", "eada7dd6cde0eb1e", "f57d4f7fee6ed178", "06f067aa72176fba", "0a637dc5a2c898a6",
    "113f9804bef90dae", "1b710b35131c471b", "28db77f523047d84", "32caab7b40c72493", "3c9ebe0a15c9bebc",
    "431d67c49c100d4c", "4cc5d4becb3e42b6", "597f299cfc657e2a", "5fcb6fab3ad6faec", "6c44198c4a475817"]
    .map((h) => BigInt("0x" + h));
  function sha512(bytes) {
    const M = (1n << 64n) - 1n;
    const rotr = (x, n) => ((x >> n) | (x << (64n - n))) & M;
    const len = bytes.length;
    const padLen = ((len + 17 + 127) >> 7) << 7;
    const buf = new Uint8Array(padLen);
    buf.set(bytes); buf[len] = 0x80;
    let bits = BigInt(len) * 8n;
    for (let i = 0; i < 16; i++) { buf[padLen - 1 - i] = Number(bits & 0xffn); bits >>= 8n; }
    const H = ["6a09e667f3bcc908", "bb67ae8584caa73b", "3c6ef372fe94f82b", "a54ff53a5f1d36f1", "510e527fade682d1",
      "9b05688c2b3e6c1f", "1f83d9abfb41bd6b", "5be0cd19137e2179"].map((h) => BigInt("0x" + h));
    const W = new Array(80);
    for (let off = 0; off < padLen; off += 128) {
      for (let t = 0; t < 16; t++) {
        let w = 0n;
        for (let j = 0; j < 8; j++) w = (w << 8n) | BigInt(buf[off + 8 * t + j]);
        W[t] = w;
      }
      for (let t = 16; t < 80; t++) {
        const s0 = rotr(W[t - 15], 1n) ^ rotr(W[t - 15], 8n) ^ (W[t - 15] >> 7n);
        const s1 = rotr(W[t - 2], 19n) ^ rotr(W[t - 2], 61n) ^ (W[t - 2] >> 6n);
        W[t] = (W[t - 16] + s0 + W[t - 7] + s1) & M;
      }
      let [a, b, c, d, e, f, g, h] = H;
      for (let t = 0; t < 80; t++) {
        const S1 = rotr(e, 14n) ^ rotr(e, 18n) ^ rotr(e, 41n);
        const ch = (e & f) ^ (~e & M & g);
        const t1 = (h + S1 + ch + K512[t] + W[t]) & M;
        const S0 = rotr(a, 28n) ^ rotr(a, 34n) ^ rotr(a, 39n);
        const mj = (a & b) ^ (a & c) ^ (b & c);
        const t2 = (S0 + mj) & M;
        h = g; g = f; f = e; e = (d + t1) & M; d = c; c = b; b = a; a = (t1 + t2) & M;
      }
      H[0] = (H[0] + a) & M; H[1] = (H[1] + b) & M; H[2] = (H[2] + c) & M; H[3] = (H[3] + d) & M;
      H[4] = (H[4] + e) & M; H[5] = (H[5] + f) & M; H[6] = (H[6] + g) & M; H[7] = (H[7] + h) & M;
    }
    const out = new Uint8Array(64);
    for (let i = 0; i < 8; i++) {
      let v = H[i];
      for (let j = 7; j >= 0; j--) { out[8 * i + j] = Number(v & 0xffn); v >>= 8n; }
    }
    return out;
  }
  function hex(bytes) { return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join(""); }

  // ======================================================================== base64 (strict, as b64decode(validate=True))
  const B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  function b64decode(s) {
    if (typeof s !== "string" || !/^[A-Za-z0-9+/]*={0,2}$/.test(s) || s.length % 4 !== 0) return null;
    const clean = s.replace(/=+$/, "");
    if (s.length - clean.length > 0 && clean.length % 4 < 2) return null;
    const out = [];
    let acc = 0, nb = 0;
    for (const ch of clean) {
      acc = (acc << 6) | B64.indexOf(ch); nb += 6;
      if (nb >= 8) { nb -= 8; out.push((acc >> nb) & 0xff); }
    }
    return new Uint8Array(out);
  }

  // ======================================================================== Ed25519 verify (RFC 8032)
  const P = (1n << 255n) - 19n;
  const L = (1n << 252n) + 27742317777372353535851937790883648493n;
  const mod = (a, m = P) => { const r = a % m; return r >= 0n ? r : r + m; };
  function powmod(b, e, m = P) {
    let r = 1n; b = mod(b, m);
    while (e > 0n) { if (e & 1n) r = (r * b) % m; b = (b * b) % m; e >>= 1n; }
    return r;
  }
  const inv = (a) => powmod(a, P - 2n);
  const D = mod(-121665n * inv(121666n));
  const SQRTM1 = powmod(2n, (P - 1n) / 4n);
  const D2 = mod(2n * D);
  function bytesToBig(b) { let r = 0n; for (let i = b.length - 1; i >= 0; i--) r = (r << 8n) | BigInt(b[i]); return r; }
  function bigToBytes32(n) { const o = new Uint8Array(32); for (let i = 0; i < 32; i++) { o[i] = Number(n & 0xffn); n >>= 8n; } return o; }
  // Points in extended coordinates (X, Y, Z, T), x = X/Z, y = Y/Z, xy = T/Z.
  function padd(p, q) {
    const A = mod((p[1] - p[0]) * (q[1] - q[0])), B = mod((p[1] + p[0]) * (q[1] + q[0]));
    const C = mod(p[3] * D2 * q[3]), Dd = mod(p[2] * 2n * q[2]);
    const E = B - A, F = Dd - C, G = Dd + C, H = B + A;
    return [mod(E * F), mod(G * H), mod(F * G), mod(E * H)];
  }
  function pmul(p, n) {
    let r = [0n, 1n, 1n, 0n];
    let q = p;
    while (n > 0n) { if (n & 1n) r = padd(r, q); q = padd(q, q); n >>= 1n; }
    return r;
  }
  function pencode(p) {
    const zi = inv(p[2]);
    const x = mod(p[0] * zi), y = mod(p[1] * zi);
    const b = bigToBytes32(y);
    if (x & 1n) b[31] |= 0x80;
    return b;
  }
  function pdecode(b) {
    if (b.length !== 32) return null;
    const c = b.slice(); const sign = c[31] >> 7; c[31] &= 0x7f;
    const y = bytesToBig(c);
    if (y >= P) return null;
    const y2 = mod(y * y);
    const u = mod(y2 - 1n), v = mod(D * y2 + 1n);
    let x = mod(u * powmod(v, 3n) * powmod(mod(u * powmod(v, 7n)), (P - 5n) / 8n));
    const vx2 = mod(v * x * x);
    if (vx2 !== u) {
      if (vx2 === mod(-u)) x = mod(x * SQRTM1);
      else return null;
    }
    if (x === 0n && sign) return null;
    if (Number(x & 1n) !== sign) x = mod(-x);
    return [x, y, 1n, mod(x * y)];
  }
  const BASE = (() => {
    const y = mod(4n * inv(5n));
    const b = bigToBytes32(y);
    return pdecode(b);
  })();
  function ed25519VerifyPure(pub, msg, sig) {
    if (pub.length !== 32 || sig.length !== 64) return false;
    const A = pdecode(pub);
    if (!A) return false;
    const Rb = sig.slice(0, 32);
    const S = bytesToBig(sig.slice(32));
    if (S >= L) return false;
    const hin = new Uint8Array(64 + msg.length);
    hin.set(Rb); hin.set(pub, 32); hin.set(msg, 64);
    const k = mod(bytesToBig(sha512(hin)), L);
    const negA = [mod(-A[0]), A[1], A[2], mod(-A[3])];
    const Rcheck = padd(pmul(BASE, S), pmul(negA, k));
    const enc = pencode(Rcheck);
    for (let i = 0; i < 32; i++) if (enc[i] !== Rb[i]) return false;
    return true;
  }

  let webcryptoEd25519 = null; // null: not tried; true / false
  async function webcryptoAvailable() {
    if (webcryptoEd25519 !== null) return webcryptoEd25519;
    try {
      const subtle = root.crypto && root.crypto.subtle;
      if (!subtle) { webcryptoEd25519 = false; return false; }
      // RFC 8032 test 1: an empty message.
      const pub = hexToBytes("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a");
      const sig = hexToBytes("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b");
      const key = await subtle.importKey("raw", pub, { name: "Ed25519" }, false, ["verify"]);
      webcryptoEd25519 = (await subtle.verify({ name: "Ed25519" }, key, sig, new Uint8Array(0))) === true;
    } catch (e) {
      webcryptoEd25519 = false;
    }
    return webcryptoEd25519;
  }
  function hexToBytes(h) { const o = new Uint8Array(h.length / 2); for (let i = 0; i < o.length; i++) o[i] = parseInt(h.substr(2 * i, 2), 16); return o; }

  const KEY_PREFIX = "ed25519:";
  class SignatureError extends Error {}
  function decodePublic(text) {
    if (isPasskey(text)) return decodePasskey(text); // signing.decode_public: a passkey is validated in full
    if (typeof text !== "string" || !text.startsWith(KEY_PREFIX)) {
      throw new SignatureError(`public key must start with ${pyReprStr(KEY_PREFIX)}`);
    }
    const raw = b64decode(text.slice(KEY_PREFIX.length));
    if (raw === null) throw new SignatureError("not a valid Ed25519 public key: invalid base64");
    if (raw.length !== 32) throw new SignatureError("not a valid Ed25519 public key: An Ed25519 public key is 32 bytes long");
    return raw;
  }
  // signing.verify: throws SignatureError with the same messages.
  async function sigVerify(engine, publicKey, msg, signatureB64) {
    if (isPasskey(publicKey)) { await verifyAssertion(engine, publicKey, msg, signatureB64); return; }
    const pub = decodePublic(publicKey);
    const sig = b64decode(signatureB64);
    if (sig === null) throw new SignatureError("signature is not valid base64");
    if (sig.length !== 64) throw new SignatureError("an Ed25519 signature is 64 bytes");
    let ok;
    if (engine === "webcrypto") {
      try {
        const key = await root.crypto.subtle.importKey("raw", pub, { name: "Ed25519" }, false, ["verify"]);
        ok = await root.crypto.subtle.verify({ name: "Ed25519" }, key, sig, msg);
      } catch (e) {
        ok = false;
      }
    } else {
      ok = ed25519VerifyPure(pub, msg, sig);
    }
    if (!ok) throw new SignatureError("signature does not match");
  }
  async function sigIsValid(engine, publicKey, msg, signatureB64) {
    try { await sigVerify(engine, publicKey, msg, signatureB64); return true; } catch (e) {
      if (e instanceof SignatureError) return false;
      throw e;
    }
  }

  // ======================================================================== passkeys (WebAuthn), as passkey.py
  // A webauthn: key is base64url canonical JSON {alg, cose, cred_id, origin, rp_id, v}; a webauthn: signature is
  // base64url JSON {authenticatorData, clientDataJSON, signature}. The challenge is SHA-256 of the signed text.
  // ES256 and RS256 go to WebCrypto with the "webcrypto" engine and to the code below with "pure"; EdDSA follows
  // the Ed25519 engine.
  const PK_PREFIX = "webauthn:";
  const ALG_ES256 = -7, ALG_EDDSA = -8, ALG_RS256 = -257;
  const FLAG_UP = 0x01, FLAG_UV = 0x04, FLAG_AT = 0x40, FLAG_ED = 0x80;
  const B64U = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
  function isPasskey(k) { return typeof k === "string" && k.startsWith(PK_PREFIX); }

  function b64u(bytes) {
    let out = "";
    for (let i = 0; i < bytes.length; i += 3) {
      const n = (bytes[i] << 16) | ((bytes[i + 1] || 0) << 8) | (bytes[i + 2] || 0);
      const k = Math.min(3, bytes.length - i) + 1;
      for (let j = 0; j < k; j++) out += B64U[(n >> (18 - 6 * j)) & 63];
    }
    return out;
  }
  // passkey.unb64u: unpadded base64url, same messages
  function unb64u(text) {
    if (typeof text !== "string") throw new SignatureError("expected a base64url string");
    for (const ch of text) if (!B64U.includes(ch)) throw new SignatureError("not base64url (unpadded)");
    if (text.length % 4 === 1) {
      throw new SignatureError(`not base64url: Invalid base64-encoded string: number of data characters (${text.length}) cannot be 1 more than a multiple of 4`);
    }
    const out = [];
    let acc = 0, nb = 0;
    for (const ch of text) {
      acc = ((acc << 6) | B64U.indexOf(ch)) & 0xffffff; nb += 6;
      if (nb >= 8) { nb -= 8; out.push((acc >> nb) & 0xff); }
    }
    return new Uint8Array(out);
  }
  function bytesEq(a, b) {
    if (a.length !== b.length) return false;
    for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return false;
    return true;
  }
  function concatBytes(a, b) { const o = new Uint8Array(a.length + b.length); o.set(a, 0); o.set(b, a.length); return o; }
  function bytesToBigBE(b) { let r = 0n; for (const x of b) r = (r << 8n) | BigInt(x); return r; }
  function big32(n) { const o = new Uint8Array(32); for (let i = 31; i >= 0; i--) { o[i] = Number(n & 0xffn); n >>= 8n; } return o; }
  function decodeUtf8Strict(bytes) {
    try { return new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes); } catch (e) { return null; }
  }
  // json.loads on bytes: any failure is "not JSON"; numbers keep their float markers.
  function jsonOrNull(bytes) {
    const text = decodeUtf8Strict(bytes);
    if (text === null) return { ok: false };
    try { return { ok: true, value: parseJSON(text) }; } catch (e) { return { ok: false }; }
  }
  const isDict = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
  // json.dumps(s, ensure_ascii=True)
  function pyJsonStr(s) { return JSON.stringify(s).replace(/[\u0080-￿]/g, (c) => "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0")); }

  // ---- a minimal CBOR reader (passkey.cbor_decode): definite lengths, ints, strings, arrays, maps, simple values
  function cborDecode(data, pos, depth) {
    if (depth > 16) throw new SignatureError("CBOR nested too deeply");
    if (pos >= data.length) throw new SignatureError("CBOR ends early");
    const ib = data[pos];
    const major = ib >> 5, info = ib & 0x1f;
    pos += 1;
    let arg;
    if (info < 24) arg = info;
    else if (info >= 24 && info <= 27) {
      const n = 1 << (info - 24);
      if (pos + n > data.length) throw new SignatureError("CBOR ends early");
      let a = 0n;
      for (let i = 0; i < n; i++) a = (a << 8n) | BigInt(data[pos + i]);
      pos += n;
      arg = a <= BigInt(Number.MAX_SAFE_INTEGER) ? Number(a) : a;
    } else throw new SignatureError("indefinite-length or reserved CBOR item");
    if (major === 0) return [arg, pos];
    if (major === 1) return [typeof arg === "bigint" ? -1n - arg : -1 - arg, pos];
    if (major === 2 || major === 3) {
      if (typeof arg === "bigint" || pos + arg > data.length) throw new SignatureError("CBOR string runs past the end");
      const raw = data.slice(pos, pos + arg);
      pos += arg;
      if (major === 2) return [{ bytes: raw }, pos];
      const t = decodeUtf8Strict(raw);
      if (t === null) throw new SignatureError("CBOR text is not UTF-8");
      return [t, pos];
    }
    if (major === 4) {
      const out = [];
      for (let i = 0; i < arg; i++) { const [v, p] = cborDecode(data, pos, depth + 1); out.push(v); pos = p; }
      return [out, pos];
    }
    if (major === 5) {
      const m = new Map();
      for (let i = 0; i < arg; i++) {
        const [k, p] = cborDecode(data, pos, depth + 1);
        if (Array.isArray(k) || k instanceof Map) throw new SignatureError("CBOR map key must be an integer or string");
        const [v, p2] = cborDecode(data, p, depth + 1);
        pos = p2;
        const kk = cborKey(k);
        if (m.has(kk)) throw new SignatureError("CBOR map repeats a key");
        m.set(kk, v);
      }
      return [m, pos];
    }
    if (major === 7 && (info === 20 || info === 21 || info === 22)) return [{ 20: false, 21: true, 22: null }[info], pos];
    throw new SignatureError(`unsupported CBOR item (major type ${major})`);
  }
  // Python dict keys: True == 1 and False == 0; bytes and str differ.
  function cborKey(k) {
    if (k === true) return "i:1";
    if (k === false) return "i:0";
    if (k === null) return "n:";
    if (typeof k === "number" || typeof k === "bigint") return "i:" + String(k);
    if (typeof k === "string") return "s:" + k;
    return "b:" + hex(k.bytes);
  }
  function cborLoads(data) {
    const [v, end] = cborDecode(data, 0, 0);
    if (end !== data.length) throw new SignatureError("trailing bytes after CBOR item");
    return v;
  }
  const cget = (m, k) => (m.has(cborKey(k)) ? m.get(cborKey(k)) : null);
  const isBytes = (v) => !!(v && v.bytes instanceof Uint8Array);
  const cborInt = (v) => (v === true ? 1 : v === false ? 0 : v);

  // ---- P-256 ECDSA (FIPS 186-4), used by the "pure" engine and to validate COSE points
  const P256 = {
    p: 0xffffffff00000001000000000000000000000000ffffffffffffffffffffffffn,
    a: 0xffffffff00000001000000000000000000000000fffffffffffffffffffffffcn,
    b: 0x5ac635d8aa3a93e7b3ebbd55769886bc651d06b0cc53b0f63bce3c3e27d2604bn,
    n: 0xffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551n,
    gx: 0x6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296n,
    gy: 0x4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5n,
  };
  const bmod = (x, m) => { const r = x % m; return r < 0n ? r + m : r; };
  function binv(x, m) {
    let a = bmod(x, m), b = m, u = 1n, v = 0n;
    while (a !== 0n) { const q = b / a; [a, b] = [b - q * a, a]; [u, v] = [v - q * u, u]; }
    return bmod(v, m);
  }
  function onP256(x, y) {
    const { p, a, b } = P256;
    return x < p && y < p && bmod(y * y - (x * x * x + a * x + b), p) === 0n;
  }
  function jdouble(P) {
    const { p } = P256;
    const [X, Y, Z] = P;
    if (Y === 0n || Z === 0n) return [0n, 1n, 0n];
    const YY = bmod(Y * Y, p), S = bmod(4n * X * YY, p), ZZ = bmod(Z * Z, p);
    const M = bmod(3n * (X - ZZ) * (X + ZZ), p);
    const X3 = bmod(M * M - 2n * S, p);
    return [X3, bmod(M * (S - X3) - 8n * YY * YY, p), bmod(2n * Y * Z, p)];
  }
  function jadd(P, Q) {
    const { p } = P256;
    if (P[2] === 0n) return Q;
    if (Q[2] === 0n) return P;
    const Z1Z1 = bmod(P[2] * P[2], p), Z2Z2 = bmod(Q[2] * Q[2], p);
    const U1 = bmod(P[0] * Z2Z2, p), U2 = bmod(Q[0] * Z1Z1, p);
    const S1 = bmod(P[1] * Q[2] * Z2Z2, p), S2 = bmod(Q[1] * P[2] * Z1Z1, p);
    if (U1 === U2) return S1 === S2 ? jdouble(P) : [0n, 1n, 0n];
    const H = bmod(U2 - U1, p), R = bmod(S2 - S1, p), HH = bmod(H * H, p), HHH = bmod(H * HH, p), V = bmod(U1 * HH, p);
    const X3 = bmod(R * R - HHH - 2n * V, p);
    return [X3, bmod(R * (V - X3) - S1 * HHH, p), bmod(P[2] * Q[2] * H, p)];
  }
  function jmul(P, k) {
    let R = [0n, 1n, 0n];
    for (let i = BigInt(k.toString(2).length) - 1n; i >= 0n; i--) {
      R = jdouble(R);
      if ((k >> i) & 1n) R = jadd(R, P);
    }
    return R;
  }
  function p256VerifyPure(x, y, digest, r, s) {
    const { n, p, gx, gy } = P256;
    if (r < 1n || r >= n || s < 1n || s >= n) return false;
    const e = bytesToBigBE(digest), w = binv(s, n);
    const X = jadd(jmul([gx, gy, 1n], bmod(e * w, n)), jmul([x, y, 1n], bmod(r * w, n)));
    if (X[2] === 0n) return false;
    const zi = binv(X[2], p);
    return bmod(bmod(X[0] * zi * zi, p), n) === r;
  }
  // A strict DER ECDSA-Sig-Value (OpenSSL re-encodes and compares), as [r, s]; null when it is not one.
  function derToRS(sig) {
    let i = 0;
    const len = () => {
      if (i >= sig.length) return -1;
      const b = sig[i++];
      if (b < 0x80) return b;
      if (b !== 0x81 || i >= sig.length) return -1;
      const l = sig[i++];
      return l < 0x80 ? -1 : l;
    };
    const int = () => {
      if (i >= sig.length || sig[i++] !== 0x02) return null;
      const l = len();
      if (l <= 0 || i + l > sig.length) return null;
      const v = sig.slice(i, i + l);
      i += l;
      if (v[0] & 0x80) return null;
      if (l > 1 && v[0] === 0 && !(v[1] & 0x80)) return null;
      return bytesToBigBE(v);
    };
    if (sig[i++] !== 0x30) return null;
    const total = len();
    if (total < 0 || i + total !== sig.length) return null;
    const r = int();
    if (r === null) return null;
    const s = int();
    if (s === null || i !== sig.length) return null;
    return [r, s];
  }

  // ---- RSASSA-PKCS1-v1_5 with SHA-256 (RFC 8017), used by the "pure" engine
  const SHA256_DIGESTINFO = hexToBytes("3031300d060960864801650304020105000420");
  function rsaVerifyPure(nb, eb, data, sig) {
    const n = bytesToBigBE(nb), e = bytesToBigBE(eb);
    const k = Math.ceil(n.toString(2).length / 8);
    if (sig.length !== k) return false;
    const s = bytesToBigBE(sig);
    if (s >= n) return false;
    let m = 1n, b = s, x = e;
    while (x > 0n) { if (x & 1n) m = (m * b) % n; b = (b * b) % n; x >>= 1n; }
    const em = new Uint8Array(k);
    for (let i = k - 1; i >= 0; i--) { em[i] = Number(m & 0xffn); m >>= 8n; }
    const t = concatBytes(SHA256_DIGESTINFO, sha256(data));
    if (k < t.length + 11) return false;
    const want = new Uint8Array(k);
    want[1] = 1;
    want.fill(0xff, 2, k - t.length - 1);
    want.set(t, k - t.length);
    return bytesEq(em, want);
  }

  // ---- COSE keys (passkey.cose_public_key)
  function cosePublicKey(cose) {
    const k = cborLoads(cose);
    if (!(k instanceof Map)) throw new SignatureError("COSE key is not a map");
    const kty = cborInt(cget(k, 1)), alg = cborInt(cget(k, 3));
    if (alg === ALG_ES256) {
      const x = cget(k, -2), y = cget(k, -3);
      if (kty !== 2 || cborInt(cget(k, -1)) !== 1 || !isBytes(x) || !isBytes(y) || x.bytes.length !== 32 || y.bytes.length !== 32) {
        throw new SignatureError("ES256 COSE key must be EC2 on P-256 with 32-byte x and y");
      }
      const X = bytesToBigBE(x.bytes), Y = bytesToBigBE(y.bytes);
      if (!onP256(X, Y)) throw new SignatureError("ES256 COSE key is not a point on P-256: Invalid EC key.");
      return { alg, x: x.bytes, y: y.bytes, X, Y };
    }
    if (alg === ALG_EDDSA) {
      const x = cget(k, -2);
      if (kty !== 1 || cborInt(cget(k, -1)) !== 6 || !isBytes(x) || x.bytes.length !== 32) {
        throw new SignatureError("EdDSA COSE key must be OKP on Ed25519 with a 32-byte x");
      }
      return { alg, x: x.bytes };
    }
    if (alg === ALG_RS256) {
      const n = cget(k, -1), e = cget(k, -2);
      if (kty !== 3 || !isBytes(n) || !isBytes(e) || n.bytes.length < 256) {
        throw new SignatureError("RS256 COSE key must be RSA with a modulus of at least 2048 bits");
      }
      const N = bytesToBigBE(n.bytes), E = bytesToBigBE(e.bytes);
      if (N < 3n || E < 3n || E >= N || (E & 1n) === 0n || (N & 1n) === 0n) {
        throw new SignatureError("RS256 COSE key is not a valid RSA key: invalid public numbers");
      }
      return { alg, n: n.bytes, e: e.bytes };
    }
    const shown = typeof alg === "bigint" ? alg.toString() : isBytes(alg) ? `b'${hex(alg.bytes)}'` : pyRepr(alg);
    throw new SignatureError(`unsupported COSE algorithm ${shown} (accepted: ES256, EdDSA, RS256)`);
  }

  // ---- urllib.parse.urlsplit, as much of it as passkey._check_origin reads
  function urlsplit(url) {
    let scheme = "", rest = url;
    const m = /^([A-Za-z][A-Za-z0-9+.-]*):/.exec(url);
    if (m) { scheme = m[1].toLowerCase(); rest = url.slice(m[0].length); }
    let netloc = "";
    if (rest.startsWith("//")) {
      const end = rest.slice(2).search(/[/?#]/);
      netloc = end < 0 ? rest.slice(2) : rest.slice(2, 2 + end);
      rest = end < 0 ? "" : rest.slice(2 + end);
    }
    let fragment = "", query = "";
    const h = rest.indexOf("#");
    if (h >= 0) { fragment = rest.slice(h + 1); rest = rest.slice(0, h); }
    const q = rest.indexOf("?");
    if (q >= 0) { query = rest.slice(q + 1); rest = rest.slice(0, q); }
    const at = netloc.lastIndexOf("@");
    const userinfo = at >= 0 ? netloc.slice(0, at) : null;
    const hostport = at >= 0 ? netloc.slice(at + 1) : netloc;
    let hostname;
    if (hostport.startsWith("[")) { const e = hostport.indexOf("]"); hostname = e >= 0 ? hostport.slice(1, e) : hostport.slice(1); }
    else { const c = hostport.indexOf(":"); hostname = c >= 0 ? hostport.slice(0, c) : hostport; }
    hostname = hostname ? hostname.toLowerCase() : null;
    const username = userinfo === null ? null : userinfo.split(":")[0];
    return { scheme, path: rest, query, fragment, hostname, username };
  }
  function checkOrigin(origin, rpId) {
    const parts = urlsplit(origin);
    if (!["https", "http"].includes(parts.scheme) || !parts.hostname || parts.path || parts.query || parts.fragment || parts.username) {
      throw new SignatureError(`origin ${pyReprStr(origin)} must be scheme://host[:port]`);
    }
    if (parts.scheme === "http" && !["localhost", "127.0.0.1"].includes(parts.hostname)) {
      throw new SignatureError("a passkey origin must be https (http only for localhost)");
    }
    const host = parts.hostname;
    if (!(host === rpId || host.endsWith("." + rpId))) {
      throw new SignatureError(`origin ${pyReprStr(origin)} is not within the relying party id ${pyReprStr(rpId)}`);
    }
  }

  // ---- the key string (passkey.decode_key): only its one canonical spelling is accepted
  function decodePasskey(text) {
    if (!isPasskey(text)) throw new SignatureError(`passkey must start with ${pyReprStr(PK_PREFIX)}`);
    const body = jsonOrNull(unb64u(text.slice(PK_PREFIX.length)));
    if (!body.ok) throw new SignatureError("passkey body is not JSON");
    const obj = body.value;
    if (!isDict(obj) || Object.keys(obj).sort().join(",") !== "alg,cose,cred_id,origin,rp_id,v" || !pyEq(obj.v, 1)) {
      throw new SignatureError("passkey must hold exactly v=1, alg, cose, cred_id, rp_id and origin");
    }
    if (!["cose", "cred_id", "rp_id", "origin"].every((f) => typeof obj[f] === "string") || !isPyInt(obj, "alg")) {
      throw new SignatureError("passkey fields have the wrong types");
    }
    const key = { alg: obj.alg, cose: unb64u(obj.cose), credId: unb64u(obj.cred_id), rpId: obj.rp_id, origin: obj.origin };
    if (!key.credId.length || key.credId.length > 1023) throw new SignatureError("credential id must be 1 to 1023 bytes");
    if (!key.rpId || key.rpId !== key.rpId.toLowerCase() || [..."/:@ "].some((c) => key.rpId.includes(c))) {
      throw new SignatureError(`relying party id ${pyReprStr(key.rpId)} must be a lowercase host name`);
    }
    checkOrigin(key.origin, key.rpId);
    const pub = cosePublicKey(key.cose);
    if (pub.alg !== key.alg) throw new SignatureError("passkey alg does not match its COSE key");
    const canon = `{"alg":${key.alg},"cose":${pyJsonStr(b64u(key.cose))},"cred_id":${pyJsonStr(b64u(key.credId))},`
      + `"origin":${pyJsonStr(key.origin)},"rp_id":${pyJsonStr(key.rpId)},"v":1}`;
    if (PK_PREFIX + b64u(utf8(canon)) !== text) throw new SignatureError("passkey string is not in its canonical form");
    key.pub = pub;
    return key;
  }

  // ---- assertions (passkey.decode_signature and verify_assertion)
  function decodeAssertion(text) {
    if (!isPasskey(text)) throw new SignatureError(`a passkey signature must start with ${pyReprStr(PK_PREFIX)}`);
    const body = jsonOrNull(unb64u(text.slice(PK_PREFIX.length)));
    if (!body.ok) throw new SignatureError("passkey signature body is not JSON");
    const obj = body.value;
    if (!isDict(obj) || Object.keys(obj).sort().join(",") !== "authenticatorData,clientDataJSON,signature") {
      throw new SignatureError("a passkey signature holds exactly authenticatorData, clientDataJSON and signature");
    }
    const a = { authData: unb64u(obj.authenticatorData), cdj: unb64u(obj.clientDataJSON), sig: unb64u(obj.signature) };
    if (a.authData.length < 37) throw new SignatureError("authenticatorData is shorter than 37 bytes");
    if (a.cdj.length > 4096 || a.sig.length > 1024) throw new SignatureError("passkey signature fields are too long");
    const d = a.authData;
    a.counter = d[33] * 0x1000000 + (d[34] << 16) + (d[35] << 8) + d[36];
    return a;
  }
  function checkClientData(cdj, kind, challenge, origin) {
    const parsed = jsonOrNull(cdj);
    if (!parsed.ok) throw new SignatureError("clientDataJSON is not JSON");
    const cd = parsed.value;
    if (!isDict(cd)) throw new SignatureError("clientDataJSON is not a JSON object");
    const type = get(cd, "type");
    if (type !== kind) throw new SignatureError(`clientDataJSON type is ${pyRepr(type, isFloatAt(cd, "type"))}, expected ${pyReprStr(kind)}`);
    let got;
    try { got = unb64u(get(cd, "challenge")); } catch (e) { throw new SignatureError("clientDataJSON challenge is not base64url"); }
    if (!bytesEq(got, challenge)) throw new SignatureError("the passkey signed a different challenge: not SHA-256 of this exact text");
    const o = get(cd, "origin");
    if (o !== origin) throw new SignatureError(`the passkey signed on origin ${pyRepr(o, isFloatAt(cd, "origin"))}, the key was enrolled on ${pyReprStr(origin)}`);
    if (get(cd, "crossOrigin") === true) throw new SignatureError("the passkey signed inside a cross-origin frame");
  }
  async function passkeySignedOk(engine, pub, sig, data) {
    const subtle = root.crypto && root.crypto.subtle;
    const web = engine === "webcrypto" && !!subtle;
    if (pub.alg === ALG_EDDSA) {
      if (sig.length !== 64) return false;
      if (engine === "webcrypto") {
        try {
          const key = await subtle.importKey("raw", pub.x, { name: "Ed25519" }, false, ["verify"]);
          return (await subtle.verify({ name: "Ed25519" }, key, sig, data)) === true;
        } catch (e) { return false; }
      }
      return ed25519VerifyPure(pub.x, data, sig);
    }
    if (pub.alg === ALG_ES256) {
      const rs = derToRS(sig); // WebAuthn signs ES256 in DER; WebCrypto wants r || s, 32 bytes each
      if (rs === null) return false;
      const [r, s] = rs;
      if (r < 1n || r >= P256.n || s < 1n || s >= P256.n) return false;
      if (web) {
        try {
          const raw = new Uint8Array(65); raw[0] = 4; raw.set(pub.x, 1); raw.set(pub.y, 33);
          const key = await subtle.importKey("raw", raw, { name: "ECDSA", namedCurve: "P-256" }, false, ["verify"]);
          return (await subtle.verify({ name: "ECDSA", hash: "SHA-256" }, key, concatBytes(big32(r), big32(s)), data)) === true;
        } catch (e) { return false; }
      }
      return p256VerifyPure(pub.X, pub.Y, sha256(data), r, s);
    }
    if (web) {
      try {
        const strip = (b) => { let i = 0; while (i < b.length - 1 && b[i] === 0) i++; return b.slice(i); };
        const jwk = { kty: "RSA", n: b64u(strip(pub.n)), e: b64u(strip(pub.e)), ext: true };
        const key = await subtle.importKey("jwk", jwk, { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, false, ["verify"]);
        return (await subtle.verify({ name: "RSASSA-PKCS1-v1_5" }, key, sig, data)) === true;
      } catch (e) { return false; }
    }
    return rsaVerifyPure(pub.n, pub.e, data, sig);
  }
  async function verifyAssertion(engine, publicKey, msg, signature) {
    const key = decodePasskey(publicKey);
    const a = decodeAssertion(signature);
    checkClientData(a.cdj, "webauthn.get", sha256(msg), key.origin);
    const auth = a.authData;
    if (!bytesEq(auth.slice(0, 32), sha256(utf8(key.rpId)))) {
      throw new SignatureError(`authenticatorData is for a different relying party than ${pyReprStr(key.rpId)}`);
    }
    const flags = auth[32];
    if (!(flags & FLAG_UP)) throw new SignatureError("the authenticator did not report the user present (UP flag clear)");
    if (!(flags & FLAG_UV)) throw new SignatureError("the authenticator did not verify the user (UV flag clear: no biometric or PIN)");
    if (flags & FLAG_AT) throw new SignatureError("an assertion carries no attested credential data (AT flag set)");
    if (!(flags & FLAG_ED) && auth.length !== 37) throw new SignatureError("authenticatorData has trailing bytes without the extension flag");
    if (flags & FLAG_ED) cborLoads(auth.slice(37));
    if (!(await passkeySignedOk(engine, key.pub, a.sig, concatBytes(auth, sha256(a.cdj))))) {
      throw new SignatureError("passkey signature does not match");
    }
    return a;
  }

  // passkey.bundle_counter_checks: one "passkey counter <signer>" line per passkey in the bundle.
  function bundleCounterChecks(bundle) {
    const seqs = new Map();
    const push = (pk, name, label, n) => {
      if (!seqs.has(pk)) seqs.set(pk, [name, []]);
      seqs.get(pk)[1].push([label, n]);
    };
    const own = (o, k) => isDict(o) && Object.prototype.hasOwnProperty.call(o, k);
    const outcomes = get(bundle, "outcomes") || [];
    for (const entry of get(bundle, "contracts") || []) {
      let c;
      try { c = contractFromTOML(get(entry, "toml") || ""); } catch (e) { continue; }
      const keys = { owner: c.owner, second_signer: c.second_signer };
      const hash = own(entry, "hash") ? entry.hash : "";
      for (const s of get(entry, "signatures") || []) {
        const role = get(s, "role");
        const named = typeof role === "string" && own(keys, role) ? keys[role] : null;
        const sig = get(s, "signature") || "";
        if (named && isPasskey(named.public_key) && isPasskey(sig)) {
          let n;
          try { n = decodeAssertion(sig).counter; } catch (e) { if (e instanceof SignatureError) continue; throw e; }
          push(named.public_key, named.name, `contract ${String(hash).slice(7, 19)} ${pyStr(role)}`, n);
        }
      }
      for (const p of outcomes) {
        const sig = get(p, "confirm_signature") || "";
        if (get(p, "contract_hash") === get(entry, "hash") && isPasskey(c.owner.public_key) && isPasskey(sig)) {
          let n;
          try { n = decodeAssertion(sig).counter; } catch (e) { if (e instanceof SignatureError) continue; throw e; }
          push(c.owner.public_key, c.owner.name, `tap ${pyStr(get(p, "id"), isFloatAt(p, "id"))}`, n);
        }
      }
    }
    const out = [];
    for (const [name, seq] of seqs.values()) {
      const counters = seq.map((x) => x[1]);
      const label = seq.map(([w, n]) => `${w} ${n}`).join(", ");
      if (counters.every((n) => n === 0)) {
        out.push(["PASS", `passkey counter ${name}`, `the authenticator keeps no signature counter (0 in all ${seq.length} assertion(s)); a cloned passkey would not show here`]);
      } else if (counters.slice(1).every((b, i) => b > counters[i]) && !counters.includes(0)) {
        out.push(["PASS", `passkey counter ${name}`, `rises in the order the bundle implies: ${label}`]);
      } else {
        out.push(["FAIL", `passkey counter ${name}`, `does not rise strictly in the order the bundle implies (${label}): a replayed assertion or a cloned authenticator`]);
      }
    }
    return out;
  }

  // ======================================================================== signed messages (signing.py)
  function message(purpose, ...fields) {
    for (const f of fields) {
      if (typeof f !== "string") throw new PyError("TypeError", "sequence item: expected str instance");
      if (f.includes("\n")) throw new PyError("ValueError", "signed fields may not contain newlines");
    }
    return utf8([`ulysses/v1/${purpose}`, ...fields].join("\n"));
  }
  const contractMessage = (h, role) => message("sign-contract", h, role);
  const confirmMessage = (h, lookId, action, evidence) =>
    message("confirm-action", ...[h, lookId, action, ...(evidence == null ? [] : [`evidence ${evidence}`])]);
  const rotationMessage = (signer, oldKey, newKey, seq) => message("rotate-key", signer, oldKey, newKey, `seq ${seq}`);

  const DECISION_FIELDS = ["outcome", "action", "counted", "look_number", "identities_per_arm", "fraction",
    "chance_to_win", "boundary_z", "boundary_chance", "guardrail"];
  const GUARDRAIL_FIELDS = ["name", "chance_worse", "boundary_z", "state"];
  const EXPIRY_FIELDS = ["expires_after", "elapsed_seconds", "expired"];
  function project(src, fields) {
    const o = {};
    for (const k of fields) { o[k] = src[k] === undefined ? null : src[k]; if (isFloatAt(src, k)) markFloat(o, k); }
    return o;
  }
  function decisionRecord(decision) {
    const d = decision || {};
    const out = project(d, DECISION_FIELDS);
    out.guardrails = (d.guardrails || []).map((g) => project(g, GUARDRAIL_FIELDS));
    if (d.expiry !== undefined && d.expiry !== null) out.expiry = project(d.expiry, EXPIRY_FIELDS);
    return out;
  }
  function evidenceHash(looks) {
    let acc = "ulysses/v2/look-evidence";
    for (const [seq, lookId, contractHash, snapshot, counted, decision] of looks) {
      let snap = null;
      if (snapshot !== null && snapshot !== undefined) {
        snap = {};
        for (const k of Object.keys(snapshot)) if (k !== "as_of") {
          snap[k] = snapshot[k]; if (isFloatAt(snapshot, k)) markFloat(snap, k);
        }
      }
      acc = contentHash([acc, seq, lookId, contractHash, contentHash(snap), !!counted, contentHash(decisionRecord(decision))]);
    }
    return acc;
  }

  // ======================================================================== normal distribution
  const SQRT2 = Math.SQRT2, SQRT1_2 = Math.SQRT1_2, SQRTPI = Math.sqrt(Math.PI), SQRT2PI = Math.sqrt(2 * Math.PI);
  function erfSeries(x) {
    // erf(x) = 2/sqrt(pi) * exp(-x^2) * sum_n (2x^2)^n x / (1*3*...*(2n+1)): every term positive.
    const x2 = x * x;
    let term = x, sum = x;
    for (let n = 1; n < 200; n++) {
      term *= (2 * x2) / (2 * n + 1);
      sum += term;
      if (term < sum * 1e-17) break;
    }
    return (2 / SQRTPI) * Math.exp(-x2) * sum;
  }
  function erfcCF(x) {
    // erfc(x) = exp(-x^2)/sqrt(pi) * 1/(x + (1/2)/(x + 1/(x + (3/2)/(x + 2/(x + ...))))), modified Lentz.
    const tiny = 1e-300;
    let f = x, C = x, Dd = 0;
    for (let n = 1; n < 5000; n++) {
      const a = n / 2;
      Dd = x + a * Dd; if (Dd === 0) Dd = tiny; Dd = 1 / Dd;
      C = x + a / C; if (C === 0) C = tiny;
      const delta = C * Dd;
      f *= delta;
      if (Math.abs(delta - 1) < 1e-16) break;
    }
    return Math.exp(-x * x) / SQRTPI / f;
  }
  function erf(x) {
    if (x < 0) return -erf(-x);
    if (x < 2.5) return erfSeries(x);
    return 1 - erfcCF(x);
  }
  function erfc(x) {
    if (x < 0) return 2 - erfc(-x);
    if (x < 2.5) return 1 - erfSeries(x);
    if (x > 27.3) return 0;
    return erfcCF(x);
  }
  function ndtr(a) {
    if (Number.isNaN(a)) return NaN;
    if (a === Infinity) return 1;
    if (a === -Infinity) return 0;
    const x = a * SQRT1_2, z = Math.abs(x);
    if (z < SQRT1_2) return 0.5 + 0.5 * erf(x);
    const y = 0.5 * erfc(z);
    return x > 0 ? 1 - y : y;
  }
  // Lower-tail probability for q in (0, 0.5]: Acklam's approximation polished with Halley steps.
  function ndtriLower(q) {
    const a = [-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02, 1.383577518672690e+02,
      -3.066479806614716e+01, 2.506628277459239e+00];
    const b = [-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02, 6.680131188771972e+01,
      -1.328068155288572e+01];
    const c = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00, -2.549732539343734e+00,
      4.374664141464968e+00, 2.938163982698783e+00];
    const d = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00, 3.754408661907416e+00];
    let x;
    if (q < 0.02425) {
      const r = Math.sqrt(-2 * Math.log(q));
      x = (((((c[0] * r + c[1]) * r + c[2]) * r + c[3]) * r + c[4]) * r + c[5]) / ((((d[0] * r + d[1]) * r + d[2]) * r + d[3]) * r + 1);
    } else {
      const r0 = q - 0.5, r = r0 * r0;
      x = (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * r0 / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1);
    }
    for (let it = 0; it < 3; it++) {
      const e = ndtr(x) - q;
      const u = e * SQRT2PI * Math.exp((x * x) / 2);
      const nx = x - u / (1 + (x * u) / 2);
      if (!Number.isFinite(nx)) break;
      if (nx === x) break;
      x = nx;
    }
    return x;
  }
  function ndtri(p) {
    if (p <= 0) return -Infinity;
    if (p >= 1) return Infinity;
    if (p === 0.5) return 0;
    return p > 0.5 ? -ndtriLower(1 - p) : ndtriLower(p);
  }

  // ======================================================================== chi-square survival (srm.py)
  function lgamma(x) {
    const g = 7;
    const cf = [0.99999999999980993, 676.5203681218851, -1259.1392167224028, 771.32342877765313,
      -176.61502916214059, 12.507343278686905, -0.13857109526572012, 9.9843695780195716e-6, 1.5056327351493116e-7];
    if (x < 0.5) return Math.log(Math.PI / Math.abs(Math.sin(Math.PI * x))) - lgamma(1 - x);
    x -= 1;
    let a = cf[0];
    const t = x + g + 0.5;
    for (let i = 1; i < g + 2; i++) a += cf[i] / (x + i);
    return 0.5 * Math.log(2 * Math.PI) + (x + 0.5) * Math.log(t) - t + Math.log(a);
  }
  function gammaQ(a, x) {
    if (x <= 0) return 1;
    if (x < a + 1) {
      let sum = 1 / a, del = sum, ap = a;
      for (let n = 0; n < 10000; n++) { ap += 1; del *= x / ap; sum += del; if (Math.abs(del) < Math.abs(sum) * 1e-16) break; }
      return 1 - sum * Math.exp(-x + a * Math.log(x) - lgamma(a));
    }
    let b = x + 1 - a, c = 1 / 1e-300, d = 1 / b, h = d;
    for (let i = 1; i < 10000; i++) {
      const an = -i * (i - a);
      b += 2;
      d = an * d + b; if (Math.abs(d) < 1e-300) d = 1e-300;
      c = b + an / c; if (Math.abs(c) < 1e-300) c = 1e-300;
      d = 1 / d;
      const del = d * c;
      h *= del;
      if (Math.abs(del - 1) < 1e-16) break;
    }
    return Math.exp(-x + a * Math.log(x) - lgamma(a)) * h;
  }
  function srmCheck(identities, split, threshold, minTotal) {
    const arms = Object.keys(split);
    const totalPct = arms.reduce((s, a) => s + split[a], 0);
    const observed = {};
    for (const a of arms) observed[a] = identities[a] === undefined ? 0 : Math.trunc(identities[a]);
    const total = arms.reduce((s, a) => s + observed[a], 0);
    if (total < minTotal) return { state: "too_few", p_value: null };
    let stat = 0;
    for (const a of arms) { const s = split[a] / totalPct; stat += (observed[a] - total * s) ** 2 / (total * s); }
    const p = gammaQ((arms.length - 1) / 2, stat / 2);
    return { state: p < threshold ? "mismatch" : "ok", p_value: p };
  }

  // ======================================================================== group-sequential boundaries (boundary.py)
  const UNREACHABLE_SPEND = 1e-15, Z_CAP = 8.2, MIN_POINTS = 121, STEPS_PER_SD = 8, TAIL_SD = 9.0;

  function obfSpending(t, alpha) {
    if (t <= 0) return 0;
    if (t >= 1) return alpha;
    const side = alpha / 2;
    const z = ndtri(1 - side / 2);
    return 2 * (2 - 2 * ndtr(z / Math.sqrt(t)));
  }
  function pocockSpending(t, alpha) {
    if (t <= 0) return 0;
    if (t >= 1) return alpha;
    return alpha * Math.log(1 + (Math.E - 1) * t);
  }
  function simpson(lo, hi, step) {
    let n = Math.max(MIN_POINTS, Math.ceil((hi - lo) / step) + 1);
    if (n % 2 === 0) n += 1;
    const x = new Float64Array(n);
    const delta = hi - lo, st = delta / (n - 1);
    for (let i = 0; i < n; i++) x[i] = i * st + lo;
    x[n - 1] = hi;
    const h = (hi - lo) / (n - 1);
    const w = new Float64Array(n);
    for (let i = 0; i < n; i++) w[i] = 1;
    for (let i = 1; i < n - 1; i += 2) w[i] = 4;
    for (let i = 2; i < n - 1; i += 2) w[i] = 2;
    for (let i = 0; i < n; i++) w[i] = (w[i] * h) / 3;
    return [x, w];
  }
  function crossing(stage, t, b, theta) {
    if (stage === null) {
      const mean = theta * t, sd = Math.sqrt(t), up = b * Math.sqrt(t);
      return [ndtr((mean - up) / sd), ndtr((-up - mean) / sd)];
    }
    const dt = t - stage.t, sd = Math.sqrt(dt), up = b * Math.sqrt(t);
    let upper = 0, lower = 0;
    const pts = stage.points, mass = stage.mass;
    for (let i = 0; i < pts.length; i++) {
      const centre = pts[i] + theta * dt;
      upper += mass[i] * ndtr((centre - up) / sd);
      lower += mass[i] * ndtr((-up - centre) / sd);
    }
    return [upper, lower];
  }
  function densityFrom(stage, x, t, theta, sdTotal) {
    const n = x.length, dens = new Float64Array(n);
    if (stage === null) {
      for (let i = 0; i < n; i++) {
        const u = (x[i] - theta * t) / sdTotal;
        dens[i] = Math.exp(-0.5 * u * u) / (sdTotal * SQRT2PI);
      }
      return dens;
    }
    const dt = t - stage.t, sd = Math.sqrt(dt), pts = stage.points, mass = stage.mass, m = pts.length;
    const norm = sd * SQRT2PI;
    for (let i = 0; i < n; i++) {
      let s = 0;
      const xi = x[i] - theta * dt;
      for (let j = 0; j < m; j++) {
        const u = (xi - pts[j]) / sd;
        s += (Math.exp(-0.5 * u * u) / norm) * mass[j];
      }
      dens[i] = s;
    }
    return dens;
  }
  function advance(stage, t, b, theta, nextDt) {
    const sdTotal = Math.sqrt(t);
    const half = Number.isFinite(b) ? Math.min(b, TAIL_SD + Math.abs(theta) * sdTotal) * sdTotal
      : TAIL_SD * sdTotal + Math.abs(theta) * t;
    const stepSd = nextDt > 0 ? Math.sqrt(nextDt) : sdTotal;
    const step = Math.min(stepSd, sdTotal) / STEPS_PER_SD;
    const [x, w] = simpson(-half, half, step);
    const dens = densityFrom(stage, x, t, theta, sdTotal);
    for (let i = 0; i < x.length; i++) dens[i] *= w[i];
    return { t, points: x, mass: dens };
  }
  function advanceUpper(stage, t, b, nextDt) {
    const sdTotal = Math.sqrt(t);
    const lo = -TAIL_SD * sdTotal;
    const hi = (Number.isFinite(b) ? Math.min(b, TAIL_SD) : TAIL_SD) * sdTotal;
    const stepSd = nextDt > 0 ? Math.sqrt(nextDt) : sdTotal;
    const [x, w] = simpson(lo, hi, Math.min(stepSd, sdTotal) / STEPS_PER_SD);
    const dens = densityFrom(stage, x, t, 0, sdTotal);
    for (let i = 0; i < x.length; i++) dens[i] *= w[i];
    return { t, points: x, mass: dens };
  }
  function upperCrossing(stage, t, b) {
    const up = b * Math.sqrt(t);
    if (stage === null) return ndtr(-up / Math.sqrt(t));
    const sd = Math.sqrt(t - stage.t);
    let s = 0;
    for (let i = 0; i < stage.points.length; i++) s += stage.mass[i] * ndtr((stage.points[i] - up) / sd);
    return s;
  }
  function validateFractions(fractions) {
    const ts = fractions.map(Number);
    if (!ts.length) throw new PyError("ValueError", "at least one look is needed");
    let prev = 0;
    for (const t of ts) {
      if (!(prev < t && t <= 1.0 + 1e-12)) {
        throw new PyError("ValueError", `information fractions must increase within (0, 1]; got [${ts.map(pyFloatRepr).join(", ")}]`);
      }
      prev = t;
    }
    ts[ts.length - 1] = Math.min(ts[ts.length - 1], 1.0);
    return ts;
  }
  // scipy.optimize.brentq (scipy/optimize/Zeros/brentq.c), xtol as given, rtol 4 * eps.
  function brentq(f, xa, xb, xtol) {
    const rtol = 8.881784197001252e-16, iter = 100;
    let xpre = xa, xcur = xb, xblk = 0, fblk = 0, spre = 0, scur = 0;
    let fpre = f(xpre), fcur = f(xcur);
    if (fpre * fcur > 0) throw new PyError("ValueError", "f(a) and f(b) must have different signs");
    if (fpre === 0) return xpre;
    if (fcur === 0) return xcur;
    for (let i = 0; i < iter; i++) {
      if (fpre !== 0 && fcur !== 0 && (Math.sign(fpre) !== Math.sign(fcur))) {
        xblk = xpre; fblk = fpre; spre = scur = xcur - xpre;
      }
      if (Math.abs(fblk) < Math.abs(fcur)) {
        xpre = xcur; xcur = xblk; xblk = xpre;
        fpre = fcur; fcur = fblk; fblk = fpre;
      }
      const delta = (xtol + rtol * Math.abs(xcur)) / 2;
      const sbis = (xblk - xcur) / 2;
      if (fcur === 0 || Math.abs(sbis) < delta) return xcur;
      if (Math.abs(spre) > delta && Math.abs(fcur) < Math.abs(fpre)) {
        let stry;
        if (xpre === xblk) {
          stry = (-fcur * (xcur - xpre)) / (fcur - fpre);
        } else {
          const dpre = (fpre - fcur) / (xpre - xcur);
          const dblk = (fblk - fcur) / (xblk - xcur);
          stry = (-fcur * (fblk * dblk - fpre * dpre)) / (dblk * dpre * (fblk - fpre));
        }
        if (2 * Math.abs(stry) < Math.min(Math.abs(spre), 3 * Math.abs(sbis) - delta)) {
          spre = scur; scur = stry;
        } else {
          spre = sbis; scur = sbis;
        }
      } else {
        spre = sbis; scur = sbis;
      }
      xpre = xcur; fpre = fcur;
      if (Math.abs(scur) > delta) xcur += scur;
      else xcur += sbis > 0 ? delta : -delta;
      fcur = f(xcur);
    }
    return xcur;
  }
  function solveTwoSided(stage, t, inc) {
    const f = (bb) => { const [u, l] = crossing(stage, t, bb, 0); return u + l - inc; };
    if (f(Z_CAP) > 0) return brentq(f, Z_CAP, 40.0, 1e-10);
    return brentq(f, 0.0, Z_CAP, 1e-10);
  }
  const cache = new Map();
  function memo(key, fn) {
    if (cache.has(key)) return cache.get(key);
    const v = fn();
    cache.set(key, v);
    return v;
  }
  function spendingBoundaries(fractions, alpha, finalSpendsAll) {
    const key = fractions.map((t) => pyRound(t, 9));
    return memo("sb|" + key.join(",") + "|" + alpha + "|" + finalSpendsAll, () => {
      const ts = validateFractions(key);
      const out = [];
      let stage = null, spent = 0;
      for (let i = 0; i < ts.length; i++) {
        const t = ts[i], last = i === ts.length - 1;
        const target = last && finalSpendsAll ? alpha : obfSpending(t, alpha);
        const inc = target - spent;
        const nextDt = !last ? ts[i + 1] - t : t;
        let b;
        if (inc < UNREACHABLE_SPEND) { b = Infinity; out.push(null); } else {
          b = solveTwoSided(stage, t, inc);
          out.push(b);
          const [u, l] = crossing(stage, t, b, 0);
          spent += u + l;
        }
        if (!last) stage = advance(stage, t, b, 0, nextDt);
      }
      return out;
    });
  }
  function keyOf(xs, places) {
    return xs.map((x) => (x === null || x === undefined || !Number.isFinite(Number(x)) ? null : pyRound(Number(x), places)));
  }
  function nextTwoSided(priorFractions, priorBoundaries, t, alpha, final) {
    const fr = keyOf(priorFractions, 9), bs = keyOf(priorBoundaries, 12), tt = pyRound(t, 9);
    return memo("n2|" + fr.join(",") + "|" + bs.join(",") + "|" + tt + "|" + alpha + "|" + final, () => {
      const ts = validateFractions([...fr, tt]);
      const tl = ts[ts.length - 1];
      let stage = null, spent = 0;
      for (let i = 0; i < bs.length; i++) {
        const bb = bs[i] === null ? Infinity : bs[i];
        if (Number.isFinite(bb)) { const [u, l] = crossing(stage, ts[i], bb, 0); spent += u + l; }
        stage = advance(stage, ts[i], bb, 0, ts[i + 1] - ts[i]);
      }
      const target = final ? alpha : obfSpending(tl, alpha);
      const inc = target - spent;
      if (inc < UNREACHABLE_SPEND) return { boundary: null };
      return { boundary: solveTwoSided(stage, tl, inc) };
    });
  }
  function nextOneSided(priorFractions, priorBoundaries, t, alpha, final) {
    const fr = keyOf(priorFractions, 9), bs = keyOf(priorBoundaries, 12), tt = pyRound(t, 9);
    return memo("n1|" + fr.join(",") + "|" + bs.join(",") + "|" + tt + "|" + alpha + "|" + final, () => {
      const ts = validateFractions([...fr, tt]);
      const tl = ts[ts.length - 1];
      let stage = null, spent = 0;
      for (let i = 0; i < bs.length; i++) {
        const bb = bs[i] === null ? Infinity : bs[i];
        if (Number.isFinite(bb)) spent += upperCrossing(stage, ts[i], bb);
        stage = advanceUpper(stage, ts[i], bb, ts[i + 1] - ts[i]);
      }
      const target = final ? alpha : pocockSpending(tl, alpha);
      const inc = target - spent;
      if (inc < UNREACHABLE_SPEND) return { boundary: null };
      const f = (bb) => upperCrossing(stage, tl, bb) - inc;
      const b = f(Z_CAP) <= 0 ? brentq(f, -8.0, 40.0, 1e-10) : Z_CAP + 1;
      return { boundary: b };
    });
  }
  function zToChance(z) { return z === null || z === undefined || !Number.isFinite(z) ? null : ndtr(z); }
  function chanceToZ(chance) {
    requireNumber(chance, "chance");
    if (!(chance >= 0 && chance <= 1)) throw new PyError("ValueError", `chance-to-win must be in [0, 1], got ${pyRepr(chance, true)}`);
    const lo = 1e-16;
    const c = Math.min(Math.max(chance, lo), 1 - lo);
    const z = ndtri(c);
    return Math.max(-Z_CAP - 1, Math.min(Z_CAP + 1, z));
  }

  // ======================================================================== TOML 1.0 reader
  function parseTOML(src) {
    const rootT = {};
    const defined = new Set();          // explicitly defined [tables]
    const inlineOrValue = new WeakSet(); // tables that are values (inline) and cannot be extended
    const arraysOfTables = new WeakSet();
    let i = 0, line = 1;
    const err = (m) => { throw new PyError("TOMLDecodeError", `${m} (at line ${line})`); };
    const peek = () => src[i];
    function skipWs() { while (i < src.length && (src[i] === " " || src[i] === "\t")) i++; }
    function skipComment() {
      if (src[i] === "#") {
        while (i < src.length && src[i] !== "\n") {
          const c = src.charCodeAt(i);
          if ((c < 0x20 && c !== 0x09) || c === 0x7f) err("control character in comment");
          i++;
        }
      }
    }
    function newline() {
      if (src[i] === "\n") { i++; line++; return true; }
      if (src[i] === "\r" && src[i + 1] === "\n") { i += 2; line++; return true; }
      return false;
    }
    function skipWsNlComments() {
      for (;;) {
        skipWs(); skipComment();
        if (!newline()) return;
      }
    }
    function key() {
      const parts = [];
      for (;;) {
        skipWs();
        let k;
        if (src[i] === '"') k = basicString();
        else if (src[i] === "'") k = literalString();
        else {
          const m = /^[A-Za-z0-9_-]+/.exec(src.slice(i, i + 1000));
          if (!m) err("invalid key");
          k = m[0]; i += k.length;
        }
        parts.push(k);
        skipWs();
        if (src[i] === ".") { i++; continue; }
        return parts;
      }
    }
    function basicString() {
      if (src.startsWith('"""', i)) return mlBasicString();
      i++; let out = "";
      for (;;) {
        if (i >= src.length || src[i] === "\n" || src[i] === "\r") err("unterminated string");
        const ch = src[i];
        if (ch === '"') { i++; return out; }
        if (ch === "\\") { out += escape(); continue; }
        const c = ch.charCodeAt(0);
        if ((c < 0x20 && c !== 0x09) || c === 0x7f) err("control character in string");
        out += ch; i++;
      }
    }
    function escape() {
      const e = src[i + 1];
      const map = { b: "\b", t: "\t", n: "\n", f: "\f", r: "\r", '"': '"', "\\": "\\" };
      if (e in map) { i += 2; return map[e]; }
      if (e === "u" || e === "U") {
        const n = e === "u" ? 4 : 8;
        const h = src.slice(i + 2, i + 2 + n);
        if (!new RegExp(`^[0-9a-fA-F]{${n}}$`).test(h)) err("invalid unicode escape");
        const cp = parseInt(h, 16);
        if (cp > 0x10ffff || (cp >= 0xd800 && cp <= 0xdfff)) err("invalid unicode scalar");
        i += 2 + n;
        return String.fromCodePoint(cp);
      }
      err("invalid escape");
    }
    function mlBasicString() {
      i += 3;
      if (src[i] === "\n") { i++; line++; } else if (src[i] === "\r" && src[i + 1] === "\n") { i += 2; line++; }
      let out = "";
      for (;;) {
        if (i >= src.length) err("unterminated multi-line string");
        if (src.startsWith('"""', i)) {
          let n = 3; while (src[i + n] === '"' && n < 5) n++;
          out += '"'.repeat(n - 3); i += n; return out;
        }
        const ch = src[i];
        if (ch === "\\") {
          // line-ending backslash: trim whitespace and newlines
          let j = i + 1; while (src[j] === " " || src[j] === "\t") j++;
          if (src[j] === "\n" || (src[j] === "\r" && src[j + 1] === "\n")) {
            i = j;
            while (i < src.length && (src[i] === " " || src[i] === "\t" || src[i] === "\n" || src[i] === "\r")) { if (src[i] === "\n") line++; i++; }
            continue;
          }
          out += escape(); continue;
        }
        if (ch === "\n") { line++; out += "\n"; i++; continue; }
        if (ch === "\r" && src[i + 1] === "\n") { line++; out += "\n"; i += 2; continue; }
        const c = ch.charCodeAt(0);
        if ((c < 0x20 && c !== 0x09) || c === 0x7f) err("control character in string");
        out += ch; i++;
      }
    }
    function literalString() {
      if (src.startsWith("'''", i)) {
        i += 3;
        if (src[i] === "\n") { i++; line++; } else if (src[i] === "\r" && src[i + 1] === "\n") { i += 2; line++; }
        let out = "";
        for (;;) {
          if (i >= src.length) err("unterminated multi-line literal string");
          if (src.startsWith("'''", i)) {
            let n = 3; while (src[i + n] === "'" && n < 5) n++;
            out += "'".repeat(n - 3); i += n; return out;
          }
          const ch = src[i];
          if (ch === "\n") { line++; out += "\n"; i++; continue; }
          if (ch === "\r" && src[i + 1] === "\n") { line++; out += "\n"; i += 2; continue; }
          const c = ch.charCodeAt(0);
          if ((c < 0x20 && c !== 0x09) || c === 0x7f) err("control character in string");
          out += ch; i++;
        }
      }
      i++; let out = "";
      for (;;) {
        if (i >= src.length || src[i] === "\n" || src[i] === "\r") err("unterminated literal string");
        const ch = src[i];
        if (ch === "'") { i++; return out; }
        const c = ch.charCodeAt(0);
        if ((c < 0x20 && c !== 0x09) || c === 0x7f) err("control character in string");
        out += ch; i++;
      }
    }
    function value(container, k) {
      const ch = src[i];
      if (ch === '"') return basicString();
      if (ch === "'") return literalString();
      if (ch === "[") return array();
      if (ch === "{") return inlineTable();
      if (src.startsWith("true", i) && !/[A-Za-z0-9_-]/.test(src[i + 4] || "")) { i += 4; return true; }
      if (src.startsWith("false", i) && !/[A-Za-z0-9_-]/.test(src[i + 5] || "")) { i += 5; return false; }
      const rest = src.slice(i, i + 200);
      if (/^\d{4}-\d{2}-\d{2}|^\d{2}:\d{2}/.test(rest)) err("dates and times are not read in a contract");
      let m = /^[+-]?(inf|nan)(?![A-Za-z0-9_])/.exec(rest);
      if (m) { i += m[0].length; markFloat(container, k); return m[1] === "inf" ? (m[0][0] === "-" ? -Infinity : Infinity) : NaN; }
      m = /^0x[0-9A-Fa-f](?:_?[0-9A-Fa-f])*|^0o[0-7](?:_?[0-7])*|^0b[01](?:_?[01])*/.exec(rest);
      if (m) { i += m[0].length; return Number(m[0].replace(/_/g, "")); }
      m = /^[+-]?(?:0|[1-9](?:_?\d)*)(?:\.\d(?:_?\d)*)?(?:[eE][+-]?\d(?:_?\d)*)?/.exec(rest);
      if (m && m[0] !== "" && m[0] !== "+" && m[0] !== "-") {
        const txt = m[0];
        if (/[A-Za-z0-9_.:+-]/.test(src[i + txt.length] || "")) err("invalid number");
        i += txt.length;
        const clean = txt.replace(/_/g, "");
        if (/[.eE]/.test(clean)) markFloat(container, k);
        return Number(clean);
      }
      err("invalid value");
    }
    function array() {
      i++; const arr = [];
      inlineOrValue.add(arr);
      for (;;) {
        skipWsNlComments();
        if (src[i] === "]") { i++; return arr; }
        arr.push(value(arr, arr.length));
        skipWsNlComments();
        if (src[i] === ",") { i++; continue; }
        if (src[i] === "]") { i++; return arr; }
        err("expected ',' or ']' in array");
      }
    }
    function inlineTable() {
      i++; const t = {};
      inlineOrValue.add(t);
      skipWs();
      if (src[i] === "}") { i++; return t; }
      for (;;) {
        const parts = key();
        if (src[i] !== "=") err("expected '=' in inline table");
        i++; skipWs();
        setDotted(t, parts, true);
        skipWs();
        if (src[i] === ",") { i++; skipWs(); continue; }
        if (src[i] === "}") { i++; return t; }
        err("expected ',' or '}' in inline table");
      }
    }
    const dottedMade = new WeakSet();
    function setDotted(table, parts, inline) {
      let t = table;
      for (let j = 0; j < parts.length - 1; j++) {
        const p = parts[j];
        if (!(p in t)) { t[p] = {}; dottedMade.add(t[p]); }
        else if (typeof t[p] !== "object" || Array.isArray(t[p]) || (inlineOrValue.has(t[p]) && !inline) || !dottedMade.has(t[p])) err(`cannot extend key ${parts.join(".")}`);
        t = t[p];
      }
      const last = parts[parts.length - 1];
      if (Object.prototype.hasOwnProperty.call(t, last)) err(`duplicate key ${parts.join(".")}`);
      t[last] = value(t, last);
    }
    let current = rootT;
    for (;;) {
      skipWsNlComments();
      if (i >= src.length) break;
      if (src[i] === "[") {
        const isArr = src[i + 1] === "[";
        i += isArr ? 2 : 1;
        const parts = key();
        if (isArr) { if (!src.startsWith("]]", i)) err("expected ']]'"); i += 2; } else { if (src[i] !== "]") err("expected ']'"); i++; }
        let t = rootT;
        for (let j = 0; j < parts.length - 1; j++) {
          const p = parts[j];
          if (!(p in t)) t[p] = {};
          let nxt = t[p];
          if (Array.isArray(nxt)) { if (!arraysOfTables.has(nxt)) err("cannot extend a static array"); nxt = nxt[nxt.length - 1]; }
          if (typeof nxt !== "object" || nxt === null || inlineOrValue.has(nxt)) err(`cannot extend ${parts.join(".")}`);
          t = nxt;
        }
        const last = parts[parts.length - 1];
        const path = parts.join("\u0000");
        if (isArr) {
          if (!(last in t)) { t[last] = []; arraysOfTables.add(t[last]); }
          if (!Array.isArray(t[last]) || !arraysOfTables.has(t[last])) err(`cannot append to ${parts.join(".")}`);
          const n = {}; t[last].push(n); current = n;
        } else {
          if (defined.has(path) && !(Array.isArray(t[last]))) err(`table ${parts.join(".")} defined twice`);
          if (last in t) {
            if (typeof t[last] !== "object" || Array.isArray(t[last]) || inlineOrValue.has(t[last]) || dottedMade.has(t[last])) err(`table ${parts.join(".")} defined twice`);
          } else t[last] = {};
          defined.add(path);
          current = t[last];
        }
        skipWs(); skipComment();
        if (i < src.length && !newline()) err("expected a newline after a table header");
        continue;
      }
      const parts = key();
      if (src[i] !== "=") err("expected '='");
      i++; skipWs();
      setDotted(current, parts, false);
      skipWs(); skipComment();
      if (i < src.length && !newline()) err("expected a newline after a value");
    }
    return rootT;
  }

  // ======================================================================== the contract (contract.py)
  const SCHEMA_VERSION = 2, SPENDING = "lan_demets_obrien_fleming", REFRESH_FLOOR = 5;
  const GUARDRAIL_ALPHA = 0.01, SRM_P_THRESHOLD = 0.001, SRM_MIN_TOTAL = 100, MAX_TREATMENTS = 5;
  const ACTIONS = ["ship_treatment", "keep_control"];
  const EXPIRED_ACTION = "keep_control";

  class ContractInvalid extends Error {}
  function bad(msg) { throw new ContractInvalid(msg); }

  // A tiny model layer: read a TOML table against a field list, fill defaults, forbid extras, and keep the
  // float markers so canonical() writes what pydantic's model_dump(mode="json") writes.
  function readModel(where, data, fields) {
    if (typeof data !== "object" || data === null || Array.isArray(data)) bad(`${where}: Input should be a valid dictionary`);
    for (const k of Object.keys(data)) if (!(k in fields)) bad(`${where}.${k}: Extra inputs are not permitted`);
    const out = {};
    for (const [k, spec] of Object.entries(fields)) {
      const has = Object.prototype.hasOwnProperty.call(data, k);
      if (!has) {
        if (!("def" in spec)) bad(`${where}.${k}: Field required`);
        const dv = typeof spec.def === "function" ? spec.def() : spec.def;
        out[k] = dv;
        if (spec.type === "float" && dv !== null) markFloat(out, k);
        continue;
      }
      out[k] = coerce(`${where}.${k}`, data, k, spec, out);
    }
    return out;
  }
  function coerce(where, data, k, spec, out) {
    const v = data[k];
    if (v === null && spec.optional) return null;
    const t = spec.type;
    if (t === "int") {
      if (typeof v !== "number" || !Number.isFinite(v) || !Number.isInteger(v)) bad(`${where}: Input should be a valid integer`);
      return v;
    }
    if (t === "float") {
      if (typeof v !== "number") bad(`${where}: Input should be a valid number`);
      if (!Number.isFinite(v)) bad(`${where}: Input should be a finite number`);
      markFloat(out, k);
      return v;
    }
    if (t === "str") { if (typeof v !== "string") bad(`${where}: Input should be a valid string`); return v; }
    if (t === "bool") { if (typeof v !== "boolean") bad(`${where}: Input should be a valid boolean`); return v; }
    if (t === "literal") {
      if (!spec.values.includes(v)) bad(`${where}: Input should be ${spec.values.map(pyReprStr).join(" or ")}`);
      return v;
    }
    if (t === "liststr") {
      if (!Array.isArray(v)) bad(`${where}: Input should be a valid list`);
      v.forEach((x, j) => { if (typeof x !== "string") bad(`${where}.${j}: Input should be a valid string`); });
      return v.slice();
    }
    if (t === "dictfloat") {
      if (typeof v !== "object" || v === null || Array.isArray(v)) bad(`${where}: Input should be a valid dictionary`);
      const o = {};
      for (const kk of Object.keys(v)) {
        if (typeof v[kk] !== "number" || !Number.isFinite(v[kk])) bad(`${where}.${kk}: Input should be a finite number`);
        o[kk] = v[kk]; markFloat(o, kk);
      }
      return o;
    }
    if (t === "model") return spec.read(where, v);
    if (t === "listmodel") {
      if (!Array.isArray(v)) bad(`${where}: Input should be a valid list`);
      return v.map((x, j) => spec.read(`${where}.${j}`, x));
    }
    throw new Error("unknown field type " + t);
  }
  const nfc = (s) => (s === null || s === undefined ? s : s.normalize("NFC"));

  function readExperiment(where, d) {
    const m = readModel(where, d, {
      project: { type: "int" }, environment: { type: "str" }, experiment: { type: "int" }, flag: { type: "str" },
      control: { type: "str", def: "control" }, treatment: { type: "str" },
      more_treatments: { type: "liststr", optional: true, def: null },
    });
    if (m.control === m.treatment) bad("control and treatment must be different variations");
    if (m.more_treatments !== null) {
      if (!m.more_treatments.length) bad("more_treatments must list at least one arm, or be left out");
      const arms = [m.control, m.treatment, ...m.more_treatments];
      if (new Set(arms).size !== arms.length) bad("every arm must be a different variation");
      if (arms.length - 1 > MAX_TREATMENTS) bad(`at most ${MAX_TREATMENTS} treatments against one control`);
    }
    return m;
  }
  const treatmentsOf = (c) => [c.experiment.treatment, ...(c.experiment.more_treatments || [])];
  const armsOf = (c) => [c.experiment.control, ...treatmentsOf(c)];
  function readGuardrail(where, d) {
    const m = readModel(where, d, {
      name: { type: "str" }, direction: { type: "literal", values: ["not_increase", "not_decrease"] },
      alpha: { type: "float", def: GUARDRAIL_ALPHA },
    });
    if (!(m.alpha >= 0.001 && m.alpha <= 0.2)) bad("guardrail alpha must be between 0.001 and 0.2");
    return m;
  }
  function readHorizon(where, d) {
    const m = readModel(where, d, {
      identities_per_arm: { type: "int" }, looks: { type: "int" }, min_minutes_between_looks: { type: "int", def: REFRESH_FLOOR },
    });
    if (m.identities_per_arm < 100) bad("identities_per_arm must be at least 100");
    if (!(m.looks >= 1 && m.looks <= 200)) bad("looks must be between 1 and 200");
    if (m.min_minutes_between_looks < REFRESH_FLOOR) bad(`Flagsmith refreshes results at most every ${REFRESH_FLOOR} minutes`);
    return m;
  }
  function readPlanned(where, d) {
    return readModel(where, d, {
      look: { type: "int" }, fraction: { type: "float" }, identities_per_arm: { type: "int" },
      z: { type: "float", optional: true, def: null }, chance_to_win: { type: "float", optional: true, def: null },
    });
  }
  function readBoundary(where, d) {
    const m = readModel(where, d, {
      spending: { type: "literal", values: [SPENDING], def: SPENDING },
      alpha: { type: "float", def: 0.05 },
      sides: { type: "literal", values: ["two_sided"], def: "two_sided" },
      multiplicity: { type: "literal", values: ["bonferroni"], optional: true, def: null },
      planned: { type: "listmodel", read: readPlanned, def: () => [] },
    });
    if (!(m.alpha > 0 && m.alpha <= 0.2)) bad("alpha must be in (0, 0.2]");
    return m;
  }
  function readSampleRatio(where, d) {
    const m = readModel(where, d, {
      split: { type: "dictfloat" }, p_threshold: { type: "float", def: SRM_P_THRESHOLD },
      min_total: { type: "int", def: SRM_MIN_TOTAL },
    });
    const vals = Object.values(m.split);
    if (vals.length < 2) bad("a split needs at least two arms");
    if (vals.some((x) => !(x > 0 && x < 100))) bad("each arm's share must be between 0 and 100 percent");
    const sum = vals.reduce((a, b) => a + b, 0);
    if (Math.abs(sum - 100) > 0.05) bad(`the split must sum to 100 percent, got ${pyFloatRepr(sum)}`);
    if (!(m.p_threshold >= 1e-6 && m.p_threshold <= 0.05)) bad("p_threshold must be between 0.000001 and 0.05");
    if (m.min_total < 20) bad("min_total must be at least 20 (the chi-square approximation needs counts)");
    return m;
  }
  function readActions(where, d) {
    const lit = { type: "literal", values: ACTIONS };
    const m = readModel(where, d, {
      win: { ...lit, def: "ship_treatment" }, loss: { ...lit, def: "keep_control" },
      horizon: { ...lit, def: "keep_control" }, guardrail_breach: { ...lit, def: "keep_control" },
    });
    if (m.guardrail_breach !== "keep_control") bad("a guardrail breach must keep control");
    if (m.loss !== "keep_control") bad("a loss must keep control");
    return m;
  }
  function readSigner(where, d) {
    const m = readModel(where, d, { name: { type: "str" }, public_key: { type: "str" } });
    try { decodePublic(m.public_key); } catch (e) { bad(`${where}.public_key: ${e.message}`); }
    return m;
  }
  const DURATION = /^([1-9][0-9]{0,4})([dh])$/;
  function parseDuration(text) {
    const m = typeof text === "string" ? DURATION.exec(text) : null;
    if (!m) bad(`expires_after must be a whole number of days or hours, like '14d' or '36h', not ${pyRepr(text)}`);
    const n = parseInt(m[1], 10), seconds = n * (m[2] === "d" ? 86400 : 3600);
    if (seconds > 365 * 86400) bad("expires_after must be at most 365 days");
    return seconds;
  }
  function readValidity(where, d) {
    const m = readModel(where, d, {
      start_within_days: { type: "int", def: 30 }, expires_after: { type: "str", optional: true, def: null },
    });
    if (!(m.start_within_days >= 1 && m.start_within_days <= 365)) bad("start_within_days must be between 1 and 365");
    if (m.expires_after !== null) parseDuration(m.expires_after);
    return m;
  }
  function readDesign(where, d) {
    const m = readModel(where, d, {
      baseline_rate: { type: "float", optional: true, def: null }, min_relative_lift: { type: "float", optional: true, def: null },
      power: { type: "float", optional: true, def: null }, override_reason: { type: "str", optional: true, def: null },
    });
    m.override_reason = nfc(m.override_reason);
    return m;
  }
  function readHealth(where, d) {
    return readModel(where, d, { block_ship_when_unhealthy: { type: "bool", def: true } });
  }
  function readAutonomy(where, d) {
    const m = readModel(where, d, { without_confirmation: { type: "liststr" } });
    const v = m.without_confirmation;
    if (!v.length) bad("autonomy.without_confirmation must list at least one action, or leave [autonomy] out");
    if (new Set(v).size !== v.length) bad("autonomy.without_confirmation lists an action twice");
    for (const a of v) {
      if (a === "ship_treatment") bad("ship_treatment can never run without the owner's tap");
      if (a !== "keep_control") bad(`unknown action ${pyReprStr(a)} in autonomy.without_confirmation; only keep_control may be listed`);
    }
    return m;
  }
  function readAmendment(where, d) {
    const m = readModel(where, d, {
      supersedes: { type: "str" }, reason: { type: "str" },
      action_now: { type: "literal", values: ACTIONS, optional: true, def: null },
    });
    m.reason = nfc(m.reason);
    return m;
  }
  function comparisonAlpha(alpha, m) { return m > 1 ? alpha / m : alpha; }
  function plannedTable(horizon, alpha) {
    const k = horizon.looks;
    const fractions = [];
    for (let i = 1; i <= k; i++) fractions.push(i / k);
    const zs = spendingBoundaries(fractions, alpha, true);
    return fractions.map((t, i) => ({
      look: i + 1, fraction: pyRound(t, 6), identities_per_arm: Math.ceil(horizon.identities_per_arm * t),
      z: zs[i] === null ? null : pyRound(zs[i], 4),
      chance_to_win: zs[i] === null ? null : pyRound(zToChance(zs[i]), 6),
    }));
  }
  function readContract(data) {
    const c = readModel("contract", data, {
      ulysses_contract: { type: "int", def: SCHEMA_VERSION },
      experiment: { type: "model", read: readExperiment },
      hypothesis: { type: "str" },
      primary_metric: { type: "model", read: (w, d) => readModel(w, d, { name: { type: "str" }, direction: { type: "literal", values: ["increase", "decrease"] } }) },
      guardrails: { type: "listmodel", read: readGuardrail, def: () => [] },
      horizon: { type: "model", read: readHorizon },
      boundary: { type: "model", read: readBoundary },
      actions: { type: "model", read: readActions, def: () => readActions("actions", {}) },
      owner: { type: "model", read: readSigner },
      second_signer: { type: "model", read: readSigner },
      validity: { type: "model", read: readValidity, def: () => readValidity("validity", {}) },
      require_guardrail_results_to_ship: { type: "bool", def: true },
      design: { type: "model", read: readDesign, optional: true, def: null },
      amendment: { type: "model", read: readAmendment, optional: true, def: null },
      sample_ratio: { type: "model", read: readSampleRatio, optional: true, def: null },
      health: { type: "model", read: readHealth, optional: true, def: null },
      autonomy: { type: "model", read: readAutonomy, optional: true, def: null },
    });
    if (c.ulysses_contract !== SCHEMA_VERSION) bad(`unsupported contract version ${c.ulysses_contract}`);
    if (!c.hypothesis.trim()) bad("hypothesis must not be empty");
    c.hypothesis = nfc(c.hypothesis);
    if (c.owner.name === c.second_signer.name || c.owner.public_key === c.second_signer.public_key) {
      bad("the second signer must be a different person with a different key");
    }
    const names = c.guardrails.map((g) => g.name);
    if (new Set(names).size !== names.length) bad("guardrail names must be unique");
    if (names.includes(c.primary_metric.name)) bad("the primary metric cannot also be a guardrail");
    const m = treatmentsOf(c).length;
    if (m > 1 && c.boundary.multiplicity === null) bad("several treatments need boundary.multiplicity (bonferroni) to split alpha across them");
    if (m === 1 && c.boundary.multiplicity !== null) bad("boundary.multiplicity applies only with more than one treatment");
    if (c.sample_ratio !== null) {
      const a = new Set(Object.keys(c.sample_ratio.split)), b = new Set(armsOf(c));
      if (a.size !== b.size || [...a].some((x) => !b.has(x))) bad("sample_ratio.split must name exactly the arms of the experiment");
    }
    if (c.autonomy !== null) {
      const assigned = new Set([c.actions.win, c.actions.loss, c.actions.horizon, c.actions.guardrail_breach]);
      if (c.validity.expires_after !== null) assigned.add(EXPIRED_ACTION);
      for (const a of c.autonomy.without_confirmation) {
        if (!assigned.has(a)) bad(`autonomy.without_confirmation lists ${pyReprStr(a)}, which the contract assigns to no outcome`);
      }
    }
    const expected = plannedTable(c.horizon, comparisonAlpha(c.boundary.alpha, m));
    if (c.boundary.planned.length !== expected.length) bad("boundary.planned must have one row per look; regenerate it with `ulysses contract fix`");
    c.boundary.planned.forEach((got, j) => {
      const want = expected[j];
      for (const k of ["look", "fraction", "identities_per_arm", "z", "chance_to_win"]) {
        if (!(got[k] === want[k])) {
          bad(`boundary.planned look ${got.look} does not match the signed spending rule (expected z=${pyRepr(want.z, true)}, chance_to_win=${pyRepr(want.chance_to_win, true)}); the table was edited or computed with other settings`);
        }
      }
    });
    return c;
  }
  // model_dump(mode="json", exclude_none=True), with float markers kept.
  function dropNone(v) {
    if (Array.isArray(v)) {
      const a = v.map(dropNone);
      v.forEach((_, j) => { if (isFloatAt(v, j)) markFloat(a, j); });
      return a;
    }
    if (v && typeof v === "object") {
      const o = {};
      for (const k of Object.keys(v)) {
        if (v[k] === null || v[k] === undefined) continue;
        o[k] = dropNone(v[k]);
        if (isFloatAt(v, k)) markFloat(o, k);
      }
      return o;
    }
    return v;
  }
  function contractHash(c) { return contentHash(dropNone(c)); }
  function contractFromTOML(text) {
    const c = readContract(parseTOML(text));
    const h = contractHash(c);
    c.hash = h;
    return c;
  }
  const comparisonsOf = (c) => treatmentsOf(c).length;
  const cAlpha = (c) => comparisonAlpha(c.boundary.alpha, comparisonsOf(c));
  function actionFor(c, outcome) {
    if (outcome === "expired") return c.validity.expires_after !== null ? EXPIRED_ACTION : null;
    if (["win", "loss", "horizon", "guardrail_breach"].includes(outcome)) return c.actions[outcome];
    return null;
  }
  function autonomous(c, action) {
    return c.autonomy !== null && action !== "ship_treatment" && c.autonomy.without_confirmation.includes(action);
  }
  const sameSigner = (a, b) => a.name === b.name && a.public_key === b.public_key;

  // ======================================================================== one look (decision.py)
  const FIRES = new Set(["win", "loss", "horizon", "guardrail_breach", "expired"]);
  const DECIDES = new Set(["win", "loss", "horizon", "guardrail_breach"]);

  function pct(x) {
    if (x === null || x === undefined) return "n/a";
    requireNumber(x, "pct");
    for (const places of [2, 4, 6, 8]) {
      const text = pyFixed(x * 100, places);
      const f = parseFloat(text);
      if ((f > 0 && f < 100) || x === 0 || x === 1) return text + "%";
    }
    return pyFixed(x * 100, 8) + "%";
  }
  function nextPlannedFraction(looks, lastFraction) {
    for (let j = 1; j <= looks; j++) { const f = j / looks; if (f > lastFraction + 1e-6) return f; }
    return 1.0;
  }
  function observationFromSnapshot(c, snap) {
    const ref = c.experiment;
    if (snap === null || snap === undefined) return { identities_control: 0, identities_treatment: 0, chance_to_win: null, guardrail_chance_worse: {}, identities: null, arm_chance: null, arm_guardrail_worse: null };
    const metricsRaw = snap.metrics || {};
    const metric = (name) => {
      if (!Object.prototype.hasOwnProperty.call(metricsRaw, name)) return null;
      const m = metricsRaw[name];
      const ctw = m.chance_to_win === undefined ? null : m.chance_to_win;
      const direction = pyTruthy(m.direction) ? m.direction : "up";
      if (ctw === null) return { inc: null };
      if (direction === "down") { requireNumber(ctw, "chance_to_win"); return { inc: 1.0 - ctw }; }
      return { inc: ctw };
    };
    const single = comparisonsOf(c) === 1;
    const primary = (arm) => {
      const name = c.primary_metric.name;
      let m = metric(`${name}@${arm}`);
      if (m === null && arm === ref.treatment && single) m = metric(name);
      const inc = m === null ? null : m.inc;
      if (inc === null) return null;
      if (c.primary_metric.direction === "increase") return inc;
      requireNumber(inc, "chance_to_win");
      return 1.0 - inc;
    };
    const worse = (arm) => {
      const out = {};
      for (const g of c.guardrails) {
        let m = metric(`${g.name}@${arm}`);
        if (m === null && arm === ref.treatment && single) m = metric(g.name);
        const inc = m === null ? null : m.inc;
        if (inc !== null && g.direction !== "not_increase") requireNumber(inc, "chance_to_win");
        out[g.name] = inc === null ? null : g.direction === "not_increase" ? inc : 1.0 - inc;
      }
      return out;
    };
    const idsRaw = snap.identities || {};
    const get = (a) => (Object.prototype.hasOwnProperty.call(idsRaw, a) ? Math.trunc(idsRaw[a]) : 0);
    const ids = {};
    for (const a of armsOf(c)) ids[a] = get(a);
    if (single) {
      return { identities_control: get(ref.control), identities_treatment: get(ref.treatment), chance_to_win: primary(ref.treatment),
        guardrail_chance_worse: worse(ref.treatment), identities: ids, arm_chance: null, arm_guardrail_worse: null };
    }
    const armChance = {}, armWorse = {};
    for (const a of treatmentsOf(c)) { armChance[a] = primary(a); armWorse[a] = worse(a); }
    return { identities_control: get(ref.control), identities_treatment: get(ref.treatment), chance_to_win: armChance[ref.treatment],
      guardrail_chance_worse: armWorse[ref.treatment], identities: ids, arm_chance: armChance, arm_guardrail_worse: armWorse };
  }
  function evaluate(c, hist, obs, elapsedSeconds) {
    const d = evaluateRaw(c, hist, obs);
    const limit = c.validity.expires_after === null ? null : parseDuration(c.validity.expires_after);
    if (limit === null || elapsedSeconds === null || elapsedSeconds === undefined) return d;
    const elapsed = Math.max(0, Math.trunc(elapsedSeconds));
    const info = { expires_after: c.validity.expires_after, expires_after_seconds: limit, elapsed_seconds: elapsed, expired: elapsed >= limit };
    if (!info.expired || DECIDES.has(d.outcome)) return { ...d, expiry: info };
    return { ...d, outcome: "expired", action: EXPIRED_ACTION, next_look_at_identities: null, expiry: info };
  }
  function evaluateRaw(c, hist, obs) {
    const h = c.horizon, ref = c.experiment;
    const m = comparisonsOf(c), multi = m > 1;
    const treatments = treatmentsOf(c);
    const counts = {};
    if (obs.identities !== null) for (const a of armsOf(c)) counts[a] = obs.identities[a] === undefined ? 0 : obs.identities[a];
    else { counts[ref.control] = obs.identities_control; counts[ref.treatment] = obs.identities_treatment; }
    const chances = {};
    if (obs.arm_chance !== null) for (const a of treatments) chances[a] = obs.arm_chance[a] === undefined ? null : obs.arm_chance[a];
    else chances[ref.treatment] = obs.chance_to_win;
    const worseAll = {};
    if (obs.arm_guardrail_worse !== null) for (const a of treatments) worseAll[a] = { ...(obs.arm_guardrail_worse[a] || {}) };
    else worseAll[ref.treatment] = { ...obs.guardrail_chance_worse };

    const n = Math.min(...Object.values(counts));
    const bigN = h.identities_per_arm;
    let t = pyRound(Math.min(Math.max(n / bigN, 0), 1), 6);
    const lastN = hist.length ? hist[hist.length - 1].identities : 0.0;
    const last = pyRound(lastN / bigN, 6);
    const nxt = nextPlannedFraction(h.looks, last);
    const nextN = Math.ceil(nxt * bigN - 1e-9);
    const k = hist.length + 1;
    const final = n >= bigN;
    if (final) t = 1.0;
    const scheduled = (final || n >= nextN) && pyRound(n / bigN, 6) > last;
    const haveAll = Object.values(chances).every((x) => x !== null);
    const counted = scheduled && (haveAll || final);
    const overrun = n > bigN;
    const fr = hist.map((x) => pyRound(x.identities / (overrun ? n : bigN), overrun ? 12 : 6));
    const tB = t;

    const grows = [];
    for (const arm of treatments) {
      for (const g of c.guardrails) {
        const wRaw = (worseAll[arm] || {})[g.name];
        let w = wRaw === undefined ? null : wRaw;
        const a = g.alpha / m;
        let b = null;
        if (counted) {
          const key = multi ? `${g.name}@${arm}` : g.name;
          b = nextOneSided(fr, hist.map((x) => (x.guardrails[key] === undefined ? null : x.guardrails[key])), tB, a, final).boundary;
        }
        if (!counted) w = null;
        const z = w === null ? null : pyRound(chanceToZ(w), 4);
        let state;
        if (!counted) state = wRaw === null || wRaw === undefined ? "no_result" : "watch";
        else if (w === null) state = "no_result";
        else if (b !== null && z !== null && z >= b) state = "breach";
        else state = "pass";
        const row = { name: g.name, direction: g.direction, chance_worse: w, z, boundary_z: b === null ? null : pyRound(b, 4),
          boundary_chance: zToChance(b), state };
        if (counted) row.boundary_applied = b;
        if (multi) row.arm = arm;
        grows.push(row);
      }
    }
    let sr = null;
    if (c.sample_ratio !== null) sr = srmCheck(counts, c.sample_ratio.split, c.sample_ratio.p_threshold, c.sample_ratio.min_total);
    const raw = {}, zs = {};
    for (const a of Object.keys(chances)) { raw[a] = chances[a] === null ? null : chanceToZ(chances[a]); zs[a] = raw[a] === null ? null : pyRound(raw[a], 4); }
    let lead = ref.treatment;
    if (multi) {
      let best = null;
      for (const a of treatments) if (zs[a] !== null && (best === null || zs[a] > zs[best])) best = a;
      if (best !== null) lead = best;
    }
    const leadChance = counted ? (chances[lead] === undefined ? null : chances[lead]) : null;
    const base = { looks_planned: h.looks, fraction: t, identities_per_arm: n, chance_to_win: leadChance, guardrails: grows };
    const mk = (o) => ({ ...base, guardrail: null, boundary_z: null, boundary_chance: null, boundary_applied: null, expiry: null, ...o });

    if (!scheduled) return mk({ outcome: "watch", action: null, counted: false, look_number: null, next_look_at_identities: nextN });
    if (!counted) return mk({ outcome: "not_ready", action: null, counted: false, look_number: null, next_look_at_identities: nextN });
    const nb = nextTwoSided(fr, hist.map((x) => x.boundary), tB, cAlpha(c), final);
    const breach = grows.find((r) => r.state === "breach");
    if (breach) return mk({ outcome: "guardrail_breach", action: c.actions.guardrail_breach, counted: true, look_number: k, next_look_at_identities: null, guardrail: breach.name });
    if (Object.values(chances).every((x) => x === null)) return mk({ outcome: "horizon", action: c.actions.horizon, counted: true, look_number: k, next_look_at_identities: null });
    const b = nb.boundary, bCh = zToChance(b);
    const rows = treatments.map((a) => {
      const z = raw[a];
      let state;
      if (z === null) state = "no_result";
      else if (b === null) state = "within";
      else if (z >= b) state = "above";
      else if (z <= -b) state = "below";
      else state = "within";
      return { arm: a, chance_to_win: chances[a], z: zs[a], state };
    });
    const common = { counted: true, look_number: k, boundary_z: b === null ? null : pyRound(b, 4), boundary_chance: bCh, boundary_applied: b };
    const silentAll = grows.filter((r) => r.state === "no_result");
    const srmBad = sr !== null && sr.state === "mismatch";
    const following = () => Math.ceil(nextPlannedFraction(h.looks, t) * h.identities_per_arm - 1e-9);
    const crossers = rows.filter((r) => r.state === "above");
    if (crossers.length) {
      let win = crossers[0];
      for (const r of crossers) if (raw[r.arm] > raw[win.arm]) win = r;
      const winner = win.arm;
      const silent = silentAll.filter((r) => !multi || r.arm === winner);
      const cw = { ...common, chance_to_win: win.chance_to_win };
      if ((silent.length && c.require_guardrail_results_to_ship) || srmBad) {
        if (final) return mk({ ...cw, outcome: "horizon", action: c.actions.horizon, next_look_at_identities: null });
        return mk({ ...cw, outcome: "hold", action: null, next_look_at_identities: following() });
      }
      return mk({ ...cw, outcome: "win", action: c.actions.win, next_look_at_identities: null, winner });
    }
    if (b !== null && rows.length && rows.every((r) => r.state === "below")) return mk({ ...common, outcome: "loss", action: c.actions.loss, next_look_at_identities: null });
    if (final) return mk({ ...common, outcome: "horizon", action: c.actions.horizon, next_look_at_identities: null });
    return mk({ ...common, outcome: "hold", action: null, next_look_at_identities: following() });
  }
  function countedLook(d) {
    const gs = {};
    for (const r of d.guardrails) gs[r.arm ? `${r.name}@${r.arm}` : r.name] = "boundary_applied" in r ? r.boundary_applied : r.boundary_z;
    return { identities: d.identities_per_arm, boundary: d.boundary_applied, guardrails: gs };
  }

  // ======================================================================== the verifier (verify.py)
  const BUNDLE_VERSION = 1, MARK = "[Ulysses]", CONTROL_KEY = "control";
  const HASH_RE = /sha256:[0-9a-f]{64}/g;
  const GOVERNED_RE = /Governed by stop contract (sha256:[0-9a-f]{64})/g;
  const AMENDMENT_RE = /Amendment (sha256:[0-9a-f]{64}) supersedes ([0-9a-f]{12})/g;
  const FIRED_RE = /Contract ([0-9a-f]{12}) fired: ([a-z ]+)\. Executed '([a-z ]+)'.*now serves (\S+) to everyone/g;
  const MONTH = "(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\\.?";
  const TS_PATTERNS = [
    /\b(19|20)\d{2}-\d{2}-\d{2}\b/,
    /\b(19|20)\d{2}\/\d{1,2}\/\d{1,2}\b/,
    /\b\d{1,2}[/.-]\d{1,2}[/.-](19|20)\d{2}\b/,
    new RegExp("\\b" + MONTH + "\\s+\\d{1,2}(st|nd|rd|th)?,?\\s+(19|20)\\d{2}\\b", "i"),
    new RegExp("\\b\\d{1,2}(st|nd|rd|th)?\\s+" + MONTH + ",?\\s+(19|20)\\d{2}\\b", "i"),
    /\b\d{2}:\d{2}:\d{2}\b/,
    /T\d{2}:\d{2}/,
    /\b1[5-9]\d{8}\.\d+\b/,
  ];
  const TS_KEYS = /^(as_of|time|timestamp|date|datetime)$|_at$/i;
  const epochLike = (v) => (v >= 1e9 && v < 2e10) || (v >= 1e12 && v < 2e13);
  const findall = (re, s) => Array.from(s.matchAll(re));

  function findTimestamps(bundle) {
    const hits = [];
    function walk(v, path, isFloat) {
      if (Array.isArray(v)) v.forEach((x, i) => walk(x, `${path}[${i}]`, isFloatAt(v, i)));
      else if (v && typeof v === "object") {
        for (const k of Object.keys(v)) {
          if (TS_KEYS.test(k)) hits.push(`${path}.${k}: a key named as a time`);
          walk(v[k], `${path}.${k}`, isFloatAt(v, k));
        }
      } else if (typeof v === "number") {
        if (Number.isFinite(v) && epochLike(Math.abs(v))) hits.push(`${path}: ${pyRepr(v, isFloat)}`);
      } else if (typeof v === "string") {
        for (const pat of TS_PATTERNS) { const m = pat.exec(v); if (m) { hits.push(`${path}: ${m[0]}`); break; } }
      }
    }
    walk(bundle, "$", false);
    return hits;
  }

  const isObj = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
  const optT = (v, t) => v === null || v === undefined || t(v);
  const isStr = (v) => typeof v === "string";
  const get = (o, k) => (o && Object.prototype.hasOwnProperty.call(o, k) ? o[k] : null);

  function shapeProblem(bundle) {
    if (!isObj(bundle)) return `the bundle is a JSON ${pyTypeName(bundle)}, not an object`;
    const ref = get(bundle, "experiment");
    if (!isObj(ref) || !isStr(get(ref, "environment")) || !isPyInt(ref, "experiment_id")) {
      return "experiment must be an object with a string environment and an integer experiment_id";
    }
    for (const key of ["contracts", "looks", "outcomes", "deviations"]) {
      const v = get(bundle, key);
      if (!optT(v, Array.isArray) || !(v || []).every(isObj)) return `${key} must be a list of objects`;
    }
    const contracts = get(bundle, "contracts") || [];
    for (let i = 0; i < contracts.length; i++) {
      const c = contracts[i];
      if (!isStr(get(c, "hash")) || !isStr(get(c, "toml"))) return `contracts[${i}] needs a string hash and a string toml`;
      const sigs = get(c, "signatures");
      if (!optT(sigs, Array.isArray) || !(sigs || []).every((x) => isObj(x) && optT(get(x, "role"), isStr) && optT(get(x, "signer"), isStr) && optT(get(x, "signature"), isStr))) {
        return `contracts[${i}].signatures must be a list of objects with string role, signer and signature`;
      }
    }
    const keys = get(bundle, "public_keys");
    if (!optT(keys, isObj) || !Object.values(keys || {}).every(isStr)) return "public_keys must map signer names to key strings";
    const rots = get(bundle, "key_rotations");
    if (!optT(rots, Array.isArray) || !(rots || []).every((r) => isObj(r) && ["signer", "old_key", "new_key", "signature"].every((k) => isStr(get(r, k))) && isPyInt(r, "seq"))) {
      return "key_rotations must be a list of objects with string signer, old_key, new_key, signature and integer seq";
    }
    const seqs = new Set();
    const looks = get(bundle, "looks") || [];
    for (let i = 0; i < looks.length; i++) {
      const lk = looks[i];
      if (!isStr(get(lk, "id")) || !isPyInt(lk, "seq") || !isStr(get(lk, "contract_hash"))) return `looks[${i}] needs a string id, an integer seq and a string contract_hash`;
      if (seqs.has(lk.seq)) return `looks[${i}] repeats seq ${lk.seq}`;
      seqs.add(lk.seq);
      if (!isObj(get(lk, "recorded"))) return `looks[${i}].recorded must be an object`;
      const rg = get(lk.recorded, "guardrails");
      if (!optT(rg, Array.isArray) || !(rg || []).every(isObj)) return `looks[${i}].recorded.guardrails must be a list of objects`;
      const rx = get(lk.recorded, "expiry");
      if (rx !== null && (!isObj(rx) || !isPyInt(rx, "elapsed_seconds"))) return `looks[${i}].recorded.expiry must be an object with an integer elapsed_seconds`;
      const snap = get(lk, "flagsmith");
      if (snap !== null) {
        if (!isObj(snap)) return `looks[${i}].flagsmith must be an object or null`;
        const ids = get(snap, "identities"), metrics = get(snap, "metrics");
        if (!optT(ids, isObj) || !Object.keys(ids || {}).every((k) => isPyInt(ids, k))) return `looks[${i}].flagsmith.identities must map variations to integers`;
        if (!optT(metrics, isObj) || !Object.values(metrics || {}).every(isObj)) return `looks[${i}].flagsmith.metrics must map metric names to objects`;
      }
    }
    const outcomes = get(bundle, "outcomes") || [];
    for (let i = 0; i < outcomes.length; i++) {
      const p = outcomes[i];
      if (!isStr(get(p, "id")) || !optT(get(p, "look_id"), isStr) || !optT(get(p, "contract_hash"), isStr)) {
        return `outcomes[${i}] needs a string id, and look_id and contract_hash must be strings or null`;
      }
      for (const k of ["outcome", "action", "state", "confirm_signer", "confirm_signature", "authorised_by"]) {
        if (!optT(get(p, k), isStr)) return `outcomes[${i}].${k} must be a string or null`;
      }
      if (![null, "owner_tap", "signed_autonomy"].includes(get(p, "authorised_by"))) return `outcomes[${i}].authorised_by must be owner_tap or signed_autonomy`;
      if (!optT(get(p, "result"), isObj)) return `outcomes[${i}].result must be an object or null`;
    }
    const fs = get(bundle, "flagsmith_final");
    if (fs !== null) {
      if (!isObj(fs)) return "flagsmith_final must be an object or null";
      if (!optT(get(fs, "hypothesis"), isStr) || !optT(get(fs, "status"), isStr)) return "flagsmith_final.hypothesis and status must be strings or null";
      const vs = get(fs, "variations");
      if (!optT(vs, Array.isArray) || !(vs || []).every(isObj)) return "flagsmith_final.variations must be a list of objects";
    }
    if (!optT(get(bundle, "traffic"), isObj)) return "traffic must be an object or null";
    return null;
  }

  /**
   * Every check on `bundle` (parsed with parseJSON, so float markers are kept), one {status, name, reason} each.
   * opts: trustedKeys {name: key}, expectHash, engine ("webcrypto" | "pure"; default: WebCrypto when it
   * supports Ed25519). flagsmith_live is always false here: a browser does not read Flagsmith.
   */
  async function verifyBundle(bundle, opts = {}) {
    const checks = [];
    const add = (status, name, reason) => checks.push({ status, name, reason });
    const engine = opts.engine || ((await webcryptoAvailable()) ? "webcrypto" : "pure");
    if (!isObj(bundle) || !pyEq(get(bundle, "ulysses_bundle"), BUNDLE_VERSION) || typeof get(bundle, "ulysses_bundle") === "string") {
      const found = isObj(bundle) ? pyRepr(get(bundle, "ulysses_bundle"), isFloatAt(bundle, "ulysses_bundle")) : pyReprStr(pyTypeName(bundle));
      add("FAIL", "bundle format", `expected ulysses_bundle ${BUNDLE_VERSION}, found ${found}`);
      return checks;
    }
    const problem = shapeProblem(bundle);
    if (problem) { add("FAIL", "bundle format", problem); return checks; }
    try {
      await runChecks(bundle, add, opts.trustedKeys || {}, opts.expectHash || null, engine);
      for (const [status, name, reason] of bundleCounterChecks(bundle)) add(status, name, reason);
    } catch (exc) {
      add("FAIL", "bundle format", `the verifier could not read this bundle: ${exc.kind || exc.name || "Error"}: ${exc.message}`);
    }
    return checks;
  }

  async function runChecks(bundle, add, trustedKeys, expectHash, engine) {
    const ref = bundle.experiment;
    const env = ref.environment, eid = ref.experiment_id;
    add("PASS", "bundle format", `version ${BUNDLE_VERSION}, experiment ${eid}`);
    const ts = findTimestamps(bundle);
    if (ts.length) add("FAIL", "no timestamps", `${ts.length} found, first ${ts[0]}`);
    const src = " (as exported, not read from Flagsmith)";
    const registrySaid = "the bundle's registry lists";

    // ---- contracts
    const contracts = new Map();
    const chain = [];
    const entries = get(bundle, "contracts") || [];
    for (let i = 0; i < entries.length; i++) {
      const entry = entries[i];
      const claimed = get(entry, "hash") === null ? "" : entry.hash;
      const label = `contract ${i + 1} hash`;
      let c;
      try {
        c = contractFromTOML(get(entry, "toml") === null ? "" : entry.toml);
      } catch (exc) { // any parse or validation error is the finding, as in verify.py
        add("FAIL", label, `the contract text does not parse as a valid contract: ${String(exc.message).split("\n")[0]}`);
        continue;
      }
      const h = c.hash;
      if (h !== claimed) { add("FAIL", label, `the contract text hashes to ${h}, the bundle claims ${claimed}`); continue; }
      if (contracts.has(h)) { add("FAIL", label, `${h} appears twice in the bundle`); continue; }
      add("PASS", label, `the contract text hashes to ${h}`);
      contracts.set(h, c);
      chain.push(h);
      if (c.experiment.environment !== env || c.experiment.experiment !== eid) {
        add("FAIL", `contract ${shortHash(h)} experiment`, `the contract governs experiment ${c.experiment.experiment}, the bundle is for ${eid}`);
      }
      const sigs = new Map();
      for (const s of get(entry, "signatures") || []) sigs.set(get(s, "role"), s);
      const roles = c.amendment ? ["owner", "second_signer"] : ["owner"];
      for (const role of ["owner", "second_signer"]) {
        const named = role === "owner" ? c.owner : c.second_signer;
        const s = sigs.has(role) ? sigs.get(role) : null;
        const rname = role.replace("_", " ");
        const name = `contract ${shortHash(h)} ${rname} signature`;
        if (s === null) { if (roles.includes(role)) add("FAIL", name, `no ${rname} signature; this contract needs one`); continue; }
        if (get(s, "signer") !== named.name) { add("FAIL", name, `signed by ${pyRepr(get(s, "signer"))}, the contract names ${pyReprStr(named.name)}`); continue; }
        try {
          await sigVerify(engine, named.public_key, contractMessage(h, role), get(s, "signature") || "");
        } catch (exc) {
          if (!(exc instanceof SignatureError)) throw exc;
          add("FAIL", name, `${exc.message} (key ${named.public_key} named in the contract for ${named.name})`);
          continue;
        }
        add("PASS", name, `${named.name}'s signature verifies against ${named.public_key}, the key in the contract`);
      }
    }
    for (let j = 1; j < chain.length; j++) {
      const prev = chain[j - 1], h = chain[j];
      const c = contracts.get(h);
      if (!c.amendment) add("FAIL", `contract ${shortHash(h)} chain`, "a later contract in the chain is not an amendment");
      else if (c.amendment.supersedes !== prev) add("FAIL", `contract ${shortHash(h)} chain`, `supersedes ${c.amendment.supersedes}, but the contract before it is ${prev}`);
      else {
        add("PASS", `contract ${shortHash(h)} chain`, `amendment supersedes ${shortHash(prev)}: ${c.amendment.reason}`);
        const old = contracts.get(prev);
        if (!(sameSigner(old.owner, c.owner) && sameSigner(old.second_signer, c.second_signer))) add("FAIL", `contract ${shortHash(h)} signers`, "the amendment changes who signs");
      }
    }
    if (chain.length && contracts.get(chain[0]).amendment && !contracts.has(contracts.get(chain[0]).amendment.supersedes)) {
      add("PASS", `contract ${shortHash(chain[0])} chain`, "the first contract here is an amendment of a contract that never started");
    }
    if (!chain.length) { add("FAIL", "contracts", "no contract in the bundle could be checked"); return; }

    // ---- key rotations
    const rotatedTo = new Map();
    for (const r of get(bundle, "key_rotations") || []) {
      const label = `key rotation ${r.signer} #${r.seq}`;
      const msg = rotationMessage(r.signer, r.old_key, r.new_key, String(r.seq));
      if (await sigIsValid(engine, r.old_key, msg, r.signature)) {
        rotatedTo.set(r.signer + "\u0000" + r.old_key, r.new_key);
        add("PASS", label, `${r.old_key} handed ${r.signer} to ${r.new_key}, signed by the old key`);
      } else add("FAIL", label, `the rotation to ${r.new_key} is not signed by the key it replaced, ${r.old_key}`);
    }
    const rotated = (name, frm, to) => {
      const seen = new Set([frm]);
      while (rotatedTo.has(name + "\u0000" + frm)) {
        frm = rotatedTo.get(name + "\u0000" + frm);
        if (frm === to) return true;
        if (seen.has(frm)) return false;
        seen.add(frm);
      }
      return false;
    };

    // ---- public keys
    const registry = get(bundle, "public_keys") || {};
    const namedKeys = new Map();
    for (const c of contracts.values()) {
      for (const s of [c.owner, c.second_signer]) {
        if (!namedKeys.has(s.name)) namedKeys.set(s.name, s.public_key);
        if (namedKeys.get(s.name) !== s.public_key) add("FAIL", `public key ${s.name}`, "contracts in the chain name different keys for the same signer");
      }
    }
    let pinnedKeys = 0;
    for (const name of [...namedKeys.keys()].sort(cmpCodePoints)) {
      const key = namedKeys.get(name);
      const reg = Object.prototype.hasOwnProperty.call(registry, name) ? registry[name] : null;
      const trusted = Object.prototype.hasOwnProperty.call(trustedKeys, name) ? trustedKeys[name] : null;
      if (trusted !== null && trusted !== key) add("FAIL", `public key ${name}`, `the contract names ${key}; you trust ${trusted}`);
      else if (reg !== null && reg !== key && !rotated(name, key, reg)) add("FAIL", `public key ${name}`, `${registrySaid} ${reg}, the contract names ${key}`);
      else if (reg !== null && reg !== key) add("PASS", `public key ${name}`, `the contract names ${key}; ${name} later rotated to ${reg} by rotations each signed by the key it replaced`);
      else if (trusted !== null) { pinnedKeys++; add("PASS", `public key ${name}`, `matches the key you supplied, ${key}`); }
      else add("PASS", `public key ${name}`, `the contract names ${key}` + (reg ? ` and ${registrySaid} the same key` : ""));
    }
    for (const name of Object.keys(trustedKeys).sort(cmpCodePoints)) {
      if (!namedKeys.has(name)) add("FAIL", `public key ${name}`, "you supplied a key for a signer no contract names");
    }

    // ---- Flagsmith's hypothesis
    const fs = get(bundle, "flagsmith_final");
    let governingStart = null;
    if (fs === null) {
      const missing = Object.prototype.hasOwnProperty.call(bundle, "flagsmith_final_missing") ? bundle.flagsmith_final_missing : "not read";
      add("SKIP", `hypothesis in Flagsmith${src}`, `the bundle carries no Flagsmith state (${pyStr(missing, isFloatAt(bundle, "flagsmith_final_missing"))})`);
    } else {
      const hyp = get(fs, "hypothesis") || "";
      const started = findall(GOVERNED_RE, hyp).map((m) => m[1]);
      const unknown = [...new Set(findall(HASH_RE, hyp).map((m) => m[0]).filter((h) => !contracts.has(h)))].sort();
      if (unknown.length) add("FAIL", `hypothesis in Flagsmith${src}`, `names ${unknown[0]}, which matches no contract text in this bundle`);
      else if (!started.length) add("FAIL", `hypothesis in Flagsmith${src}`, "names no governing contract");
      else if (new Set(started).size > 1) add("FAIL", `hypothesis in Flagsmith${src}`, `names ${new Set(started).size} different governing contracts`);
      else {
        governingStart = started[0];
        const later = chain.slice(chain.indexOf(governingStart) + 1);
        const amended = new Set(findall(AMENDMENT_RE, hyp).map((m) => m[1]));
        const missing = later.filter((h) => !amended.has(h));
        if (missing.length) add("FAIL", `hypothesis in Flagsmith${src}`, `amendment ${missing[0]} is not recorded on the experiment`);
        else add("PASS", `hypothesis in Flagsmith${src}`, `names ${governingStart} as the governing contract`
          + (later.length ? ` and ${later.length} amendment(s), all in this bundle` : ", whose text is in this bundle"));
      }
      const devs = hyp.split(/\r\n|[\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029]/).filter((ln) => ln.startsWith(MARK) && ln.includes("Deviation"));
      if (devs.length) add("FAIL", `deviations in Flagsmith${src}`, `${devs.length} deviation line(s): ${Array.from(devs[0]).slice(0, 160).join("")}`);
    }

    // ---- trust anchor
    if (expectHash) {
      if (contracts.has(expectHash)) add("PASS", "trust anchor", `the contract hash you pinned, ${expectHash}, is in this bundle's verified chain, so the signers' keys come from the contract you named`);
      else add("FAIL", "trust anchor", `you pinned ${expectHash}; no contract in this bundle has that hash`);
    } else if (namedKeys.size && pinnedKeys === namedKeys.size) {
      add("PASS", "trust anchor", "every signer's key is one you supplied with --trust-key");
    } else {
      add("SKIP", "trust anchor", "nothing outside the bundle pins it: its contract text, keys, registry and Flagsmith lines all come from "
        + "the exporter, who could build a self-consistent bundle with fresh keys. Pin it with --expect-hash <the "
        + "hash on the experiment in Flagsmith>, --trust-key NAME=KEY for every signer, or --check-flagsmith");
    }
    const devs = get(bundle, "deviations") || [];
    if (devs.length) add("FAIL", "deviations recorded", `${devs.length} change(s) outside the contract, first: ${pyStr(get(devs[0], "log"), isFloatAt(devs[0], "log"))}`);
    else add("PASS", "deviations recorded", "none");

    // ---- looks
    const looks = (get(bundle, "looks") || []).slice().sort((a, b) => a.seq - b.seq);
    const recomputed = new Map();
    const counted = [];
    const firstFire = new Map();
    let lastElapsed = null;
    for (const lk of looks) {
      const lid = lk.id, name = `look ${lk.seq} (${lid})`, h = lk.contract_hash;
      const c = contracts.get(h);
      if (!c) { add("FAIL", name, `recorded under ${h}, which is not a verified contract in this bundle`); continue; }
      const obs = observationFromSnapshot(c, get(lk, "flagsmith"));
      const rec = lk.recorded;
      const diffs = [];
      const recExp = get(rec, "expiry");
      const elapsed = recExp ? get(recExp, "elapsed_seconds") : null;
      if (c.validity.expires_after !== null) {
        if (elapsed === null) diffs.push(`the contract expires after ${c.validity.expires_after}, but the look records no time since the start`);
        else if (lastElapsed !== null && elapsed < lastElapsed) diffs.push(`time since the start runs backwards (${lastElapsed}s, then ${elapsed}s)`);
        if (elapsed !== null) lastElapsed = elapsed;
      }
      const d = evaluate(c, counted.slice(), obs, c.validity.expires_after !== null ? elapsed : null);
      recomputed.set(lid, { outcome: d.outcome, action: d.action, contract: h, seq: lk.seq });
      if (d.counted) counted.push(countedLook(d));
      if (d.expiry !== null && pyTruthy(recExp ? get(recExp, "expired") : null) !== d.expiry.expired) {
        diffs.push(`expired recorded ${pyStr(recExp ? get(recExp, "expired") : null)}, recomputed ${pyStr(d.expiry.expired)}`);
      }
      if (firstFire.has(h) && d.counted) diffs.push(`counted after look ${firstFire.get(h).id} fired under the same contract; the service takes no look once a contract has fired`);
      if (!pyEq(get(rec, "outcome"), d.outcome)) diffs.push(`outcome recorded ${pyRepr(get(rec, "outcome"), isFloatAt(rec, "outcome"))}, the signed rule gives ${pyRepr(d.outcome)}`);
      if (pyTruthy(get(rec, "counted")) !== d.counted) diffs.push(`counted recorded ${pyStr(get(rec, "counted"), isFloatAt(rec, "counted"))}, recomputed ${pyRepr(d.counted)}`);
      if (!pyEq(get(rec, "look_number"), d.look_number)) diffs.push(`look number recorded ${pyStr(get(rec, "look_number"), isFloatAt(rec, "look_number"))}, recomputed ${pyRepr(d.look_number)}`);
      if (!sameChance(get(rec, "chance_to_win"), d.chance_to_win)) diffs.push(`chance to win recorded ${pct(get(rec, "chance_to_win"))}, Flagsmith's number in the bundle is ${pct(d.chance_to_win)}`);
      if (!close(get(rec, "boundary_z"), d.boundary_z, 1e-4)) diffs.push(`boundary recorded z ${pyStr(get(rec, "boundary_z"), isFloatAt(rec, "boundary_z"))}, the contract gives z ${pyRepr(d.boundary_z, true)}`);
      if (!pyEq(get(rec, "action"), d.action)) diffs.push(`action recorded ${pyRepr(get(rec, "action"), isFloatAt(rec, "action"))}, the contract gives ${pyRepr(d.action)}`);
      const rg = new Map();
      for (const g of get(rec, "guardrails") || []) rg.set(get(g, "name"), g);
      for (const g of d.guardrails) {
        const r = rg.has(g.name) ? rg.get(g.name) : null;
        if (r === null || !pyEq(get(r, "state"), g.state) || !sameChance(get(r, "chance_worse"), g.chance_worse)) {
          diffs.push(`guardrail ${g.name} recorded ${r === null ? "None" : pyRepr(get(r, "state"), isFloatAt(r, "state"))}, recomputed ${pyRepr(g.state)}`);
        }
      }
      if (FIRES.has(d.outcome) && !firstFire.has(h)) firstFire.set(h, lk);
      if (diffs.length) { add("FAIL", name, diffs.join("; ")); continue; }
      let why;
      if (d.outcome === "expired") why = `${pyFixed(d.expiry.elapsed_seconds / 86400, 2)} days after the start, past the signed expiry of ${d.expiry.expires_after}, with no decision -> expired, keep control`;
      else if (d.outcome === "watch") why = `between looks at ${d.identities_per_arm} per arm (next analysis at ${d.next_look_at_identities}); nothing could fire`;
      else if (d.outcome === "not_ready") why = "Flagsmith had no result for the primary metric yet; not counted";
      else if (d.boundary_z === null) why = `look ${d.look_number} of ${d.looks_planned} at ${d.identities_per_arm} per arm: Flagsmith ${pct(d.chance_to_win)} -> ${d.outcome}`;
      else why = `look ${d.look_number} of ${d.looks_planned} at ${d.identities_per_arm} per arm: Flagsmith chance to win ${pct(d.chance_to_win)} against the signed boundary ${pct(d.boundary_chance)} (z ${pyFixed(d.boundary_z, 4)}) -> ${d.outcome}`;
      if (d.guardrails.length && d.counted) {
        why += "; " + d.guardrails.map((g) => `guardrail ${g.name} ${pct(g.chance_worse)} chance worse against ${pct(g.boundary_chance)}: ${g.state}`).join(", ");
      }
      add("PASS", name, why);
    }

    const outcomes = get(bundle, "outcomes") || [];
    for (const [h, lk] of firstFire) {
      const r = recomputed.get(lk.id);
      const name = `look ${lk.seq} (${lk.id}) outcome`;
      const mine = outcomes.filter((p) => get(p, "look_id") === lk.id && get(p, "contract_hash") === h);
      if (!mine.length) add("FAIL", name, `the signed rule fires ${r.outcome} at this look, but the bundle holds no outcome for it`);
      else add("PASS", name, `fired ${r.outcome}; outcome ${pyStr(get(mine[0], "id"))} (${pyStr(get(mine[0], "state"))}) records it`);
    }

    // ---- outcomes
    const executed = outcomes.filter((p) => get(p, "state") === "executed");
    const bySeq = looks.map((lk) => [lk.seq, lk.id, lk.contract_hash, get(lk, "flagsmith"), pyTruthy(get(lk.recorded || {}, "counted")), get(lk, "recorded")]);
    for (const p of outcomes) {
      const pid = get(p, "id") === null ? "?" : p.id;
      const name = `outcome ${pid}`;
      const h = get(p, "contract_hash");
      const c = contracts.get(h);
      if (get(p, "state") === "void") { add("PASS", name, `${pyStr(get(p, "outcome"))} on ${shortHash(h || "")} was voided by an amendment; it authorised nothing`); continue; }
      if (!c) { add("FAIL", name, `belongs to ${pyStr(h)}, which is not a verified contract in this bundle`); continue; }
      let r = null;
      const outcome = get(p, "outcome"), action = get(p, "action"), lookId = get(p, "look_id");
      if (outcome === "amendment") {
        if (pyTruthy(lookId)) add("FAIL", `${name} fired`, "an amendment outcome cannot come from a look");
        else if (!(c.amendment && c.amendment.action_now)) add("FAIL", `${name} fired`, "the contract authorises no immediate action");
        else add("PASS", `${name} fired`, `the doubly signed amendment ${shortHash(h)} authorises ${c.amendment.action_now} now`);
      } else {
        r = recomputed.has(lookId || "") ? recomputed.get(lookId || "") : null;
        if (r === null) add("FAIL", `${name} fired`, `look ${pyStr(lookId)} is not in the bundle or did not verify`);
        else if (r.contract !== h) add("FAIL", `${name} fired`, `look ${pyStr(lookId)} was under another contract`);
        else if (r.outcome !== outcome || !FIRES.has(r.outcome)) add("FAIL", `${name} fired`, `the outcome is ${pyRepr(outcome)}, but under the signed rule look ${pyStr(lookId)} gives ${pyRepr(r.outcome)}`);
        else {
          const earlier = [...recomputed.entries()].filter(([, x]) => x.contract === h && FIRES.has(x.outcome) && x.seq < r.seq).map(([lid]) => lid);
          if (earlier.length) add("FAIL", `${name} fired`, `look ${earlier[0]} fired first under this contract`);
          else add("PASS", `${name} fired`, `look ${pyStr(lookId)} fired ${r.outcome} under the signed rule`);
        }
      }
      const want = outcome === "amendment" ? (c.amendment ? c.amendment.action_now : null) : FIRES.has(outcome || "") ? actionFor(c, outcome) : null;
      if (want !== action) add("FAIL", `${name} action`, `the contract assigns ${pyRepr(want)} to ${pyRepr(outcome)}, the outcome records ${pyRepr(action)}`);
      else add("PASS", `${name} action`, `${pyStr(want)} is the action the contract assigns to ${pyStr(outcome)}`);
      if (get(p, "authorised_by") === "signed_autonomy") {
        const listed = c.autonomy ? c.autonomy.without_confirmation : [];
        if (outcome === "amendment" || !pyTruthy(lookId)) add("FAIL", `${name} autonomy`, "only an outcome a look fired can run under signed autonomy; an amendment's action always waits for the owner's tap");
        else if (!autonomous(c, action || "")) add("FAIL", `${name} autonomy`, `ran ${pyRepr(action)} without the owner's tap, but the signed contract's autonomy clause lists ${listed.length ? pyRepr(listed) : "nothing"}` + (action === "ship_treatment" ? "; shipping always needs the tap" : ""));
        else add("PASS", `${name} autonomy`, `${pyStr(action)} ran without a tap, authorised in advance by clause autonomy (without_confirmation ${pyRepr(listed)}) in the contract ${c.owner.name} signed`);
      } else if (["executed", "confirmed"].includes(get(p, "state")) || pyTruthy(get(p, "confirm_signature"))) {
        const sig = get(p, "confirm_signature") || "";
        const legacy = confirmMessage(h, pyTruthy(lookId) ? lookId : pid, action || "");
        let bound = null;
        if (pyTruthy(lookId) && r !== null) {
          const covered = bySeq.filter((x) => x[0] <= r.seq);
          const ev = evidenceHash(covered);
          bound = [confirmMessage(h, lookId, action || "", ev), covered.length, ev];
        }
        if (get(p, "confirm_signer") !== c.owner.name) add("FAIL", `${name} confirmation`, `confirmed by ${pyRepr(get(p, "confirm_signer"))}, the owner is ${pyReprStr(c.owner.name)}`);
        else if (bound && (await sigIsValid(engine, c.owner.public_key, bound[0], sig))) {
          add("PASS", `${name} confirmation`, `${c.owner.name}'s signed tap verifies for ${pyStr(action)}`);
          add("PASS", `${name} evidence`, `the tap also covers the ${bound[1]} look(s) up to ${lookId} exactly as this bundle holds them (${bound[2]})`);
        } else if (await sigIsValid(engine, c.owner.public_key, legacy, sig)) {
          add("PASS", `${name} confirmation`, `${c.owner.name}'s signed tap verifies for ${pyStr(action)}`);
          if (pyTruthy(lookId)) add("SKIP", `${name} evidence`, "the tap was signed in the earlier form, which names the look and the action but not the looks' numbers; a consistent rewrite of those numbers, or a dropped look, would not show here");
        } else {
          add("FAIL", `${name} confirmation`, `the confirmation signature does not verify against ${c.owner.public_key} for this outcome and action`
            + (bound ? " with the looks this bundle holds up to that look (a look edited or dropped after the owner signed breaks it)" : ""));
        }
      }
      if (get(p, "state") === "executed") {
        const ship = action === "ship_treatment" ? c.experiment.treatment : CONTROL_KEY;
        const result = get(p, "result") || {};
        const serving = get(result, "serving");
        if (serving !== ship) add("FAIL", `${name} shipped`, `the outcome records serving ${pyRepr(serving, isFloatAt(result, "serving"))}; the action ${pyStr(action)} ships ${pyReprStr(ship)}`);
        else add("PASS", `${name} shipped`, `${pyStr(action)} ships ${pyReprStr(ship)} on flag ${c.experiment.flag}`);
        healthCheck(add, name, c, p);
      }
    }
    if (executed.length > 1) add("FAIL", "one executed outcome", `${executed.length} outcomes were executed on one experiment`);
    if (executed.length && get(executed[executed.length - 1], "contract_hash") !== chain[chain.length - 1]) {
      add("FAIL", "executed by the governing contract", `the executed outcome belongs to ${pyStr(get(executed[executed.length - 1], "contract_hash"))}, the last contract is ${chain[chain.length - 1]}`);
    }

    // ---- Flagsmith's final state
    if (fs === null) add("SKIP", `final state in Flagsmith${src}`, "the bundle carries no Flagsmith state");
    else {
      const status = get(fs, "status");
      if (!executed.length) {
        if (status === "completed") add("FAIL", `final state in Flagsmith${src}`, "Flagsmith shows the experiment completed, but no outcome was executed under the contract");
        else add("PASS", `final state in Flagsmith${src}`, `${pyStr(status)}; nothing executed yet`);
      } else {
        const p = executed[executed.length - 1];
        const c = contracts.get(get(p, "contract_hash"));
        const ship = !c ? null : get(p, "action") === "ship_treatment" ? c.experiment.treatment : CONTROL_KEY;
        const options = new Map();
        for (const v of get(fs, "variations") || []) options.set(canonicalJSON(get(v, "option_id")), get(v, "key"));
        const decision = get(fs, "rollout_decision");
        const rv = get(fs, "rollout_variant");
        const served = decision === "variant" ? (options.has(canonicalJSON(rv)) ? options.get(canonicalJSON(rv)) : `option ${pyStr(rv, isFloatAt(fs, "rollout_variant"))}`)
          : decision === "control" ? CONTROL_KEY : null;
        if (status !== "completed") add("FAIL", `final state in Flagsmith${src}`, `Flagsmith shows ${pyRepr(status)}, but the outcome was executed`);
        else if (served !== ship) add("FAIL", `final state in Flagsmith${src}`, `Flagsmith serves ${pyRepr(served)} (rollout_decision ${pyRepr(decision)}); the rule that fired ships ${pyRepr(ship)}`);
        else add("PASS", `final state in Flagsmith${src}`, `completed, rollout_decision ${pyRepr(decision)}, serving ${pyRepr(served)}, as the fired rule ships`);
      }
      const hyp = get(fs, "hypothesis") || "";
      const firedLines = findall(FIRED_RE, hyp);
      const byShort = new Set([...contracts.keys()].map((h) => shortHash(h)));
      for (const m of firedLines) {
        const [, short, outcome, action, serving] = m;
        const match = executed.filter((p) => shortHash(get(p, "contract_hash") || "") === short
          && (get(p, "outcome") || "").replaceAll("_", " ") === outcome
          && (get(p, "action") || "").replaceAll("_", " ") === action
          && get(get(p, "result") || {}, "serving") === serving);
        if (!byShort.has(short) || !match.length) add("FAIL", `outcome line in Flagsmith${src}`, `the experiment says contract ${short} fired ${outcome} and executed ${action} serving ${serving}; no verified outcome in the bundle matches`);
        else add("PASS", `outcome line in Flagsmith${src}`, `the experiment records contract ${short} fired ${outcome}, executed ${action}, serving ${serving}`);
      }
      if (executed.length && !firedLines.length) add("SKIP", `outcome line in Flagsmith${src}`, "the experiment carries no outcome line (the service writes it after completing; the final state above is the evidence)");
    }
  }
  function close(a, b, tol) {
    if (a === null || a === undefined || b === null || b === undefined) return (a === null || a === undefined) && (b === null || b === undefined);
    requireNumber(a, "isclose"); requireNumber(b, "isclose");
    if (a === b) return true;
    if (!Number.isFinite(a) || !Number.isFinite(b)) return false;
    const diff = Math.abs(a - b);
    return diff <= Math.max(1e-9 * Math.max(Math.abs(a), Math.abs(b)), tol);
  }
  const sameChance = (a, b) => close(a, b, 1e-12);
  function healthCheck(add, name, c, p) {
    if (c.health === null || !c.health.block_ship_when_unhealthy) return;
    const fh = get(get(p, "result") || {}, "feature_health");
    if (get(p, "action") !== "ship_treatment") {
      const state = isObj(fh) && Object.prototype.hasOwnProperty.call(fh, "state") ? fh.state : "not read";
      add("PASS", `${name} feature health`, `${pyStr(get(p, "action"))} is never blocked by Feature Health (recorded state: ${pyStr(state)})`);
      return;
    }
    if (!isObj(fh)) add("FAIL", `${name} feature health`, "the contract signs block_ship_when_unhealthy, but the executed ship records no Feature Health check");
    else if (get(fh, "state") !== "healthy") add("FAIL", `${name} feature health`, `the treatment shipped while the recorded Feature Health state was ${pyRepr(get(fh, "state"))}`);
    else {
      const ev = Object.prototype.hasOwnProperty.call(fh, "events_for_flag") ? fh.events_for_flag : 0;
      add("PASS", `${name} feature health`, `the service recorded Flagsmith's Feature Health for flag ${c.experiment.flag} in ${pyRepr(get(fh, "environment"))} as healthy before shipping (${pyStr(ev, isFloatAt(fh, "events_for_flag"))} latest event(s) for the flag, none unhealthy); recorded by the service, not re-read here`);
    }
  }

  function summary(checks) {
    const n = { PASS: 0, FAIL: 0, SKIP: 0 };
    for (const c of checks) n[c.status]++;
    if (n.FAIL) return [`FAILED: ${n.FAIL} of ${checks.length} checks failed`, 1];
    if (checks.some((c) => c.name === "trust anchor" && c.status === "SKIP")) {
      const others = n.SKIP - 1;
      return [`CONSISTENT (unpinned): ${n.PASS} checks passed` + (others ? `, ${others} more could not run` : "")
        + "; nothing outside the bundle ties it to the real experiment (see the trust anchor line)", 2];
    }
    if (n.SKIP) return [`INCOMPLETE: ${n.PASS} checks passed, ${n.SKIP} could not run on this bundle (see SKIP lines)`, 2];
    return [`VERIFIED: all ${n.PASS} checks passed`, 0];
  }
  const line = (c) => `${c.status}  ${c.name}: ${c.reason}`;

  // ======================================================================== the "bound to the mast" badge
  // badge.py draws the same SVG from the same fields; tests hold the two to one output.
  const BADGE_COLOURS = { win: "#1E6B3A", loss: "#A3361F", guardrail_breach: "#A3361F", horizon: "#4B525A", expired: "#4B525A", amendment: "#1F4E8C", open: "#9A4F00" };
  function badgeFields(bundle) {
    // From the last contract in the chain and the executed outcome (or the open state), as listed in the bundle.
    const entries = (bundle && bundle.contracts) || [];
    const last = entries.length ? entries[entries.length - 1] : null;
    let owner = null;
    try { owner = last ? readContract(parseTOML(last.toml)).owner.name : null; } catch (e) { owner = null; }
    const executed = ((bundle && bundle.outcomes) || []).filter((p) => p && p.state === "executed");
    const p = executed.length ? executed[executed.length - 1] : null;
    return {
      contract: (last && last.hash) || "",
      owner: owner || "unknown",
      outcome: p ? p.outcome || "open" : "open",
      action: p ? p.action || null : null,
      serving: p && p.result ? p.result.serving || null : null,
    };
  }
  function xmlEscape(s) { return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"); }
  function textWidth(s) {
    // A fixed advance per character class (the badge uses a monospace face), so Python and JS agree exactly.
    return Array.from(String(s)).length * 7;
  }
  function badgeSvg(fields) {
    const left = "bound to the mast";
    const outcome = (fields.outcome || "open").replaceAll("_", " ");
    const tail = fields.serving ? ` → ${fields.serving}` : "";
    const right = `${shortHash(fields.contract || "", 12)} · ${fields.owner} · ${outcome}${tail}`;
    const colour = BADGE_COLOURS[fields.outcome] || BADGE_COLOURS.open;
    const lw = textWidth(left) + 34, rw = textWidth(right) + 20, w = lw + rw;
    const title = `Ulysses stop contract ${fields.contract || ""}, owner ${fields.owner}, outcome ${outcome}${tail}`;
    return [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="22" viewBox="0 0 ${w} 22" role="img" aria-label="${xmlEscape(title)}">`,
      `<title>${xmlEscape(title)}</title>`,
      `<rect width="${w}" height="22" fill="#121518"/>`,
      `<rect x="${lw}" width="${rw}" height="22" fill="${colour}"/>`,
      `<path d="M9 4v14M5 8h8M6 18c1.5-2 4.5-2 6 0" fill="none" stroke="#F4F2EC" stroke-width="1.4" stroke-linecap="round"/>`,
      `<g fill="#F4F2EC" font-family="ui-monospace,Consolas,Menlo,monospace" font-size="11.5">`,
      `<text x="24" y="15">${xmlEscape(left)}</text>`,
      `<text x="${lw + 10}" y="15">${xmlEscape(right)}</text>`,
      `</g></svg>`,
    ].join("");
  }

  root.UlyssesVerify = {
    parseJSON, parseTOML, canonicalJSON, contentHash, sha256, sha512, hex, ed25519VerifyPure, webcryptoAvailable,
    contractFromTOML, verifyBundle, summary, line, badgeFields, badgeSvg, ndtr, ndtri, spendingBoundaries,
    pyFloatRepr, pyFixed, findTimestamps, evidenceHash,
  };
})(typeof globalThis !== "undefined" ? globalThis : this);
