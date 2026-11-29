// "Tied to the mast": the decision card's header scene. The experiment is a paper ship on a sea chart.
// Its course is Flagsmith's chance to win (as z) at each look; the navy line on the chart is the signed
// boundary. A navy rope runs from the ship's mast to a post, cut to the length that reaches the signed
// boundary at this look: the closer Flagsmith's reading is to the boundary, the tighter the rope pulls.
// Violet sirens glow on the looks where Flagsmith said Winning and the contract held.
// Everything is read from the card's own scene data (the instrument-data JSON); nothing is fetched.
// Renders on demand: a short opening, then nothing moves.
import {
  WebGLRenderer, Scene, PerspectiveCamera, Color, Vector3, Group, Mesh, Sprite, SpriteMaterial,
  MeshBasicMaterial, MeshLambertMaterial, PlaneGeometry, CylinderGeometry, TorusGeometry, OctahedronGeometry,
  CircleGeometry, ExtrudeGeometry, Shape, BufferGeometry, BufferAttribute, EdgesGeometry, LineSegments,
  LineBasicMaterial, TubeGeometry, QuadraticBezierCurve3, CanvasTexture, AmbientLight, DirectionalLight,
  DoubleSide, SRGBColorSpace,
} from "three";
import { LineSegments2 } from "three/addons/lines/LineSegments2.js";
import { LineSegmentsGeometry } from "three/addons/lines/LineSegmentsGeometry.js";
import { LineMaterial } from "three/addons/lines/LineMaterial.js";

const BANNER_Z = 1.6449;            // Flagsmith's docs: over 95% reads as Winning
const Z_LO = -2, Z_HI = 4.6;        // the chart's range of z; beyond it a mark sits on the chart's edge
const X0 = -3.7, X1 = 3.7;
const MAST_H = 0.62, TIE_H = 0.36;  // mast height; where the rope is tied on it
const POST = 0.62;                  // the post stands on the chart's near edge, this far in front of z = 0

const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const lerp = (a, b, t) => a + (b - a) * t;
const easeInOut = (x) => (x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2);
const fmtZ = (z) => (z === null || z === undefined ? "–" : z.toFixed(2));

export const xOfT = (t) => lerp(X0, X1, clamp(t, 0, 1));
export const depthOfZ = (z) => 0.62 - 0.5 * clamp(z, Z_LO, Z_HI);   // chart north is away from the viewer

// ---- the model: plain numbers, shared by the scene, the caption and the tests ------------------------
export function mastModel(scene) {
  if (!scene || scene.kind !== "card" || !scene.decision) return null;
  const dec = scene.decision;
  const looks = (scene.history || []).filter((h) => h.counted && h.z !== null && h.z !== undefined)
    .map((h) => ({ seq: h.seq, look: h.look_number, t: h.t, z: h.z, bz: h.boundary_z, siren: !!h.siren, ctw: h.ctw, needs: h.needs }));
  if (!looks.length || dec.z === null || dec.z === undefined) return null;
  const last = looks[looks.length - 1];
  const z = dec.z;
  const bz = dec.boundary_z ?? last.bz ?? null;
  const outcome = dec.outcome;
  const sirens = looks.filter((l) => l.siren).map((l) => l.look);
  const gap = bz === null ? null : bz - z;
  let rope, tension;
  if (outcome === "win") { rope = "untied: the contract fired its pre-signed action"; tension = 0; }
  else if (outcome === "loss") { rope = "slack: the contract called a loss"; tension = 0.2; }
  else if (outcome === "horizon" || outcome === "expired") { rope = "slack: the voyage ended with no decision"; tension = 0.2; }
  else if (outcome === "guardrail_breach") { rope = "slack: a guardrail stopped the experiment"; tension = 0.2; }
  else if (gap === null) { rope = "holding: no boundary at this look"; tension = 0.25; }
  else {
    tension = ropeTension(z, bz);
    const word = gap < 0.75 ? "taut" : gap < 1.75 ? "firm" : "slack";
    rope = `${word}: z ${fmtZ(z)} against the boundary's ${fmtZ(bz)}`;
  }
  return { looks, z, bz, gap, outcome, tension, rope, sirens, look: dec.look_number, of: dec.looks_planned,
    ctw: dec.ctw, needs: dec.needs, t: dec.t ?? last.t };
}

// The rope is cut so it is exactly taut when the ship reaches the boundary: the share of that length the
// current reading uses up. Crossing the boundary is a win, which unties it (see mastModel).
export function ropeTension(z, bz) {
  const postZ = depthOfZ(0) + POST;
  const reach = (zz) => Math.hypot((TIE_H + 0.01) * 1.6 - 0.3, postZ - depthOfZ(zz));
  const L = reach(bz), D = reach(z);
  return clamp(D / L, 0, 1);
}

export function describe(m) {
  const where = m.look ? `At look ${m.look} of ${m.of}` : "At this refresh";
  const reading = m.needs ? `Flagsmith says ${m.ctw} chance to win; the contract needs ${m.needs}` : `Flagsmith says ${m.ctw} chance to win`;
  const sir = m.sirens.length
    ? ` Sirens, where Flagsmith said Winning and the contract held: look${m.sirens.length > 1 ? "s" : ""} ${m.sirens.join(", ")}.`
    : " No sirens so far: Flagsmith has not said Winning at any look.";
  return `Tied to the mast: the experiment drawn as a ship on a chart. Its course is Flagsmith's chance to win at each look; `
    + `the navy line is the signed boundary and a navy rope ties the mast to it. ${where} ${reading}. The rope is ${m.rope}.${sir}`;
}

export function caption(m) {
  const parts = [m.look ? `Look ${m.look}/${m.of}` : "Refresh", `Flagsmith ${m.ctw}`];
  if (m.needs) parts.push(`needs ${m.needs}`);
  parts.push(`rope ${m.rope.split(":")[0]}`);
  if (m.sirens.length) parts.push(`${m.sirens.length} siren${m.sirens.length > 1 ? "s" : ""}`);
  return parts.join(" · ");
}

// ---- drawing helpers ------------------------------------------------------------------------------
function tokens() {
  const cs = getComputedStyle(document.documentElement);
  const g = (k, d) => new Color(cs.getPropertyValue("--" + k).trim() || d);
  return { paper: g("paper", "#F4F2EC"), sheet: g("sheet", "#FBFAF7"), ink: g("ink", "#121518"), graphite: g("graphite", "#4B525A"),
    rule: g("rule", "#8C8574"), hairline: g("hairline", "#CFCAB9"), contract: g("contract", "#1F4E8C"),
    flagsmith: g("flagsmith", "#6837FC"), win: g("win", "#1E6B3A"), loss: g("loss", "#A3361F"), enamel: g("enamel", "#E7E2D4") };
}
const css = (c) => "#" + c.getHexString();

function chartTexture(t, m) {
  const W = 1024, H = 352;
  const c = document.createElement("canvas");
  c.width = W; c.height = H;
  const x = c.getContext("2d");
  x.fillStyle = css(t.sheet); x.fillRect(0, 0, W, H);
  // depth contours: soundings on an old chart, deterministic so every render is the same chart
  x.strokeStyle = css(t.hairline); x.lineWidth = 1.4;
  for (let k = 0; k < 9; k++) {
    x.beginPath();
    for (let i = 0; i <= 64; i++) {
      const u = i / 64, px = u * W;
      const py = H * (0.08 + k * 0.105) + 9 * Math.sin(u * 7.1 + k * 1.7) + 5 * Math.sin(u * 17.3 + k);
      if (i) x.lineTo(px, py); else x.moveTo(px, py);
    }
    x.stroke();
  }
  // look meridians
  x.strokeStyle = css(t.rule); x.globalAlpha = 0.45; x.setLineDash([4, 6]); x.lineWidth = 1.2;
  for (const l of m.looks) {
    const px = ((xOfT(l.t) + 4.5) / 9) * W;
    x.beginPath(); x.moveTo(px, 0); x.lineTo(px, H); x.stroke();
  }
  x.setLineDash([]); x.globalAlpha = 1;
  // compass rose, far right corner
  const cx = W - 70, cy = 62, r = 34;
  x.strokeStyle = css(t.rule); x.fillStyle = css(t.rule); x.lineWidth = 1.2;
  x.beginPath(); x.arc(cx, cy, r, 0, Math.PI * 2); x.stroke();
  x.beginPath(); x.arc(cx, cy, r * 0.72, 0, Math.PI * 2); x.stroke();
  for (let i = 0; i < 4; i++) {
    const a = (i * Math.PI) / 2;
    x.beginPath();
    x.moveTo(cx + Math.cos(a) * r * 1.15, cy + Math.sin(a) * r * 1.15);
    x.lineTo(cx + Math.cos(a + Math.PI / 4) * r * 0.2, cy + Math.sin(a + Math.PI / 4) * r * 0.2);
    x.lineTo(cx + Math.cos(a - Math.PI / 4) * r * 0.2, cy + Math.sin(a - Math.PI / 4) * r * 0.2);
    x.closePath(); i % 2 ? x.stroke() : x.fill();
  }
  const tex = new CanvasTexture(c);
  tex.colorSpace = SRGBColorSpace;
  tex.anisotropy = 4;
  return tex;
}

function glowTexture(color) {
  const c = document.createElement("canvas");
  c.width = c.height = 128;
  const x = c.getContext("2d");
  const g = x.createRadialGradient(64, 64, 0, 64, 64, 64);
  const [r, gg, b] = [color.r, color.g, color.b].map((v) => Math.round(v * 255));
  g.addColorStop(0, `rgba(${r},${gg},${b},0.55)`); g.addColorStop(0.35, `rgba(${r},${gg},${b},0.22)`); g.addColorStop(1, `rgba(${r},${gg},${b},0)`);
  x.fillStyle = g; x.fillRect(0, 0, 128, 128);
  const t = new CanvasTexture(c);
  t.colorSpace = SRGBColorSpace;
  return t;
}

function shadowTexture() {
  const c = document.createElement("canvas");
  c.width = 128; c.height = 64;
  const x = c.getContext("2d");
  const g = x.createRadialGradient(64, 32, 0, 64, 32, 60);
  g.addColorStop(0, "rgba(0,0,0,0.35)"); g.addColorStop(1, "rgba(0,0,0,0)");
  x.setTransform(1, 0, 0, 0.5, 0, 16); x.fillStyle = g; x.fillRect(0, 0, 128, 128);
  const t = new CanvasTexture(c);
  t.colorSpace = SRGBColorSpace;
  return t;
}

function polyline(points, color, width, opts = {}) {
  const pairs = [];
  for (let i = 0; i < points.length - 1; i++) pairs.push(...points[i], ...points[i + 1]);
  const g = new LineSegmentsGeometry();
  g.setPositions(pairs.length ? pairs : [0, 0, 0, 0, 0, 0]);
  const mat = new LineMaterial({ color, linewidth: width, dashed: !!opts.dashed, dashSize: opts.dash || 0.1, gapSize: opts.gap || 0.07,
    transparent: !!opts.opacity, opacity: opts.opacity ?? 1, toneMapped: false });
  const l = new LineSegments2(g, mat);
  if (opts.dashed) l.computeLineDistances();
  l.renderOrder = opts.order || 1;
  return l;
}

function buildShip(t) {
  const ship = new Group();
  // hull: a folded-paper profile, extruded across the beam
  const s = new Shape();
  s.moveTo(-0.34, 0.11); s.lineTo(0.42, 0.11); s.lineTo(0.27, -0.02); s.lineTo(-0.26, -0.02); s.closePath();
  const hullG = new ExtrudeGeometry(s, { depth: 0.2, bevelEnabled: false });
  hullG.translate(0, 0, -0.1);
  const hullM = new MeshLambertMaterial({ color: t.ink, flatShading: true });
  const hull = new Mesh(hullG, hullM);
  hull.position.y = 0.02;
  ship.add(hull);
  const deck = new Mesh(new PlaneGeometry(0.7, 0.18), new MeshLambertMaterial({ color: t.enamel, side: DoubleSide }));
  deck.rotation.x = -Math.PI / 2; deck.position.set(0.03, 0.131, 0);
  ship.add(deck);
  // mast
  const mast = new Mesh(new CylinderGeometry(0.014, 0.018, MAST_H, 8), new MeshLambertMaterial({ color: t.ink }));
  mast.position.set(0, 0.13 + MAST_H / 2, 0);
  ship.add(mast);
  // sail: a paper triangle with inked edges
  const sg = new BufferGeometry();
  sg.setAttribute("position", new BufferAttribute(new Float32Array([0.012, 0.21, 0, 0.012, 0.13 + MAST_H - 0.04, 0, 0.3, 0.23, 0]), 3));
  sg.computeVertexNormals();
  const sail = new Mesh(sg, new MeshLambertMaterial({ color: t.sheet, side: DoubleSide }));
  ship.add(sail);
  ship.add(new LineSegments(new EdgesGeometry(sg), new LineBasicMaterial({ color: t.ink })));
  // the rope wound around the mast: where Ulysses is tied
  const coilM = new MeshLambertMaterial({ color: t.contract });
  const coils = new Group();
  for (let i = 0; i < 3; i++) {
    const c = new Mesh(new TorusGeometry(0.03, 0.009, 6, 18), coilM);
    c.rotation.x = Math.PI / 2; c.position.y = TIE_H - 0.02 + i * 0.025;
    coils.add(c);
  }
  ship.add(coils);
  return { ship, coils, mats: { hullM, coilM, sail: sail.material, deck: deck.material, mast: mast.material } };
}

// ---- the scene ----------------------------------------------------------------------------------------
class Mast {
  constructor(fig, scene, opts) {
    this.fig = fig;
    this.stage = fig.querySelector(".mast-stage");
    this.m = mastModel(scene);
    this.opts = opts;
    this.t = tokens();
    this.p = opts.reduced ? 1 : 0;      // voyage progress 0..1 (ship along the course)
    this.glow = 1;
    const canvas = document.createElement("canvas");
    canvas.setAttribute("aria-hidden", "true");
    this.canvas = canvas;
    this.renderer = new WebGLRenderer({ canvas, antialias: true, alpha: true, powerPreference: "low-power" });
    this.renderer.outputColorSpace = SRGBColorSpace;
    this.renderer.setClearColor(0x000000, 0);
    this.camera = new PerspectiveCamera(26, 2, 0.1, 60);
    this.build();
    this.stage.appendChild(canvas);
    this.resize();
    new ResizeObserver(() => { this.resize(); this.render(); }).observe(this.stage);
    canvas.addEventListener("webglcontextlost", (ev) => { ev.preventDefault(); this.fig.dataset.ready = "lost"; });
    canvas.addEventListener("webglcontextrestored", () => { this.fig.dataset.ready = "gl"; this.render(); });
    const mq = matchMedia("(prefers-color-scheme: dark)");
    mq.addEventListener("change", () => this.retheme());
    new MutationObserver(() => this.retheme()).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  }

  build() {
    const t = this.t, m = this.m;
    const W = (this.world = new Scene());
    W.add(new AmbientLight(0xffffff, 2.1));
    const sun = new DirectionalLight(0xffffff, 1.4);
    sun.position.set(-3, 6, 4);
    W.add(sun);

    // the chart
    this.chartTex = chartTexture(t, m);
    const chart = new Mesh(new PlaneGeometry(9, 3.1), new MeshBasicMaterial({ map: this.chartTex, toneMapped: false }));
    chart.rotation.x = -Math.PI / 2;
    chart.position.set(0, 0, -0.25);
    W.add(chart);
    this.chart = chart;

    const Y = 0.004;
    const pt = (tt, z) => [xOfT(tt), Y, depthOfZ(z)];
    const t0 = 0;
    // zero line, the Winning line (Flagsmith's 95%) and the signed boundary
    this.zero = polyline([pt(0, 0), pt(1, 0)], t.graphite, 1, { opacity: 0.6 });
    this.banner = polyline([pt(0, BANNER_Z), pt(1, BANNER_Z)], t.flagsmith, 1.5, { dashed: true, dash: 0.12, gap: 0.08 });
    const bpts = m.looks.filter((l) => l.bz !== null && l.bz !== undefined).map((l) => pt(l.t, l.bz));
    this.boundary = polyline(bpts.length > 1 ? bpts : [], t.contract, 2.6, { order: 2 });
    if (bpts.length < 2) this.boundary.visible = false;
    W.add(this.zero, this.banner, this.boundary);
    // boundary marks at each look
    this.bdots = [];
    const dotG = new CircleGeometry(0.045, 20);
    dotG.rotateX(-Math.PI / 2);
    this.bdotM = new MeshBasicMaterial({ color: t.contract, toneMapped: false });
    for (const p of bpts) { const d = new Mesh(dotG, this.bdotM); d.position.set(p[0], 0.006, p[2]); W.add(d); }

    // the course: from the start (z 0) through each look
    this.course = [[xOfT(t0), 0.008, depthOfZ(0)], ...m.looks.map((l) => [xOfT(l.t), 0.008, depthOfZ(l.z)])];
    this.courseZ = [0, ...m.looks.map((l) => l.z)];
    this.courseBZ = [m.looks[0].bz ?? m.bz, ...m.looks.map((l) => l.bz ?? m.bz)];
    this.courseLine = polyline(this.course, t.ink, 2.2, { order: 3 });
    W.add(this.courseLine);
    this.lookM = new MeshBasicMaterial({ color: t.ink, toneMapped: false });
    const lookG = new CircleGeometry(0.035, 16);
    lookG.rotateX(-Math.PI / 2);
    this.lookDots = this.course.slice(1).map((p) => { const d = new Mesh(lookG, this.lookM); d.position.set(p[0], 0.01, p[2]); W.add(d); return d; });

    // sirens
    this.glowTex = glowTexture(t.flagsmith);
    this.sirenM = new MeshLambertMaterial({ color: t.flagsmith, emissive: t.flagsmith, emissiveIntensity: 0.35, flatShading: true });
    this.sirens = [];
    m.looks.forEach((l, i) => {
      if (!l.siren) return;
      const g = new Group();
      const halo = new Sprite(new SpriteMaterial({ map: this.glowTex, depthWrite: false, transparent: true, toneMapped: false }));
      halo.scale.set(1.1, 1.1, 1);
      halo.position.y = 0.5;
      const gem = new Mesh(new OctahedronGeometry(0.1, 0), this.sirenM);
      gem.scale.set(1, 1.35, 1);
      gem.position.y = 0.55;
      g.add(halo, gem);
      const p = this.course[i + 1];
      g.position.set(p[0], 0, p[2]);
      g.userData = { at: (i + 1) / m.looks.length, halo, gem };
      W.add(g);
      this.sirens.push(g);
    });

    // the post the rope runs to, on the chart's near edge
    this.postM = new MeshLambertMaterial({ color: t.contract });
    this.post = new Mesh(new CylinderGeometry(0.035, 0.045, 0.32, 10), this.postM);
    W.add(this.post);

    // ship + rope + shadow
    const s = buildShip(t);
    this.shipParts = s;
    this.ship = s.ship;
    this.ship.scale.setScalar(1.6);
    W.add(this.ship);
    this.shadow = new Mesh(new PlaneGeometry(1.6, 0.6), new MeshBasicMaterial({ map: shadowTexture(), transparent: true, depthWrite: false, toneMapped: false }));
    this.shadow.rotation.x = -Math.PI / 2;
    W.add(this.shadow);
    this.ropeM = new MeshLambertMaterial({ color: t.contract });
    this.rope = new Mesh(new BufferGeometry(), this.ropeM);
    W.add(this.rope);
    this.place();
  }

  // ship position along the course at progress p (0..1), with the z and boundary there
  at(p) {
    const n = this.course.length - 1;
    const f = clamp(p, 0, 1) * n;
    const i = Math.min(n - 1, Math.floor(f)), u = f - i;
    const a = this.course[i], b = this.course[i + 1];
    return { pos: [lerp(a[0], b[0], u), 0, lerp(a[2], b[2], u)], dir: [b[0] - a[0], b[2] - a[2]],
      z: lerp(this.courseZ[i], this.courseZ[i + 1], u), bz: lerp(this.courseBZ[i] ?? 0, this.courseBZ[i + 1] ?? 0, u), seg: f };
  }

  place() {
    const m = this.m, p = this.p;
    const here = this.at(p);
    const [x, , zc] = here.pos;
    // the course is drawn up to the ship
    const segs = this.course.length - 1;
    this.courseLine.geometry.instanceCount = Math.max(0, Math.ceil(here.seg - 1e-6));
    this.lookDots.forEach((d, i) => { d.visible = i + 1 <= here.seg + 1e-6; });
    // ship
    this.ship.position.set(x, 0, zc);
    const heading = Math.atan2(-here.dir[1], here.dir[0]);
    this.ship.rotation.y = heading * 0.55;     // turned toward its course, not side-on, so the sail reads
    this.shadow.position.set(x + 0.04, 0.003, zc + 0.03);
    // sirens light up once the ship has passed them
    for (const g of this.sirens) {
      const k = clamp((p - g.userData.at) * 6 + 1, 0, 1);
      g.visible = k > 0.01;
      g.userData.gem.scale.set(k, 1.35 * k, k);
      const pulse = this.glow;
      g.userData.halo.material.opacity = k * (0.75 + 0.25 * pulse);
      g.userData.halo.scale.setScalar(0.9 + 0.3 * pulse);
    }
    // the post sits straight in front of the ship, on the near edge of the chart
    const postZ = depthOfZ(0) + POST;
    this.post.position.set(x, 0.16, postZ);
    // rope from the tie on the mast to the post's head
    const tie = new Vector3(x, (TIE_H + 0.01) * 1.6, zc);
    const head = new Vector3(x, 0.3, postZ);
    const won = m.outcome === "win" && p >= 1;
    this.shipParts.coils.visible = !won;
    let mid;
    if (won) {
      // untied: the rope lies loose on the chart from the post
      tie.set(x + 0.25, 0.012, zc + 0.35);
      mid = new Vector3(x - 0.3, 0.012, (zc + postZ) / 2 + 0.2);
    } else {
      const tension = p >= 1 ? m.tension : this.tensionAt(here.z, here.bz);
      const D = tie.distanceTo(head);
      const L = tension > 0 ? D / Math.max(tension, 0.05) : D * 2;
      const sag = Math.min(0.9, Math.sqrt(Math.max(0, (3 / 8) * D * (L - D))));
      mid = tie.clone().add(head).multiplyScalar(0.5);
      mid.y -= 2 * sag;
      if (mid.y < -0.25) mid.y = -0.25;   // the bezier's lowest point stays at or above the chart
    }
    const curve = new QuadraticBezierCurve3(head, mid, tie);
    const g = new TubeGeometry(curve, 40, 0.02, 6, false);
    const pos = g.attributes.position;
    for (let i = 0; i < pos.count; i++) if (pos.getY(i) < 0.012) pos.setY(i, 0.012);
    this.rope.geometry.dispose();
    this.rope.geometry = g;
  }

  tensionAt(z, bz) {
    if (bz === null || bz === undefined || !isFinite(bz)) return 0.25;
    return ropeTension(z, bz);
  }

  resize() {
    const w = Math.max(1, this.stage.clientWidth), h = Math.max(1, this.stage.clientHeight);
    const dpr = Math.min(devicePixelRatio || 1, 2);
    this.renderer.setPixelRatio(dpr);
    this.renderer.setSize(w, h, false);
    for (const l of [this.zero, this.banner, this.boundary, this.courseLine]) l.material.resolution.set(w, h);
    // fit the chart's width: a camera above and in front of the near edge
    const aspect = w / h;
    const cam = this.camera;
    cam.aspect = aspect;
    const vf = (cam.fov * Math.PI) / 180;
    const hf = 2 * Math.atan(Math.tan(vf / 2) * aspect);
    const halfW = 3.55;
    const dist = Math.max(halfW / Math.tan(hf / 2), 1.5 / Math.tan(vf / 2));
    const dir = new Vector3(0, 0.78, 0.63).normalize();
    const target = new Vector3(0, 0.1, -0.2);
    cam.position.copy(target).addScaledVector(dir, dist);
    cam.lookAt(target);
    cam.updateProjectionMatrix();
  }

  render() {
    this.renderer.render(this.world, this.camera);
    if (this.fig.dataset.ready !== "gl" && this.fig.dataset.ready !== "lost") this.fig.dataset.ready = "gl";
  }

  play() {
    if (this.opts.reduced) { this.p = 1; this.glow = 1; this.place(); this.render(); this.fig.dataset.done = "true"; return; }
    const SAIL = 1500, PULSE = 2400;
    const t0 = performance.now();
    const step = (now) => {
      const e = now - t0;
      this.p = easeInOut(clamp(e / SAIL, 0, 1));
      // two slow breaths of the siren glow after the ship arrives, then still
      const g = clamp((e - SAIL) / PULSE, 0, 1);
      this.glow = g <= 0 ? 1 : 0.5 + 0.5 * Math.cos(g * Math.PI * 4);
      this.place();
      this.render();
      if (e < SAIL + PULSE) requestAnimationFrame(step);
      else { this.glow = 1; this.place(); this.render(); this.fig.dataset.done = "true"; }
    };
    requestAnimationFrame(step);
  }

  retheme() {
    const t = (this.t = tokens());
    this.chartTex.dispose();
    this.chartTex = chartTexture(t, this.m);
    this.chart.material.map = this.chartTex;
    this.chart.material.needsUpdate = true;
    this.zero.material.color.copy(t.graphite);
    this.banner.material.color.copy(t.flagsmith);
    this.boundary.material.color.copy(t.contract);
    this.courseLine.material.color.copy(t.ink);
    this.bdotM.color.copy(t.contract);
    this.lookM.color.copy(t.ink);
    this.sirenM.color.copy(t.flagsmith); this.sirenM.emissive.copy(t.flagsmith);
    this.glowTex.dispose(); this.glowTex = glowTexture(t.flagsmith);
    for (const g of this.sirens) { g.userData.halo.material.map = this.glowTex; g.userData.halo.material.needsUpdate = true; }
    this.postM.color.copy(t.contract); this.ropeM.color.copy(t.contract);
    const sm = this.shipParts.mats;
    sm.hullM.color.copy(t.ink); sm.mast.color.copy(t.ink); sm.coilM.color.copy(t.contract); sm.sail.color.copy(t.sheet); sm.deck.color.copy(t.enamel);
    this.render();
  }
}

// Mount the header scene on a decision card. Returns null when the card has no reading to draw
// (collecting data, Flagsmith results missing): the header then stays as text only.
export function mountMast(fig, scene, opts = {}) {
  const m = mastModel(scene);
  if (!m) return null;
  fig.hidden = false;
  fig.setAttribute("aria-label", describe(m));
  const cap = fig.querySelector(".mast-cap");
  if (cap) cap.textContent = caption(m);
  let mast;
  try {
    mast = new Mast(fig, scene, opts);
  } catch (err) {
    fig.hidden = true;
    throw err;
  }
  mast.render();
  const io = new IntersectionObserver((es) => {
    if (es.some((e) => e.isIntersecting)) { io.disconnect(); mast.play(); }
  });
  io.observe(fig);
  return mast;
}
