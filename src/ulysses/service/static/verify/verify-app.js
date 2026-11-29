/* The verify page: load a bundle, run verify-core.js on it, show the result in plain words.
 * Everything happens in this browser tab. Nothing is uploaded; there is no server call. */
(function () {
  "use strict";
  const V = window.UlyssesVerify;
  const $ = (id) => document.getElementById(id);
  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined && text !== null) e.textContent = String(text);
    return e;
  };
  const examples = JSON.parse($("examples").textContent || "[]");
  const served = document.body.dataset.served === "1";
  let current = null; // {name, text}

  const VERDICT = {
    VERIFIED: ["ok", "Verified",
      "Every check passed, and something from outside the file (the hash you read in Flagsmith, or keys you trust) ties it to the real experiment."],
    CONSISTENT: ["warn", "Consistent, but not pinned",
      "Every check that could run passed: the rule was signed before the data, the signatures hold, and each decision follows from the signed rule and the numbers Flagsmith returned. Nothing outside the file pins it yet, so a forger with fresh keys could build a file like this. Paste the hash shown on the experiment in Flagsmith below to pin it."],
    INCOMPLETE: ["warn", "Incomplete",
      "Nothing failed, and the file is pinned, but some checks could not run on this file (see the SKIP lines)."],
    FAILED: ["bad", "Failed",
      "At least one check failed: the file does not match its signatures or the signed rule. Read the FAIL lines below."],
  };

  function fmtPct(x) {
    if (typeof x !== "number") return "";
    return (x * 100).toFixed(x > 0.9999 || x < 0.0001 ? 4 : 2) + "%";
  }

  function readPins() {
    const expectHash = $("pin-hash").value.trim();
    const trustedKeys = {};
    for (const raw of $("pin-keys").value.split(/\n/)) {
      const ln = raw.trim();
      if (!ln) continue;
      const at = ln.indexOf("=");
      if (at > 0) trustedKeys[ln.slice(0, at).trim()] = ln.slice(at + 1).trim();
    }
    return { expectHash: expectHash || null, trustedKeys };
  }

  async function run() {
    if (!current) return;
    const out = $("result");
    out.hidden = false;
    $("status").textContent = "Checking " + current.name + " ...";
    await new Promise((r) => setTimeout(r, 20));
    let bundle;
    try {
      bundle = V.parseJSON(current.text);
    } catch (e) {
      render(null, [{ status: "FAIL", name: "bundle format", reason: "the file is not JSON: " + e.message }], null);
      return;
    }
    const engine = (await V.webcryptoAvailable()) ? "webcrypto" : "pure";
    const t0 = performance.now();
    const checks = await V.verifyBundle(bundle, { ...readPins(), engine });
    const ms = Math.round(performance.now() - t0);
    render(bundle, checks, { engine, ms });
  }

  function render(bundle, checks, info) {
    const [summary] = V.summary(checks);
    const key = summary.split(/[:( ]/)[0];
    const [tone, title, plain] = VERDICT[key] || VERDICT.FAILED;
    const box = $("verdict");
    box.className = "verdict " + tone;
    $("verdict-title").textContent = title;
    $("verdict-summary").textContent = summary;
    $("verdict-plain").textContent = plain;
    $("status").textContent = info
      ? `Checked ${current.name} in ${info.ms} ms, in this browser. Signatures: ${info.engine === "webcrypto"
        ? "the browser's own WebCrypto (Ed25519, and ECDSA or RSA for passkeys)" : "this page's built-in Ed25519, P-256 and RSA code (this browser has no WebCrypto Ed25519)"}.`
      : "";

    // the story, from the bundle as recorded (each part is re-checked in the list below)
    const story = $("story");
    story.replaceChildren();
    if (bundle && bundle.experiment) {
      const fields = V.badgeFields(bundle);
      const dl = el("dl", "facts");
      const fact = (k, v, mono) => { dl.append(el("dt", null, k)); dl.append(el("dd", mono ? "mono" : null, v)); };
      fact("Experiment", `${bundle.experiment.experiment_id} (environment ${bundle.experiment.environment})`);
      fact("Contract", fields.contract, true);
      fact("Owner", fields.owner);
      fact("Outcome", fields.outcome.replaceAll("_", " ") + (fields.serving ? `, now serving ${fields.serving}` : ""));
      if (bundle.traffic && bundle.traffic.kind) fact("Traffic", `${bundle.traffic.kind}${bundle.traffic.detail ? " (" + bundle.traffic.detail + ")" : ""}`);
      story.append(dl);
      const looks = (bundle.looks || []).slice().sort((a, b) => a.seq - b.seq);
      if (looks.length) {
        const tbl = el("table", "looks");
        const head = el("tr");
        for (const h of ["Read", "Identities per arm", "Flagsmith chance to win", "Signed boundary", "Decision"]) head.append(el("th", null, h));
        const thead = el("thead");
        thead.append(head);
        tbl.append(thead);
        const body = el("tbody");
        for (const lk of looks) {
          const r = lk.recorded || {};
          const tr = el("tr", r.outcome && !["hold", "watch", "not_ready"].includes(r.outcome) ? "fired" : null);
          const line = checks.find((c) => c.name === `look ${lk.seq} (${lk.id})`);
          tr.append(el("td", "mono", r.look_number ? `look ${r.look_number}` : `read ${lk.seq}`));
          tr.append(el("td", "num", r.identities_per_arm));
          tr.append(el("td", "num", r.counted ? fmtPct(r.chance_to_win) : "not shown between looks"));
          tr.append(el("td", "num", r.counted && typeof r.boundary_chance === "number" ? fmtPct(r.boundary_chance) : ""));
          const dec = el("td", "dec");
          dec.append(el("span", "pill " + (line ? line.status.toLowerCase() : "skip"), line ? line.status : "?"));
          dec.append(document.createTextNode(" " + String(r.outcome || "").replaceAll("_", " ")));
          tr.append(dec);
          body.append(tr);
        }
        tbl.append(body);
        const wrap = el("div", "table-wrap");
        wrap.append(tbl);
        story.append(el("h3", null, "Each read of Flagsmith, as recorded"));
        story.append(wrap);
      }
    }

    // every check, the same lines `ulysses verify --bundle` prints
    const list = $("checks");
    list.replaceChildren();
    for (const c of checks) {
      const li = el("li", "check " + c.status.toLowerCase());
      li.append(el("span", "pill " + c.status.toLowerCase(), c.status));
      const txt = el("span", "check-text");
      txt.append(el("strong", null, c.name));
      txt.append(document.createTextNode(": " + c.reason));
      li.append(txt);
      list.append(li);
    }
    $("plain-text").value = checks.map(V.line).join("\n") + "\n" + summary + "\n";

    // the badge
    const badge = $("badge");
    if (bundle && bundle.contracts && bundle.contracts.length) {
      const fields = V.badgeFields(bundle);
      const svg = V.badgeSvg(fields);
      $("badge-img").innerHTML = svg; // built from escaped text only (verify-core.js xmlEscape)
      const short = String(fields.contract).replace("sha256:", "").slice(0, 12);
      const a = $("badge-download");
      a.href = URL.createObjectURL(new Blob([svg], { type: "image/svg+xml" }));
      a.download = `bound-to-the-mast-${short}.svg`;
      const hex = String(fields.contract).replace("sha256:", "");
      $("badge-md").value = served
        ? `[![bound to the mast](${location.origin}/badge/${hex}.svg)](${location.origin}/verify)`
        : `![bound to the mast](bound-to-the-mast-${short}.svg)`;
      badge.hidden = false;
    } else badge.hidden = true;
  }

  function load(name, text) {
    current = { name, text };
    run();
  }

  // examples shipped with the page
  const sel = $("example");
  for (const ex of examples) sel.append(new Option(ex.name, ex.name));
  $("examples-row").hidden = !examples.length;
  sel.addEventListener("change", () => {
    const ex = examples.find((e) => e.name === sel.value);
    if (ex) load(ex.name, ex.text);
  });

  // drop or pick a file
  const zone = $("drop");
  const take = (file) => file && file.text().then((t) => load(file.name, t));
  $("file").addEventListener("change", (e) => take(e.target.files[0]));
  zone.addEventListener("dragover", (e) => { e.preventDefault(); zone.classList.add("over"); });
  zone.addEventListener("dragleave", () => zone.classList.remove("over"));
  zone.addEventListener("drop", (e) => { e.preventDefault(); zone.classList.remove("over"); take(e.dataTransfer.files[0]); });

  $("pins").addEventListener("submit", (e) => { e.preventDefault(); run(); });
  $("tamper").addEventListener("click", () => {
    if (!current) return;
    // Rewrite Flagsmith's chance to win at the first look that fired (both the reading and the recorded copy).
    const b = JSON.parse(current.text);
    const lk = (b.looks || []).find((l) => l.recorded && l.recorded.counted && !["hold"].includes(l.recorded.outcome))
      || (b.looks || []).find((l) => l.recorded && l.recorded.counted);
    if (!lk) return;
    const to = lk.recorded.outcome === "win" ? 0.5 : 0.9999999;
    for (const m of Object.values((lk.flagsmith || {}).metrics || {})) if (typeof m.chance_to_win === "number") m.chance_to_win = to;
    lk.recorded.chance_to_win = to;
    load(current.name.replace(/\.json$/, "") + " (tampered: look " + lk.seq + " reads " + (to * 100).toFixed(5).replace(/0+$/, "").replace(/\.$/, "") + "%)", JSON.stringify(b, null, 2));
  });
  $("copy").addEventListener("click", () => {
    const t = $("plain-text");
    t.select();
    try { navigator.clipboard.writeText(t.value); } catch (e) { document.execCommand("copy"); }
  });

  const want = new URLSearchParams(location.search).get("example");
  const first = examples.find((e) => e.name === want) || examples[0];
  if (first) { sel.value = first.name; load(first.name, first.text); }
})();
