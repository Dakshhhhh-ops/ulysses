import { test } from "node:test";
import assert from "node:assert/strict";
import { mastModel, describe, caption, ropeTension } from "./mast.js";
import { frameMedian } from "./bell.js";

const scene = {
  kind: "card",
  decision: { outcome: "hold", z: 1.9421, boundary_z: 2.6244, t: 0.62, look_number: 3, looks_planned: 30, ctw: "97.39%", needs: "99.57%" },
  history: [
    { seq: 1, counted: false, z: null },
    { seq: 2, counted: true, t: 0.2, z: 0.0231, boundary_z: 4.884, look_number: 1, siren: false, ctw: "50.92%" },
    { seq: 3, counted: true, t: 0.41, z: 1.3594, boundary_z: 3.3158, look_number: 2, siren: false, ctw: "91.30%" },
    { seq: 4, counted: true, t: 0.62, z: 1.9421, boundary_z: 2.6244, look_number: 3, siren: true, ctw: "97.39%" },
  ],
};

test("the header scene reads the card's own numbers", () => {
  const m = mastModel(scene);
  assert.equal(m.looks.length, 3);
  assert.deepEqual(m.sirens, [3]);
  assert.match(m.rope, /^taut: z 1\.94 against the boundary's 2\.62/);
  const d = describe(m);
  assert.match(d, /look 3 of 30 Flagsmith says 97\.39% chance to win; the contract needs 99\.57%/i);
  assert.match(d, /Winning and the contract held: look 3\./);
  assert.equal(caption(m), "Look 3/30 · Flagsmith 97.39% · needs 99.57% · rope taut · 1 siren");
});

test("the rope tightens as Flagsmith's reading nears the boundary, and a win unties it", () => {
  assert.ok(ropeTension(0, 2.6) < ropeTension(1.9, 2.6));
  assert.equal(ropeTension(2.6, 2.6), 1);
  const win = mastModel({ ...scene, decision: { ...scene.decision, outcome: "win", z: 2.8 } });
  assert.equal(win.tension, 0);
  assert.match(win.rope, /^untied/);
});

test("no reading, no scene", () => {
  assert.equal(mastModel({ ...scene, decision: { ...scene.decision, z: null } }), null);
  assert.equal(mastModel({ kind: "sign" }), null);
});

test("the speed check ignores warm-up stalls and uses the median", () => {
  const t = [0, 400, 17, 350, 50, 50, ...Array(30).fill(17)];
  assert.equal(frameMedian(t), 17);
  assert.equal(frameMedian([0, 0, 0, 0, 0, 0, ...Array(30).fill(40)]), 40);
});
