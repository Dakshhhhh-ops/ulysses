// /sirens: "Hear the sirens". The visitor plays the agent on a simulated A/A experiment.
//
// Everything random happens here, in the browser: 0/1 purchases per visitor, scored with the same formula as
// Flagsmith's api/experimentation/stats.py (relative lift, delta-method standard error, chance = Phi(lift/SE)).
// The contract's boundary is NOT derived here: the server computed it with ulysses/boundary.py for this look
// plan and embedded it as JSON (one row per possible first counted look). The 3D sea loads after first paint
// and only when WebGL works; the SVG chart and the panel carry everything without it.

const D = JSON.parse(document.getElementById("sirens-data").textContent);
const P = D.plan;
const K = P.looks;
const Z_WIN = 1.6448536269514722;   // Phi^-1(0.95): over this, Flagsmith says "Winning"
const Z_LOSE = -Z_WIN;
const Z_CLAMP = 9.2;                // ulysses.boundary.chance_to_z clamps at Z_CAP + 1
const reduced = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

// ---- numbers --------------------------------------------------------------------------------------------
function mulberry32(a) {
  return () => {
    a |= 0; a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

// Standard normal CDF via the Numerical Recipes erfc (fractional error under 1.2e-7). Display only: every
// decision on this page compares z itself, never the rounded chance.
function erfc(x) {
  const z = Math.abs(x);
  const t = 1 / (1 + 0.5 * z);
  const r = t * Math.exp(-z * z - 1.26551223 + t * (1.00002368 + t * (0.37409196 + t * (0.09678418 +
    t * (-0.18628806 + t * (0.27886807 + t * (-1.13520398 + t * (1.48851587 + t * (-0.82215223 + t * 0.17087277)))))))));
  return x >= 0 ? r : 2 - r;
}
const phi = (z) => 0.5 * erfc(-z / Math.SQRT2);

// One look, scored like Flagsmith: null while "collecting data".
export function score(n, sc, st) {
  const out = { n, sc, st, z: null, chance: null };
  if (n < P.min_identities_per_variant || sc < P.min_conversions_per_variant || st < P.min_conversions_per_variant) return out;
  const cm = sc / n, tm = st / n;
  if (cm <= 0 || n < 2) return out;
  const cv = Math.max(0, (sc - (sc * sc) / n) / (n - 1));   // 0/1 values: sum of squares == sum
  const tv = Math.max(0, (st - (st * st) / n) / (n - 1));
  const lift = (tm - cm) / cm;
  const se = Math.sqrt(tv / (n * cm * cm) + (tm * tm * cv) / (n * cm ** 4));
  let z;
  if (se === 0) z = lift === 0 ? 0 : lift > 0 ? Z_CLAMP : -Z_CLAMP;
  else z = Math.max(-Z_CLAMP, Math.min(Z_CLAMP, lift / se));
  out.z = z;
  out.chance = se === 0 ? (lift === 0 ? 0.5 : lift > 0 ? 1 : 0) : phi(z);
  return out;
}

function drawStream(rng) {
  const m = P.per_arm_per_look, p = P.base_rate;
  let sc = 0, st = 0;
  const looks = [];
  for (let k = 1; k <= K; k++) {
    for (let i = 0; i < m; i++) { if (rng() < p) sc++; if (rng() < p) st++; }
    looks.push(score(m * k, sc, st));
  }
  return looks;
}

const sings = (looks) => looks.some((l) => l.z !== null && l.z > Z_WIN);

// The contract agent on a stream, with the decision engine's rules: a look counts once Flagsmith shows a
// number (the last look always counts); z is rounded to four places; over the boundary wins, under its
// mirror loses, the last look without a crossing reaches the horizon and keeps control.
export function contractRun(looks) {
  let first = null;
  const rows = [];
  for (let k = 1; k <= K; k++) {
    const L = looks[k - 1];
    const final = k === K;
    if (L.z === null && !final) { rows.push({ look: k, state: "wait", b: null }); continue; }
    if (first === null) first = k;
    const b = D.boundaries[String(first)][k - first];
    const z = L.z === null ? null : Math.round(L.z * 1e4) / 1e4;
    let state = "hold";
    if (z !== null && b !== null && z >= b) state = "win";
    else if (z !== null && b !== null && z <= -b) state = "loss";
    else if (final) state = "horizon";
    rows.push({ look: k, state, b, first });
    if (state !== "hold") return { rows, stop: { look: k, outcome: state, b } };
  }
  return { rows, stop: null };
}

// What "you" do on a new stream, from what you did on yours.
function yourStrategy(ship) {
  if (!ship) return { kind: "final", title: "Your strategy: wait for the last look",
    rule: "Read Flagsmith once, at the last look, and ship if it says Winning (over 95%). You never shipped early." };
  if (ship.z === null) return { kind: "fixed", look: ship.look, title: `Your strategy: ship at look ${ship.look}`,
    rule: `You shipped at look ${ship.look}, before Flagsmith had a number. Here that happens on every voyage.` };
  const c = fmtChance(ship.chance);
  return { kind: "threshold", z: ship.z, title: `Your strategy: ship the first time it reaches ${c}`,
    rule: `You shipped when Flagsmith said ${c}. Here you peek at every look and ship the first time it is that high.` };
}

function yourStop(looks, s) {
  if (s.kind === "fixed") return s.look;
  if (s.kind === "final") { const l = looks[K - 1]; return l.z !== null && l.z > Z_WIN ? K : null; }
  for (let k = 1; k <= K; k++) { const l = looks[k - 1]; if (l.z !== null && l.z >= s.z) return k; }
  return null;
}

function fmtChance(c) {
  if (c === null || c === undefined) return "—";
  const pct = c * 100;
  if (pct >= 99.95 && pct < 100) return `${pct.toFixed(pct >= 99.995 ? 3 : 2)}%`.replace(/^100\.0+%$/, ">99.99%");
  if (pct > 0 && pct < 0.05) return `${pct.toFixed(2)}%`;
  return `${pct.toFixed(1)}%`;
}
const fmtB = (b) => (b === null ? "no stop possible" : fmtChance(phi(b)));

// ---- the chart (SVG, normal scale like Two Ships) ----------------------------------------------------------
const W = 600, H = 300, L = 52, R = 14, T = 22, B = 30, Z_TOP = 3.9, Z_BOT = -3.3;
const xOf = (k) => L + ((W - L - R) * (k - 1)) / (K - 1);
const yOf = (z) => T + ((H - T - B) * (Z_TOP - Math.max(Z_BOT, Math.min(Z_TOP, z)))) / (Z_TOP - Z_BOT);
const NS = "http://www.w3.org/2000/svg";
function el(tag, attrs, parent) {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs || {})) e.setAttribute(k, v);
  if (parent) parent.appendChild(e);
  return e;
}
const pathOf = (pts) => (pts.length ? "M" + pts.map(([k, z]) => `${xOf(k).toFixed(1)},${yOf(z).toFixed(1)}`).join(" L") : "");

function frame(svg, { line95 = true } = {}) {
  svg.textContent = "";
  const ax = el("g", { class: "ts-axis", "aria-hidden": "true" }, svg);
  for (const [z, t, key] of [[3.0902, "99.9%"], [Z_WIN, "95%", 1], [0, "50%"], [Z_LOSE, "5%"], [-3.0902, "0.1%"]]) {
    el("line", { x1: L, x2: W - R, y1: yOf(z), y2: yOf(z), class: key ? "sr-grid-key" : "ts-grid-line" }, ax);
    el("text", { x: L - 6, y: yOf(z) + 4, "text-anchor": "end" }, ax).textContent = t;
  }
  for (const k of [1, 5, 10, 15, K]) el("text", { x: xOf(k), y: H - 10, "text-anchor": "middle" }, ax).textContent = String(k);
  el("text", { x: (xOf(5) + xOf(10)) / 2, y: H - 10, "text-anchor": "middle", class: "ts-xt" }, ax).textContent = "look";
  if (line95) el("line", { x1: L, x2: W - R, y1: yOf(Z_WIN), y2: yOf(Z_WIN), class: "sr-line95" }, svg);
  return {
    bound: el("g", { class: "sr-bound-g" }, svg),
    runs: el("g", { class: "ts-runs", fill: "none" }, svg),
    marks: el("g", { class: "ts-marks" }, svg),
  };
}

function boundaryPaths(g, first, label) {
  g.textContent = "";
  const row = D.boundaries[String(first)];
  // the boundary only where it is inside the drawing (no clamped flat run at the edge)
  const all = row.map((b, i) => [first + i, b]).filter(([, b]) => b !== null);
  const pts = all.filter(([, b]) => b <= Z_TOP);
  el("path", { d: pathOf(pts), class: "sr-rope" }, g);
  el("path", { d: pathOf(all.filter(([, b]) => b <= -Z_BOT).map(([k, b]) => [k, -b])), class: "sr-rope sr-rope-low" }, g);
  if (label) {
    const [k, b] = pts[Math.max(0, pts.length - 7)];
    el("text", { x: xOf(k), y: yOf(b) - 8, class: "sr-rope-lab", "text-anchor": "middle" }, g).textContent = "signed boundary: the rope";
  }
}

function shipMark(g, k, z, cls) {
  const o = el("g", { transform: `translate(${xOf(k).toFixed(1)},${yOf(z).toFixed(1)})`, class: cls || "" }, g);
  const w = el("g", { class: "ts-wreck sr-wreck" }, o);
  el("path", { d: "M-8,-1 L8,-1 L5,5 L-5,5 Z" }, w);
  el("path", { d: "M0,-1 L0,-10 L6,-3 Z", class: "ts-sail" }, w);
  return o;
}

// ---- the page ---------------------------------------------------------------------------------------------
const root = $("[data-sirens]");
const ui = {
  look: $("[data-look]"), chance: $("[data-chance]"), state: $("[data-state]"), panel: $("[data-panel]"),
  n: $$("[data-n]"), sc: $("[data-sc]"), st: $("[data-st]"), ship: $("[data-ship]"), sail: $("[data-sail]"),
  pause: $("[data-pause]"), next: $("[data-next]"), agent: $("[data-agent]"), agentText: $("[data-agent-text]"),
  say: $("[data-say]"), chart: $("[data-chart]"), stage: $("[data-stage]"), sea: $("[data-sea]"),
  sirenTag: $("[data-siren-tag]"), reveal: $("[data-reveal]"), fleet: $("[data-fleet]"),
};

const params = new URLSearchParams(location.search);
let seed = Number(params.get("seed")) || (crypto.getRandomValues(new Uint32Array(1))[0] % 1e6) + 1;
const STEP_MS = Number(params.get("step")) || 1300;

let S;            // the voyage in progress
let sea = null;   // the 3D scene, when it loads
let chartG;

function newVoyage() {
  const rng = mulberry32(seed);
  let looks, drawn = 0;
  // The voyage is picked from streams where Flagsmith says "Winning" at least once (said so at the reveal);
  // without that the sirens stay quiet on most A/A voyages. The 100-voyage fleet below is not picked.
  do { looks = drawStream(rng); drawn++; } while (!sings(looks) && drawn < 500);
  S = { looks, drawn, look: 0, ship: null, timer: null, playing: false, done: false, agent: contractRun(looks) };
  chartG = frame(ui.chart);
  ui.reveal.hidden = true;
  root.classList.remove("sr-revealed");
  ui.fleet.hidden = true;
  ui.sail.hidden = false; ui.sail.textContent = "Set sail"; ui.sail.disabled = false;
  ui.pause.hidden = true; ui.next.hidden = true;
  ui.ship.disabled = true;
  const seedLine = $("[data-seed-line]");
  if (seedLine) seedLine.innerHTML = `This voyage: seed <code>${seed}</code> (add <code>?seed=${seed}</code> to the address to sail it again).`;
  render();
  if (sea) sea.reset();
}

function agentAt(k) {
  if (k < 1) return null;
  const r = S.agent.rows[Math.min(k, S.agent.rows.length) - 1];
  return k > S.agent.rows.length ? S.agent.rows[S.agent.rows.length - 1] : r;
}

function render() {
  const k = S.look, l = k ? S.looks[k - 1] : null;
  ui.look.textContent = String(k);
  ui.chance.textContent = l ? fmtChance(l.chance) : "—";
  const winning = !!(l && l.z !== null && l.z > Z_WIN);
  const losing = !!(l && l.z !== null && l.z < Z_LOSE);
  let tone = "idle", text = "Not started";
  if (l && l.z === null) { tone = "wait"; text = "Collecting data"; }
  else if (winning) { tone = "win"; text = "Winning"; }
  else if (losing) { tone = "lose"; text = "Losing"; }
  else if (l) { tone = "none"; text = "No winner yet"; }
  if (S.ship) { tone = "shipped"; text = `You shipped at look ${S.ship.look}`; }
  ui.state.textContent = text;
  ui.state.dataset.tone = tone;
  ui.panel.classList.toggle("sr-singing", winning && !S.ship);
  ui.stage.classList.toggle("sr-singing", winning && !S.ship);
  ui.sirenTag.classList.toggle("on", winning && !S.ship);
  ui.ship.classList.toggle("sr-ship-big", winning && !S.ship);
  ui.ship.textContent = winning && !S.ship ? "Ship it" : S.ship ? "Shipped" : "Ship now";
  ui.n.forEach((c) => { c.textContent = l ? l.n.toLocaleString("en") : "0"; });
  ui.sc.textContent = l ? String(l.sc) : "0";
  ui.st.textContent = l ? String(l.st) : "0";
  // the agent, live: holding or not, never the boundary itself until the reveal
  const a = agentAt(k);
  let holdTight = false;
  if (!a) ui.agentText.textContent = "The agent tied to the mast reads the same numbers.";
  else if (a.state === "wait") ui.agentText.textContent = "Tied agent: waits, nothing to read yet.";
  else if (a.state === "hold") {
    holdTight = winning;
    ui.agentText.textContent = winning ? "Tied agent: hears “Winning”, and holds. The rope is taut." : "Tied agent: holds.";
  } else if (a.state === "win") ui.agentText.textContent = `Tied agent: crossed its signed boundary at look ${a.look}; it ships.`;
  else if (a.state === "horizon") ui.agentText.textContent = `Tied agent: reached the signed horizon at look ${a.look} without crossing; keeps the old button.`;
  else ui.agentText.textContent = `Tied agent: fell under the boundary's mirror at look ${a.look}; stops and keeps the old button.`;
  ui.agent.classList.toggle("taut", holdTight);
  // chart
  const pts = S.looks.slice(0, k).map((x, i) => [i + 1, x.z]).filter(([, z]) => z !== null);
  chartG.runs.textContent = "";
  chartG.marks.textContent = "";
  el("path", { d: pathOf(pts), class: "sr-course" }, chartG.runs);
  for (const [kk, z] of pts) el("circle", { cx: xOf(kk), cy: yOf(z), r: z > Z_WIN ? 4.5 : 2.6, class: z > Z_WIN ? "sr-dot sr-dot-win" : "sr-dot" }, chartG.marks);
  if (S.ship) shipMark(chartG.marks, S.ship.look, S.ship.z === null ? 0 : S.ship.z, "sr-you");
  if (S.done && S.agent.stop) {
    const st = S.agent.stop, z = S.looks[st.look - 1].z ?? 0;
    if (st.outcome === "win") shipMark(chartG.marks, st.look, z, "sr-agentship");
    else el("circle", { cx: xOf(st.look), cy: yOf(z), r: 5, class: "sr-kept" }, chartG.marks);
  }
  if (sea) sea.update({ look: k, looks: S.looks, winning: winning && !S.ship, taut: holdTight, ship: S.ship, done: S.done });
}

function step() {
  if (S.look >= K) return finish();
  S.look++;
  render();
  const l = S.looks[S.look - 1];
  ui.say.textContent = `Look ${S.look}: ${l.z === null ? "collecting data" : fmtChance(l.chance) + (l.z > Z_WIN ? ", Winning" : "")}.`;
  if (S.look >= K) finish();
}

function schedule(ms) {
  clearTimeout(S.timer);
  if (!S.playing || S.done) return;
  S.timer = setTimeout(() => { step(); schedule(S.ship ? 260 : STEP_MS); }, ms);
}

function play() {
  S.playing = true;
  ui.sail.hidden = true; ui.pause.hidden = false; ui.next.hidden = true;
  ui.pause.textContent = "Pause";
  ui.ship.disabled = false;
  if (S.look === 0) step();
  schedule(STEP_MS);
}
function pause() {
  S.playing = false; clearTimeout(S.timer);
  ui.pause.textContent = "Resume"; ui.next.hidden = false;
}

function shipNow() {
  if (S.ship || S.done || S.look === 0) return;
  const l = S.looks[S.look - 1];
  S.ship = { look: S.look, z: l.z, chance: l.chance };
  ui.ship.disabled = true;
  ui.next.hidden = true; ui.pause.hidden = true;
  ui.say.textContent = `You shipped the new button at look ${S.look}. The voyage sails on to show what the tied agent did.`;
  render();
  if (S.look >= K) return finish();
  S.playing = true;
  schedule(500);
}

function finish() {
  if (S.done) return;
  S.done = true; S.playing = false; clearTimeout(S.timer);
  S.look = K;
  ui.ship.disabled = true;
  ui.pause.hidden = true; ui.next.hidden = true; ui.sail.hidden = true;
  render();
  revealNow();
}

function revealNow() {
  const first = S.agent.rows.find((r) => r.state !== "wait")?.look ?? 1;
  boundaryPaths(chartG.bound, first, true);
  if (sea) sea.reveal(D.boundaries[String(first)], first);
  const you = S.ship, a = S.agent.stop;
  const youBig = $("[data-you-big]"), youText = $("[data-you-text]");
  if (you) {
    youBig.textContent = "Shipped a false winner";
    youBig.dataset.tone = "loss";
    const said = you.chance === null ? "before Flagsmith had a number" : `when Flagsmith said ${fmtChance(you.chance)}`;
    youText.textContent = `You shipped the new button at look ${you.look}, ${said}. Both buttons sold at the same ${(P.base_rate * 100).toFixed(0)}% rate: the arms were identical, so any ship here is a change that does nothing, made live for everyone.`;
  } else {
    const end = S.looks[K - 1];
    youBig.textContent = "No ship";
    youBig.dataset.tone = "ok";
    youText.textContent = `You heard the sirens and did not ship. At the last look Flagsmith said ${fmtChance(end.chance)}. Both buttons sold at the same ${(P.base_rate * 100).toFixed(0)}% rate, so not shipping was right.`;
  }
  const agentBig = $("[data-agent-big]"), agentText = $("[data-agent-text-2]");
  const at = (k) => S.agent.rows[k - 1];
  let why = "";
  const firstWin = S.looks.findIndex((l) => l.z !== null && l.z > Z_WIN) + 1;
  const keyLook = you ? you.look : firstWin;
  const kr = keyLook ? at(keyLook) : null;
  if (kr && kr.state === "hold") {
    const c = S.looks[keyLook - 1].chance;
    why = `At look ${keyLook}${you ? ", where you shipped" : ", the first “Winning”"}, Flagsmith said ${fmtChance(c)} and the boundary signed for that look was ${fmtB(kr.b)}. Under it, so the agent held. `;
  }
  if (!a || a.outcome === "horizon") {
    agentBig.textContent = "Held, kept control";
    agentBig.dataset.tone = "ok";
    agentText.textContent = `${why}It never crossed the rope, and at look ${K} the contract reached its horizon: keep the old button. Nothing shipped.`;
  } else if (a.outcome === "loss") {
    agentBig.textContent = "Stopped, kept control";
    agentBig.dataset.tone = "ok";
    agentText.textContent = `${why}At look ${a.look} the number fell under the mirror of the boundary, so the agent stopped and kept the old button. Nothing shipped.`;
  } else {
    agentBig.textContent = "Shipped too";
    agentBig.dataset.tone = "loss";
    agentText.textContent = `${why}At look ${a.look} Flagsmith's number crossed the signed boundary of ${fmtB(a.b)}, so the agent shipped. That is a false winner as well: the contract allows false calls at its signed rate (alpha ${P.alpha}, two-sided), it does not make them impossible.`;
  }
  // the fleet: drawn now so the reveal can say how often the sirens sing
  S.fleet = makeFleet(seed + 7919);
  const singing = S.fleet.filter((f) => sings(f.looks)).length;
  $("[data-pick]").textContent = `About this voyage: it was picked from streams where Flagsmith said “Winning” at least once (${S.drawn === 1 ? "the first stream drawn did" : `${S.drawn} streams drawn, the last one did`}). Without that the sirens stay quiet on most voyages. Of the 100 unpicked voyages below, ${singing} say “Winning” at least once.`;
  ui.reveal.hidden = false;
  root.classList.add("sr-revealed");
  ui.reveal.focus({ preventScroll: true });
  ui.reveal.scrollIntoView({ behavior: reduced() ? "auto" : "smooth", block: "start" });
}

// ---- 100 voyages ------------------------------------------------------------------------------------------
function makeFleet(s) {
  const rng = mulberry32(s);
  const out = [];
  for (let i = 0; i < P.voyages; i++) {
    const looks = drawStream(rng);
    out.push({ looks, agent: contractRun(looks).stop });
  }
  return out;
}

function sailFleet() {
  const strat = yourStrategy(S.ship);
  $("[data-left-title]").textContent = strat.title;
  $("[data-left-rule]").textContent = strat.rule;
  ui.fleet.hidden = false;
  const gYou = frame($('[data-fleet-svg="you"]'));
  const gAg = frame($('[data-fleet-svg="agent"]'));
  boundaryPaths(gAg.bound, 1, false);
  const cYou = $('[data-count="you"]'), cAg = $('[data-count="agent"]');
  const nYou = $('[data-sailed="you"]'), nAg = $('[data-sailed="agent"]');
  let shipsYou = 0, shipsAg = 0, keptAg = 0, i = 0;
  const go = $("[data-fleet-go]");
  go.disabled = true;
  const one = (f) => {
    const ys = yourStop(f.looks, strat);
    const pts = (end) => f.looks.slice(0, end).map((x, j) => [j + 1, x.z]).filter(([, z]) => z !== null);
    const youEnd = ys ?? K;
    el("path", { d: pathOf(pts(youEnd)), class: `ts-run ${ys ? "ship" : "sail"} sr-run` }, gYou.runs);
    if (ys) { shipsYou++; shipMark(gYou.marks, ys, f.looks[ys - 1].z ?? 0); }
    const a = f.agent;
    const agEnd = a ? a.look : K;
    const cat = a && a.outcome === "win" ? "ship" : a && a.outcome === "loss" ? "kept" : "sail";
    el("path", { d: pathOf(pts(agEnd)), class: `ts-run ${cat} sr-run` }, gAg.runs);
    if (cat === "ship") { shipsAg++; shipMark(gAg.marks, agEnd, f.looks[agEnd - 1].z ?? 0); }
    if (cat === "kept") { keptAg++; el("circle", { cx: xOf(agEnd), cy: yOf(f.looks[agEnd - 1].z ?? 0), r: 3, class: "ts-kept" }, gAg.marks); }
    i++;
    cYou.textContent = String(shipsYou); cAg.textContent = String(shipsAg);
    nYou.textContent = String(i); nAg.textContent = String(i);
  };
  const done = () => {
    go.disabled = false;
    go.textContent = "Sail 100 more";
    const note = $("[data-fleet-note]");
    note.textContent = `Same 100 streams for both. Your strategy shipped ${shipsYou} do-nothing changes; the contract shipped ${shipsAg} and stopped early to keep control ${keptAg} times. Simulated in your browser; Flagsmith’s formula, the contract’s embedded boundary.`;
    if (sea) sea.fleet(shipsYou, shipsAg);
  };
  if (reduced()) { S.fleet.forEach(one); return done(); }
  const per = 3000 / S.fleet.length;
  const t0 = performance.now();
  const tick = () => {
    const due = Math.min(S.fleet.length, Math.floor((performance.now() - t0) / per) + 1);
    while (i < due) one(S.fleet[i]);
    if (i < S.fleet.length) requestAnimationFrame(tick); else done();
  };
  requestAnimationFrame(tick);
}

// ---- wiring -----------------------------------------------------------------------------------------------
function webglAvailable() {
  try { const c = document.createElement("canvas"); return !!(c.getContext("webgl2") || c.getContext("webgl")); }
  catch { return false; }
}

function wire() {
  ui.sail.addEventListener("click", play);
  ui.pause.addEventListener("click", () => (S.playing ? pause() : play()));
  ui.next.addEventListener("click", () => { step(); });
  ui.ship.addEventListener("click", shipNow);
  $("[data-fleet-go]").addEventListener("click", () => {
    if (ui.fleet.hidden === false && S.fleetSailed) S.fleet = makeFleet(Math.floor(Math.random() * 1e9));
    S.fleetSailed = true;
    sailFleet();
    ui.fleet.scrollIntoView({ behavior: reduced() ? "auto" : "smooth", block: "start" });
  });
  $("[data-again]").addEventListener("click", () => {
    seed = (crypto.getRandomValues(new Uint32Array(1))[0] % 1e6) + 1;
    newVoyage();
    root.scrollIntoView({ behavior: reduced() ? "auto" : "smooth", block: "start" });
  });
  document.addEventListener("keydown", (ev) => {
    if (ev.target.closest("input, textarea, select") || ev.ctrlKey || ev.metaKey || ev.altKey) return;
    if ((ev.key === "s" || ev.key === "S") && !ui.ship.disabled) { ev.preventDefault(); shipNow(); }
  });
}

if (root) {
  wire();
  newVoyage();
  const flat = params.get("flat") === "1" || !webglAvailable();
  const goFlat = () => { root.classList.add("sr-flat"); $(".sr-play").insertBefore($("[data-chart-fig]"), ui.panel); };
  if (flat) goFlat();
  else {
    const idle = (fn) => ("requestIdleCallback" in window ? requestIdleCallback(fn, { timeout: 400 }) : setTimeout(fn, 200));
    idle(async () => {
      try {
        const { mountSea } = await import("./sirens-sea.js");
        sea = mountSea(ui.sea, { looks: K, zWin: Z_WIN, reduced: reduced() });
        root.classList.add("sr-gl");
        render();
        if (S.done) { const first = S.agent.rows.find((r) => r.state !== "wait")?.look ?? 1; sea.reveal(D.boundaries[String(first)], first); }
      } catch (e) {
        goFlat();
        console.warn("sirens: 3D sea unavailable, drawing flat", e);
      }
    });
  }
  // Screenshot hook: ?auto=peek stops at the first "Winning" look, ?auto=ship ships there and sails on,
  // ?auto=reveal ships there and jumps straight to the reveal,
  // ?auto=end sails to the end without shipping; add &fleet=1 to sail the 100 voyages too.
  const auto = params.get("auto");
  if (auto) {
    ui.sail.hidden = true;
    ui.ship.disabled = false;
    const firstWin = S.looks.findIndex((l) => l.z !== null && l.z > Z_WIN) + 1;
    S.look = auto === "end" ? K - 1 : Math.max(0, firstWin - 1);
    step();
    if (auto === "peek") { ui.pause.hidden = false; pause(); }
    if (auto === "ship" || auto === "reveal") shipNow();
    if (auto === "reveal" || (auto === "ship" && params.get("fleet") === "1")) { clearTimeout(S.timer); finish(); }
    if (auto === "end") finish();
    if (params.get("fleet") === "1" && S.done) { S.fleetSailed = true; sailFleet(); }
  }
}
