// The sea for /sirens: a paper chart in daylight, an ink ship sailing Flagsmith's chance-to-win course, three
// violet sirens on the 95% line that glow while Flagsmith says "Winning", and the navy rope at the mast that
// pulls taut while the tied agent holds. Chart geometry matches the page's SVG chart: x is the look, depth is
// the chance to win on a normal (z) scale, further away is higher.
import {
  WebGLRenderer, Scene, PerspectiveCamera, Color, Group, Mesh, MeshBasicMaterial, MeshLambertMaterial,
  PlaneGeometry, CanvasTexture, SRGBColorSpace, Shape, ExtrudeGeometry, ShapeGeometry, CylinderGeometry,
  ConeGeometry, SphereGeometry, DodecahedronGeometry, TorusGeometry, RingGeometry, TubeGeometry,
  CatmullRomCurve3, CurvePath, LineCurve3, Vector3, BufferGeometry, Line, LineBasicMaterial, Sprite,
  SpriteMaterial, HemisphereLight, DirectionalLight, DoubleSide, Float32BufferAttribute, EdgesGeometry,
  LineSegments,
} from "three";

const INK = 0x121518, PAPER = 0xf4f2ec, SHEET = 0xfbfaf7, NAVY = 0x1f4e8c, VIOLET = 0x6837fc, LOSS = 0xa3361f;
const X0 = -10, X1 = 10;            // look 1 .. look K
const ZS = 1.55;                    // world units per z
const Z_TOP = 4.4, Z_BOT = -3.3;
const PW = 26, PD = 17;             // paper size

export function mountSea(host, { looks: K, zWin, reduced }) {
  const xOf = (k) => X0 + ((X1 - X0) * (k - 1)) / (K - 1);
  const dOf = (z) => -Math.max(Z_BOT, Math.min(Z_TOP, z)) * ZS + 0.6;

  const canvas = document.createElement("canvas");
  host.appendChild(canvas);
  const renderer = new WebGLRenderer({ canvas, antialias: true, alpha: false, powerPreference: "low-power" });
  renderer.setPixelRatio(Math.min(devicePixelRatio || 1, 1.5));
  renderer.outputColorSpace = SRGBColorSpace;
  const scene = new Scene();
  scene.background = new Color(PAPER);
  const camera = new PerspectiveCamera(30, 2, 0.1, 400);
  scene.add(new HemisphereLight(0xffffff, 0xd9d3c3, 2.2));
  const sun = new DirectionalLight(0xffffff, 1.4);
  sun.position.set(-6, 14, 8);
  scene.add(sun);

  // ---- the paper chart (lines and labels drawn into one texture) ----
  const tex = chartTexture(K, xOf, dOf, zWin);
  const paper = new Mesh(new PlaneGeometry(PW, PD), new MeshBasicMaterial({ map: tex }));
  paper.rotation.x = -Math.PI / 2;
  scene.add(paper);

  // ---- sirens on rocks just past the 95% line ----
  const sirens = [];
  const glowTex = radialTexture();
  for (const k of [Math.round(K * 0.22), Math.round(K * 0.55), Math.round(K * 0.86)]) {
    const g = new Group();
    g.position.set(xOf(k), 0, dOf(zWin) - 1.35);
    const rock = new Mesh(new DodecahedronGeometry(0.62, 0), new MeshLambertMaterial({ color: 0x8c8574, flatShading: true }));
    rock.scale.set(1.3, 0.55, 1);
    rock.position.y = 0.18;
    const vio = new MeshLambertMaterial({ color: VIOLET, emissive: VIOLET, emissiveIntensity: 0.15 });
    const body = new Mesh(new ConeGeometry(0.28, 0.9, 10), vio);
    body.position.y = 0.85;
    const head = new Mesh(new SphereGeometry(0.17, 14, 10), vio);
    head.position.y = 1.42;
    const glow = new Sprite(new SpriteMaterial({ map: glowTex, color: VIOLET, transparent: true, opacity: 0, depthWrite: false }));
    glow.scale.set(3.2, 3.2, 1);
    glow.position.y = 1.0;
    const ring = new Mesh(new RingGeometry(0.5, 0.58, 40), new MeshBasicMaterial({ color: VIOLET, transparent: true, opacity: 0, side: DoubleSide, depthWrite: false }));
    ring.rotation.x = -Math.PI / 2;
    ring.position.y = 0.03;
    g.add(rock, body, head, glow, ring);
    g.scale.setScalar(1.3);
    scene.add(g);
    sirens.push({ g, vio, glow, ring, phase: sirens.length * 0.7 });
  }

  // ---- the ship: ink hull, paper sail, mast, navy rope ----
  const ship = makeShip(SHEET);
  ship.g.scale.setScalar(1.35);
  scene.add(ship.g);
  const ropeMat = new MeshLambertMaterial({ color: NAVY, emissive: NAVY, emissiveIntensity: 0.25 });
  const rope = new Mesh(new BufferGeometry(), ropeMat);
  ship.g.add(rope);
  const coil = new Mesh(new TorusGeometry(0.075, 0.03, 6, 14), ropeMat);
  coil.rotation.x = Math.PI / 2;
  coil.position.set(0, 1.05, 0);
  ship.g.add(coil);

  // the visitor's ship once they ship: red sail, peels off to the sirens
  const yours = makeShip(0xf1d8d2, LOSS);
  yours.g.visible = false;
  yours.g.scale.setScalar(1.35);
  scene.add(yours.g);

  // ---- course ----
  const courseGeo = new BufferGeometry();
  courseGeo.setAttribute("position", new Float32BufferAttribute(new Float32Array((K + 1) * 3), 3));
  const course = new Line(courseGeo, new LineBasicMaterial({ color: INK }));
  scene.add(course);
  const dots = new Group();
  scene.add(dots);
  const dotGeo = new SphereGeometry(0.11, 10, 8);
  const dotInk = new MeshBasicMaterial({ color: INK }), dotVio = new MeshBasicMaterial({ color: VIOLET });

  // ---- the boundary rope on the chart (after the reveal) ----
  const bound = new Group();
  scene.add(bound);

  const st = {
    look: 0, looks: null, winning: false, taut: false, ship: null, done: false,
    pos: new Vector3(xOf(1) - 1.4, 0, dOf(0)), target: new Vector3(xOf(1) - 1.4, 0, dOf(0)),
    sing: 0, tight: 0, yoursT: 0, yoursFrom: null, yoursTo: null, reveal: 0, revealOn: false,
  };
  ship.g.position.copy(st.pos);

  function resize() {
    const w = host.clientWidth, h = host.clientHeight;
    if (!w || !h) return;
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    // fit the chart (labels and sirens included) at any aspect: search the camera distance along a fixed angle
    const corners = [[-11.6, dOf(Z_TOP) - 0.4], [12.2, dOf(Z_TOP) - 0.4], [-11.6, dOf(Z_BOT) + 1.3], [12.2, dOf(Z_BOT) + 1.3]]
      .map(([x, d]) => new Vector3(x, 0, d));
    const centre = new Vector3(0.3, 0, (dOf(Z_TOP) + dOf(Z_BOT)) / 2 + 0.3);
    const dir = new Vector3(0, Math.sin(1.0), Math.cos(1.0));
    let lo = 5, hi = 120;
    for (let i = 0; i < 24; i++) {
      const dist = (lo + hi) / 2;
      camera.position.copy(centre).addScaledVector(dir, dist);
      camera.lookAt(centre);
      camera.updateMatrixWorld();
      camera.updateProjectionMatrix();
      const fits = corners.every((c) => { const p = c.clone().project(camera); return Math.abs(p.x) < 0.97 && Math.abs(p.y) < 0.95; });
      if (fits) hi = dist; else lo = dist;
    }
    camera.position.copy(centre).addScaledVector(dir, hi);
    camera.lookAt(centre);
    camera.updateProjectionMatrix();
    wake();
  }

  function ropeGeometry(t) {
    // two stays from the mast top to bow and stern; sag shrinks as the rope pulls taut
    const top = new Vector3(0, 1.75, 0), bow = new Vector3(0.95, 0.42, 0), stern = new Vector3(-0.9, 0.42, 0);
    const sag = 0.32 * (1 - t) + 0.01;
    const mid = (a, b) => new Vector3((a.x + b.x) / 2, (a.y + b.y) / 2 - sag, (a.z + b.z) / 2 + 0.02);
    const path = new CurvePath();
    path.add(new CatmullRomCurve3([stern, mid(stern, top), top]));
    path.add(new CatmullRomCurve3([top, mid(top, bow), bow]));
    rope.geometry.dispose();
    rope.geometry = new TubeGeometry(path, 24, 0.026 + 0.022 * t, 5, false);
  }
  ropeGeometry(0);
  let lastTight = 0;

  function update(s) {
    const prevShip = st.ship;
    Object.assign(st, { look: s.look, looks: s.looks, winning: s.winning, taut: s.taut, ship: s.ship, done: s.done });
    // course to the current look
    const arr = courseGeo.attributes.position.array;
    let n = 0;
    dots.clear();
    for (let k = 1; k <= s.look; k++) {
      const z = s.looks[k - 1].z;
      if (z === null) continue;
      arr[n * 3] = xOf(k); arr[n * 3 + 1] = 0.03; arr[n * 3 + 2] = dOf(z);
      n++;
      const d = new Mesh(dotGeo, z > zWin ? dotVio : dotInk);
      d.position.set(xOf(k), 0.03, dOf(z));
      d.scale.setScalar(z > zWin ? 1.4 : 1);
      dots.add(d);
    }
    courseGeo.attributes.position.needsUpdate = true;
    courseGeo.setDrawRange(0, n);
    const last = s.look ? s.looks[s.look - 1] : null;
    if (last && last.z !== null) st.target.set(xOf(s.look), 0, dOf(last.z));
    else if (s.look) st.target.set(xOf(s.look), 0, dOf(0));
    if (s.ship && !prevShip) {
      yours.g.visible = true;
      yours.g.position.copy(st.pos);
      yours.g.rotation.copy(ship.g.rotation);
      const near = sirens.reduce((a, b) => (Math.abs(b.g.position.x - st.pos.x) < Math.abs(a.g.position.x - st.pos.x) ? b : a));
      st.yoursFrom = st.pos.clone();
      st.yoursTo = near.g.position.clone().add(new Vector3(0.2, 0, 1.0));
      st.yoursT = 0;
    }
    if (!s.ship && prevShip) yours.g.visible = false;
    wake();
  }

  function reveal(row, first) {
    bound.clear();
    const mk = (sign) => {
      const pts = row.map((b, i) => [first + i, b]).filter(([, b]) => b !== null && b <= (sign > 0 ? Z_TOP : -Z_BOT))
        .map(([k, b]) => new Vector3(xOf(k), 0.05, dOf(sign * b)));
      if (pts.length < 2) return;
      const p = new CurvePath();
      for (let i = 1; i < pts.length; i++) p.add(new LineCurve3(pts[i - 1], pts[i]));
      const m = new Mesh(new TubeGeometry(p, pts.length * 6, 0.07, 6, false), ropeMat);
      m.geometry.setDrawRange(0, 0);
      bound.add(m);
    };
    mk(1); mk(-1);
    st.revealOn = true;
    st.reveal = reduced ? 1 : 0;
    wake();
  }

  function reset() {
    bound.clear();
    st.revealOn = false;
    yours.g.visible = false;
    st.pos.set(xOf(1) - 1.4, 0, dOf(0));
    st.target.copy(st.pos);
    ship.g.position.copy(st.pos);
    update({ look: 0, looks: [], winning: false, taut: false, ship: null, done: false });
  }

  // ---- loop: runs only while something moves and the sea is on screen ----
  let raf = 0, visible = true, last = performance.now(), calm = 0;
  function wake() { if (!raf && visible) { last = performance.now(); raf = requestAnimationFrame(frame); } }
  function frame(now) {
    raf = 0;
    const dt = Math.min(0.05, (now - last) / 1000);
    last = now;
    const t = now / 1000;
    let moving = false;
    // ship eases to its look
    const k = reduced ? 1 : 1 - Math.exp(-dt * 3.2);
    const before = st.pos.clone();
    st.pos.lerp(st.target, k);
    const dx = st.target.x - before.x, dz = st.target.z - before.z;
    if (Math.hypot(dx, dz) > 0.002) { moving = true; ship.g.rotation.y = Math.atan2(-dz, Math.max(0.3, dx)) * 0.8; }
    ship.g.position.set(st.pos.x, Math.sin(t * 1.6) * 0.03, st.pos.z);
    ship.g.rotation.z = reduced ? 0 : Math.sin(t * 1.3) * 0.03;
    // sirens
    const singTarget = st.winning ? 1 : 0;
    st.sing += (singTarget - st.sing) * (reduced ? 1 : 1 - Math.exp(-dt * 4));
    if (Math.abs(singTarget - st.sing) > 0.01) moving = true;
    for (const s of sirens) {
      const pulse = reduced ? 1 : 0.8 + 0.2 * Math.sin(t * 3 + s.phase);
      s.glow.material.opacity = 0.75 * st.sing * pulse;
      s.vio.emissiveIntensity = 0.15 + 0.75 * st.sing;
      const r = ((t * 0.6 + s.phase) % 1);
      s.ring.scale.setScalar(1 + r * 3.2);
      s.ring.material.opacity = st.sing * (1 - r) * 0.55;
    }
    // rope
    const tightTarget = st.taut ? 1 : 0;
    st.tight += (tightTarget - st.tight) * (reduced ? 1 : 1 - Math.exp(-dt * 6));
    if (Math.abs(st.tight - lastTight) > 0.004) { ropeGeometry(st.tight); lastTight = st.tight; moving = true; }
    ropeMat.emissiveIntensity = 0.25 + 0.45 * st.tight;
    // your ship sails to the sirens and founders
    if (yours.g.visible && st.yoursT < 1) {
      st.yoursT = Math.min(1, st.yoursT + dt / (reduced ? 0.001 : 1.8));
      const e = 1 - (1 - st.yoursT) ** 3;
      yours.g.position.lerpVectors(st.yoursFrom, st.yoursTo, e);
      yours.g.rotation.z = -0.45 * e;
      yours.g.position.y = -0.25 * e;
      moving = true;
    }
    // the boundary rope draws itself
    if (st.revealOn && st.reveal < 1) {
      st.reveal = Math.min(1, st.reveal + dt / 1.6);
      moving = true;
    }
    if (st.revealOn) for (const m of bound.children) m.geometry.setDrawRange(0, Math.floor(m.geometry.index.count * st.reveal / 3) * 3);
    renderer.render(scene, camera);
    // keep animating while sirens sing (pulse) or things move; otherwise stop after a short settle
    if (moving || (st.sing > 0.01 && !reduced)) calm = 0; else calm++;
    if (calm < 10 && visible) raf = requestAnimationFrame(frame);
  }

  const ro = new ResizeObserver(resize);
  ro.observe(host);
  const io = new IntersectionObserver((es) => {
    visible = es.some((e) => e.isIntersecting) && !document.hidden;
    if (visible) wake();
  });
  io.observe(host);
  document.addEventListener("visibilitychange", () => { visible = !document.hidden; if (visible) wake(); });
  resize();

  return { update, reveal, reset, fleet() {}, renderer };
}

function makeShip(sailColor, sailEdge = INK) {
  const g = new Group();
  const s = new Shape();
  s.moveTo(-1.0, 0.45); s.lineTo(1.05, 0.45); s.lineTo(0.7, 0); s.lineTo(-0.75, 0); s.closePath();
  const hull = new Mesh(new ExtrudeGeometry(s, { depth: 0.5, bevelEnabled: false }), new MeshLambertMaterial({ color: INK }));
  hull.position.z = -0.25;
  const mast = new Mesh(new CylinderGeometry(0.035, 0.045, 1.4, 6), new MeshLambertMaterial({ color: 0x4b525a }));
  mast.position.y = 1.1;
  const ss = new Shape();
  ss.moveTo(0.05, 0.55); ss.lineTo(0.05, 1.75); ss.lineTo(0.85, 0.6); ss.closePath();
  const sailGeo = new ShapeGeometry(ss);
  const sail = new Mesh(sailGeo, new MeshLambertMaterial({ color: sailColor, side: DoubleSide }));
  const edge = new LineSegments(new EdgesGeometry(sailGeo), new LineBasicMaterial({ color: sailEdge }));
  g.add(hull, mast, sail, edge);
  return { g, sail };
}

function radialTexture() {
  const c = document.createElement("canvas");
  c.width = c.height = 128;
  const x = c.getContext("2d");
  const gr = x.createRadialGradient(64, 64, 0, 64, 64, 64);
  gr.addColorStop(0, "rgba(255,255,255,1)");
  gr.addColorStop(0.35, "rgba(255,255,255,.45)");
  gr.addColorStop(1, "rgba(255,255,255,0)");
  x.fillStyle = gr;
  x.fillRect(0, 0, 128, 128);
  const t = new CanvasTexture(c);
  t.colorSpace = SRGBColorSpace;
  return t;
}

function chartTexture(K, xOf, dOf, zWin) {
  const PX = 80;                       // texture pixels per world unit
  const c = document.createElement("canvas");
  c.width = PW * PX; c.height = PD * PX;
  const g = c.getContext("2d");
  const u = (x) => (x + PW / 2) * PX, v = (d) => (d + PD / 2) * PX;
  g.fillStyle = "#F4F2EC";
  g.fillRect(0, 0, c.width, c.height);
  // faint depth contours, like a sea chart
  g.strokeStyle = "rgba(31,78,140,.07)";
  g.lineWidth = 2;
  for (let i = 0; i < 9; i++) {
    g.beginPath();
    for (let x = 0; x <= c.width; x += 24) {
      const y = c.height * (0.1 + i * 0.1) + Math.sin(x / 190 + i * 1.7) * 22 + Math.sin(x / 61 + i) * 6;
      x ? g.lineTo(x, y) : g.moveTo(x, y);
    }
    g.stroke();
  }
  // look lines and chance lines
  g.strokeStyle = "#CFCAB9";
  g.lineWidth = 2;
  for (let k = 1; k <= K; k++) { g.beginPath(); g.moveTo(u(xOf(k)), v(dOf(3.6))); g.lineTo(u(xOf(k)), v(dOf(-3.1))); g.stroke(); }
  const rows = [[3.0902, "99.9%"], [0, "50%"], [-zWin, "5%"], [-3.0902, "0.1%"]];
  g.font = "500 30px 'Plex Mono', ui-monospace, monospace";
  g.fillStyle = "#4B525A";
  g.textAlign = "right";
  for (const [z, t] of rows) {
    g.beginPath(); g.moveTo(u(xOf(1)), v(dOf(z))); g.lineTo(u(xOf(K)), v(dOf(z))); g.stroke();
    g.fillText(t, u(xOf(1)) - 18, v(dOf(z)) + 10);
  }
  // the 95% line: Flagsmith's "Winning", in Flagsmith violet
  g.strokeStyle = "#6837FC";
  g.lineWidth = 5;
  g.setLineDash([26, 16]);
  g.beginPath(); g.moveTo(u(xOf(1)) - 10, v(dOf(zWin))); g.lineTo(u(xOf(K)) + 10, v(dOf(zWin))); g.stroke();
  g.setLineDash([]);
  g.fillStyle = "#6837FC";
  g.font = "600 34px 'Plex Cond', 'Arial Narrow', sans-serif";
  g.fillText("95%", u(xOf(1)) - 18, v(dOf(zWin)) + 12);
  g.textAlign = "left";
  g.fillText("WINNING", u(xOf(K)) + 22, v(dOf(zWin)) + 12);
  // look numbers along the near edge
  g.fillStyle = "#4B525A";
  g.textAlign = "center";
  g.font = "500 28px 'Plex Mono', ui-monospace, monospace";
  for (const k of [1, 5, 10, 15, K]) g.fillText(String(k), u(xOf(k)), v(dOf(-3.1)) + 44);
  g.font = "600 28px 'Plex Cond', 'Arial Narrow', sans-serif";
  g.fillText("LOOK", u((xOf(5) + xOf(10)) / 2), v(dOf(-3.1)) + 44);
  // compass rose, bottom right
  const cx = c.width - 170, cy = c.height - 150;
  g.strokeStyle = "rgba(18,21,24,.35)";
  g.lineWidth = 2;
  g.beginPath(); g.arc(cx, cy, 70, 0, Math.PI * 2); g.stroke();
  g.beginPath(); g.arc(cx, cy, 52, 0, Math.PI * 2); g.stroke();
  for (let i = 0; i < 8; i++) {
    const a = (i * Math.PI) / 4, r = i % 2 ? 46 : 92;
    g.beginPath(); g.moveTo(cx, cy); g.lineTo(cx + Math.cos(a) * r, cy + Math.sin(a) * r); g.stroke();
  }
  const t = new CanvasTexture(c);
  t.colorSpace = SRGBColorSpace;
  t.anisotropy = 4;
  return t;
}
