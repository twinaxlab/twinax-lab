// F10 (cable styles: straight, curved, right angles) and D3 (keyboard order on the canvas).
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { bendable, cablePath, readingOrder, stepKey, cableLayout, pointAt, lengthOf, bendFromApex, autoBow, shapeOf } from "../src/lib/geometry.js";
import { labShapeOf } from "../src/lib/linkstyles.js";

test("a straight cable is one segment; its middle carries the marks", () => {
  const p = cablePath({ x: 0, y: 0 }, { x: 100, y: 40 });
  assert.equal(p.d, "M0,0 L100,40"); assert.deepEqual(p.mid, { x: 50, y: 20 });
});

test("a curved cable bends to one side, by the bend asked or a gentle default", () => {
  const p = cablePath({ x: 0, y: 0 }, { x: 100, y: 0 }, "curved", 30);
  assert.equal(p.d, "M0,0 Q50,30 100,0");
  assert.deepEqual(p.mid, { x: 50, y: 15 });
  assert.match(cablePath({ x: 0, y: 0 }, { x: 100, y: 0 }, "curved").d, /Q50,20 /);
});

test("a right-angle cable goes the longer way first and its middle is on the path", () => {
  assert.equal(cablePath({ x: 0, y: 0 }, { x: 100, y: 40 }, "orthogonal").d, "M0,0 H50 V40 H100");
  assert.equal(cablePath({ x: 0, y: 0 }, { x: 40, y: 100 }, "orthogonal").d, "M0,0 V50 H40 V100");
  assert.deepEqual(cablePath({ x: 0, y: 0 }, { x: 100, y: 40 }, "orthogonal").mid, { x: 50, y: 20 });
});

test("reading order: rows top to bottom, then left to right; every item once", () => {
  const items = [{ key: "n:2", x: 300, y: 10 }, { key: "n:1", x: 10, y: 15 }, { key: "w:1", x: 50, y: 200 }, { key: "l:a", x: 5, y: 205 }];
  assert.deepEqual(readingOrder(items), ["n:1", "n:2", "l:a", "w:1"]);
});

test("arrows cycle through the list, Home and End jump, other keys do nothing", () => {
  const o = ["a", "b", "c"];
  assert.equal(stepKey(o, null, "ArrowDown"), "a");
  assert.equal(stepKey(o, "c", "ArrowRight"), "a");
  assert.equal(stepKey(o, "a", "ArrowUp"), "c");
  assert.equal(stepKey(o, "b", "Home"), "a");
  assert.equal(stepKey(o, "a", "End"), "c");
  assert.equal(stepKey(o, "a", "Enter"), null);
  assert.equal(stepKey([], null, "ArrowDown"), null);
  const seen = new Set(); let k = null;
  for (let i = 0; i < o.length; i++) { k = stepKey(o, k, "ArrowDown"); seen.add(k); }
  assert.equal(seen.size, o.length, "N presses visit all N items once");
});

// ---------------------------------------------------------------- curved cables like PNETLab and CML (owner 12-02)
const N = (id, x, y) => ({ id, x, y });
const cable = (id, a, b) => ({ id, a: { node: a }, b: { node: b } });
function lay(nodes, links, styles = {}, labShape = "curved") {
  const at = Object.fromEntries(nodes.map((n) => [n.id, n]));
  const endOf = (e) => at[e.node];
  return { L: cableLayout(links, endOf, (l) => styles[l.id] || {}, labShape), endOf };
}
const apexOf = (l, L, endOf, styles = {}) => cablePath(endOf(l.a), endOf(l.b), shapeOf(styles[l.id], "curved"), styles[l.id]?.bend || 0, L.get(l.id)).mid;

test("a ring of 4 bows outward: every apex is farther from the centre than its chord's middle", () => {
  const nodes = [N(1, 0, 0), N(2, 300, 0), N(3, 300, 300), N(4, 0, 300)];
  const links = [cable("a", 1, 2), cable("b", 2, 3), cable("c", 3, 4), cable("d", 4, 1)];
  const { L, endOf } = lay(nodes, links);
  for (const l of links) {
    const m = apexOf(l, L, endOf), A = endOf(l.a), B = endOf(l.b), mid = { x: (A.x + B.x) / 2, y: (A.y + B.y) / 2 };
    assert.ok(Math.hypot(m.x - 150, m.y - 150) > Math.hypot(mid.x - 150, mid.y - 150) + 20, `${l.id} bows inward`);
  }
});

test("a star's spokes all turn the same way as seen from the hub (a pinwheel, no crossing)", () => {
  const nodes = [N(1, 0, 0)], links = [];
  for (let i = 0; i < 6; i++) { const t = (i / 6) * 2 * Math.PI; nodes.push(N(10 + i, Math.cos(t) * 200, Math.sin(t) * 200)); links.push(cable(`s${i}`, 10 + i, 1)); }
  const { L, endOf } = lay(nodes, links);
  const sides = links.map((l) => { const h = endOf({ node: 1 }), o = endOf(l.a), m = apexOf(l, L, endOf);
    return Math.sign((o.x - h.x) * (m.y - h.y) - (o.y - h.y) * (m.x - h.x)); });
  assert.equal(new Set(sides).size, 1, `sides: ${sides}`);
});

test("parallel cables of one pair: centred indexes in id order; opposite stored directions never overlap; straight lanes", () => {
  const nodes = [N(1, 0, 0), N(2, 400, 0)];
  const three = [cable("p3", 1, 2), cable("p1", 1, 2), cable("p2", 2, 1)];
  const { L, endOf } = lay(nodes, three);
  assert.deepEqual(["p1", "p2", "p3"].map((id) => L.get(id).j), [-1, 0, 1]);
  const ys = three.map((l) => apexOf(l, L, endOf).y);
  assert.equal(new Set(ys.map((y) => Math.round(y))).size, 3, `apexes ${ys}`);             // p2 is stored 2 -> 1: still its own
  const s = lay(nodes, [cable("x", 1, 2), cable("y", 2, 1)], {}, "straight");
  assert.deepEqual(["x", "y"].map((id) => s.L.get(id).lane), [-0.5, 0.5]);
  const lines = ["x", "y"].map((id) => cablePath(s.endOf(id === "x" ? { node: 1 } : { node: 2 }), s.endOf(id === "x" ? { node: 2 } : { node: 1 }), "", 0, s.L.get(id)).mid.y);
  assert.equal(Math.abs(lines[0] - lines[1]), 12);                                           // 12 px lanes, whatever the direction
});

test("cables leaving one device a few degrees apart get different bows (they part instead of overlapping)", () => {
  const nodes = [N(1, 0, 0), N(2, 400, -100), N(3, 520, -100)];
  const links = [cable("a", 1, 2), cable("b", 1, 3)];
  const { L, endOf } = lay(nodes, links);
  const [ma, mb] = links.map((l) => apexOf(l, L, endOf));
  assert.notEqual(L.get("a").s * L.get("a").m, L.get("b").s * L.get("b").m);
  assert.ok(Math.abs(ma.y - mb.y) > 15, `apexes ${ma.y} ${mb.y}`);
});

test("the automatic bow is clamped; a cable with its own bend keeps it and stays out of the fan", () => {
  assert.equal(autoBow(30), 12); assert.equal(autoBow(2000), 120); assert.equal(autoBow(300), 60);
  const nodes = [N(1, 0, 0), N(2, 400, 0)], l = cable("a", 1, 2), styles = { a: { shape: "curved", bend: -90 } };
  const { L, endOf } = lay(nodes, [l, cable("b", 1, 2)], styles);
  assert.match(cablePath(endOf(l.a), endOf(l.b), "curved", -90, L.get("a")).d, /Q200,-90 /);
  assert.equal(L.get("b").j, 0);                                                              // alone among the automatic ones
});

test("labels at a distance along the cable: pointAt runs along the curve; the end itself at 0", () => {
  const g = cablePath({ x: 0, y: 0 }, { x: 300, y: 0 }, "", 0, null);
  assert.deepEqual(pointAt(g, "a", 0), { x: 0, y: 0 }); assert.deepEqual(pointAt(g, "b", 50), { x: 250, y: 0 });
  const q = cablePath({ x: 0, y: 0 }, { x: 300, y: 0 }, "curved", 120, null), len = lengthOf(q);
  assert.ok(len > 300 && len < 340, `length ${len}`);
  const p = pointAt(q, "a", len);
  assert.ok(Math.hypot(p.x - 300, p.y) < 1);
});

test("the bend handle: the apex where it is gives the bend back; near the chord: automatic; clamped to the server's range", () => {
  const a = { x: 0, y: 0 }, b = { x: 400, y: 0 }, g = cablePath(a, b, "curved", 80, null);
  assert.equal(bendFromApex(a, b, g.mid), 80);
  assert.equal(bendFromApex(a, b, { x: 200, y: 4 }), 0);
  assert.equal(bendFromApex(a, b, { x: 200, y: 900 }), 300);
});

test("right angles: within 6 px of aligned, straight; two of one pair get their own elbows; no layout: as before", () => {
  assert.equal(cablePath({ x: 0, y: 0 }, { x: 100, y: 4 }, "orthogonal").d, "M0,0 L100,4");
  assert.equal(cablePath({ x: 0, y: 0 }, { x: 100, y: 40 }, "orthogonal").d, "M0,0 H50 V40 H100");
  assert.match(cablePath({ x: 0, y: 0 }, { x: 100, y: 0 }, "curved").d, /Q50,20 /);
  const nodes = [N(1, 0, 0), N(2, 300, 200)], links = [cable("a", 1, 2), cable("b", 1, 2)];
  const { L, endOf } = lay(nodes, links, {}, "orthogonal");
  const d = links.map((l) => cablePath(endOf(l.a), endOf(l.b), "orthogonal", 0, L.get(l.id)).d);
  assert.notEqual(d[0], d[1]);
});

test("the canvas lays cables out from the stored positions only, never per drag frame", () => {
  const src = fs.readFileSync(new URL("../src/Canvas.svelte", import.meta.url), "utf8");
  const body = /const storedEnd = \(end\) => \{([\s\S]*?)\n  \};/.exec(src)[1];
  assert.doesNotMatch(body, /dragPos|remotePos|pos\(/);
  assert.match(src, /const lays = \$derived\(cableLayout\(links, storedEnd, styleOf, labShape, spots\)\);/);
});

const canvas = fs.readFileSync(new URL("../src/Canvas.svelte", import.meta.url), "utf8");
const app = fs.readFileSync(new URL("../src/App.svelte", import.meta.url), "utf8");
const dialogs = fs.readFileSync(new URL("../src/Dialogs.svelte", import.meta.url), "utf8");
const cmds = fs.readFileSync(new URL("../src/lib/commands.js", import.meta.url), "utf8");

test("the lab's default path: auto unless the lab says curved, straight or right angles; a cable's own path wins", () => {
  assert.equal(labShapeOf({}), "auto"); assert.equal(labShapeOf(null), "auto"); assert.equal(labShapeOf({ lab: { shape: "curved" } }), "curved");
  assert.equal(labShapeOf({ lab: { shape: "straight" } }), ""); assert.equal(labShapeOf({ lab: { shape: "orthogonal" } }), "orthogonal");
  assert.equal(shapeOf({}, "curved"), "curved"); assert.equal(shapeOf({ shape: "straight" }, "curved"), "");
  assert.equal(shapeOf({}, ""), ""); assert.equal(shapeOf({ shape: "curved" }, ""), "curved");
});

test("labels are planned again only where something changed; never from a dragged position (the drop frame)", () => {
  assert.match(canvas, /const r = planLabels\(cables, boxes, untrack\(\(\) => labelMemo\), ART\);/);
  assert.match(canvas, /const pl = pillPlan\.get\(`\$\{l\.id\}:\$\{end\}`\)/);             // a drag keeps the planned distance: no search per frame
  const storedOnly = /const pillPlan = \$derived\.by\(\(\) => \{([\s\S]*?)\n  \}\);/.exec(canvas)[1];
  assert.doesNotMatch(storedOnly, /dragPos|remotePos|endPoint\(/);
});

test("a bend and the lab's default are link_style operations: one Ctrl+Z step, seen by every viewer", () => {
  assert.match(app, /send\(\{ op: "link_style", key: "lab", style: shape === "auto" \? \{\} : \{ shape \}, was \}\);/);
  assert.match(app, /send\(\{ op: "link_style", key, style, was \}\);/);
  assert.match(app, /\{styles\} \{labShape\} \{onBend\}/);
  assert.match(cmds, /add\("lab\.curved", "Curved cables", "View", 1,/);
  assert.match(dialogs, /\{ value: "", label: "Lab default" \}, \{ value: "straight", label: "Straight" \}, \{ value: "curved", label: "Curved" \}, \{ value: "orthogonal", label: "Right angles" \}/);
  assert.match(dialogs, /bend: drawnCurved\(\) \? Math\.round/);
});

import { inverse } from "../src/lib/history.js";
test("Ctrl+Z after a bend or a change of the lab's default puts back what was drawn before", () => {
  assert.deepEqual(inverse({}, { op: "link_style", key: "lab", style: { shape: "straight" }, was: {} }),
    { op: "link_style", key: "lab", style: {}, was: { shape: "straight" } });
  assert.deepEqual(inverse({}, { op: "link_style", key: "network7", style: { bend: -120 }, was: { color: "#e11d48" } }),
    { op: "link_style", key: "network7", style: { color: "#e11d48" }, was: { bend: -120 } });
});

// ---------------------------------------------------------------- Fable round 2 (12-02)
import { planLabels } from "../src/lib/labels.js";
import { bendDrag, MOVE_PX, ROUND } from "../src/lib/geometry.js";
import { svgString, cableShapes } from "../src/lib/exporter.js";
import { links as labLinks } from "../src/lib/model.js";

test("item 3: a bend handle moved under 3 px is a click; once moving, the apex follows by the distance moved, never jumps", () => {
  const a = { x: 0, y: 0 }, b = { x: 400, y: 0 }, apex0 = cablePath(a, b, "curved", 80, null).mid;   // apex at y 40
  const down = { x: 500, y: 300 }, grab = { x: 205, y: 46 };                                     // grabbed 5 px off the apex's centre
  assert.equal(MOVE_PX, 3);
  assert.equal(bendDrag(a, b, apex0, down, { x: 502, y: 301 }, grab, { x: 207, y: 47 }), null);     // a click with a little hand movement
  assert.equal(bendDrag(a, b, apex0, down, { x: 500, y: 320 }, grab, { x: 205, y: 66 }), 120);      // 20 down: the apex 60, the bend 120
  assert.equal(bendDrag(a, b, apex0, down, { x: 500, y: 301 }, grab, { x: 205, y: 47 }, true), 82); // once moving, 1 px counts
  assert.match(canvas, /ondblclick=\{\(e\) => \{ e\.stopPropagation\(\); if \(styleOf\(bendable\)\.bend\) onBend\(bendable, 0\); \}\}/);
  assert.match(canvas, /if \(bend === null\) return;\s+\/\/ under 3 px: a click, not a bend/);
  // the pointer is captured only once it moves: captured at the press, the double-click went to the canvas, not the handle
  assert.match(canvas, /if \(!drag\.moved\) svg\.setPointerCapture\?\.\(drag\.pointer\);/);
  assert.doesNotMatch(/function bendDown[\s\S]*?\n  \}/.exec(canvas)[0], /setPointerCapture/);
});

test("item 5a: a cable's side is a pure function of the stored positions: every screen, a reload and the export agree", () => {
  // a ring side placed right at the threshold (across ~ ROUND): an earlier layout, or none, gives the same side
  const nodes = [N(1, 0, 0), N(2, 300, 0), N(3, 300, 300), N(4, 0, 300), N(5, 150, -330)];
  const links = [cable("a", 1, 2), cable("b", 2, 3), cable("c", 3, 4), cable("d", 4, 1), cable("e", 1, 5), cable("f", 2, 5)];
  const at = Object.fromEntries(nodes.map((n) => [n.id, n])), endOf = (e) => at[e.node];
  const fresh = cableLayout(links, endOf, () => ({}), "curved");
  // an earlier position of device 5 where some cable bowed the other way (the case a kept side got wrong)
  let before = null;
  for (let dx = -300; dx <= 300 && !before; dx += 10) {
    const moved = Object.fromEntries(nodes.map((n) => [n.id, { ...n, x: n.x + (n.id === 5 ? dx : 0) }]));
    const l = cableLayout(links, (e) => moved[e.node], () => ({}), "curved");
    if (links.some((c) => l.get(c.id).s !== fresh.get(c.id).s)) before = l;
  }
  assert.ok(before, "no earlier position gives another side");
  const again = cableLayout(links, endOf, () => ({}), "curved", before);                       // an old 5th argument is ignored
  assert.deepEqual([...again], [...fresh]);
  assert.ok(ROUND > 0);
});

test("item 5b: an export holds every cable's bow and label: a bend of 300 is not cut", () => {
  const node = (id, left, top, ifs) => ({ id, name: `R${id}`, template: "vios", left, top, interfaces: ifs });
  const lab = { nodes: { 1: node(1, 0, 0, { 0: { name: "Gi0/0", network_id: 9 } }), 2: node(2, 400, 0, { 0: { name: "Gi0/0", network_id: 9 } }) },
                networks: { 9: { id: 9, name: "p9", visibility: 0, left: 0, top: 0 } }, texts: {} };
  const L = labLinks(lab), styles = { network9: { shape: "curved", bend: -300, label: "uplink to the core" } };
  const [c] = cableShapes(lab, L, styles);
  const vb = /viewBox="(-?\d+) (-?\d+) (\d+) (\d+)"/.exec(svgString(lab, L, { icons: {}, styles })).slice(1).map(Number);
  const inside = (x, y) => x >= vb[0] && y >= vb[1] && x <= vb[0] + vb[2] && y <= vb[1] + vb[3];
  assert.ok(c.geo.mid.y < -100, `apex ${c.geo.mid.y}`);                                         // far above the devices
  assert.ok(inside(c.geo.mid.x, c.geo.mid.y - 4), `apex outside ${vb}`);
  assert.ok(inside(c.box[0], c.box[1]) && inside(c.box[0] + c.box[2], c.box[1] + c.box[3]), `label outside ${vb}`);
});

test("item 5c: a device dropped over another cable's label makes that label move; untouched labels keep their place", () => {
  const box = (x, y) => ({ x0: x - 40, x1: x + 40, y0: y - 32, y1: y + 60 });
  const mk = (id, p, q, na, nb, nodes) => ({ id, nodes, names: { a: na, b: nb }, sig: `${p.x},${p.y},${q.x},${q.y}`, geo: () => cablePath(p, q, "", 0, null) });
  const A = { x: 0, y: 0 }, B = { x: 600, y: 0 }, C = { x: 0, y: 400 }, D = { x: 600, y: 400 };
  const cables = [mk("ab", A, B, "Gi0/0", "Gi0/1", { a: 1, b: 2 }), mk("cd", C, D, "Gi0/0", "Gi0/1", { a: 3, b: 4 })];
  const boxes = new Map([[1, box(A.x, A.y)], [2, box(B.x, B.y)], [3, box(C.x, C.y)], [4, box(D.x, D.y)], [5, box(300, 900)]]);
  const one = planLabels(cables, boxes, null);
  const lab1 = one.plan.get("ab:a");
  // device 5 (no cable) dropped onto the ab cable's a label
  const boxes2 = new Map(boxes); boxes2.set(5, box(lab1.x + 10, lab1.y - 20));
  const two = planLabels(cables, boxes2, one.memo);
  const lab2 = two.plan.get("ab:a"), f = boxes2.get(5);
  assert.notDeepEqual([lab2.x, lab2.y], [lab1.x, lab1.y]);
  assert.ok(!(lab2.x + lab2.hw > f.x0 && lab2.x - lab2.hw < f.x1 && lab2.y + 13 > f.y0 && lab2.y - 13 < f.y1), "still under the device");
  assert.equal(two.plan.get("cd:a"), one.plan.get("cd:a"));                                    // the far cable's label is kept as it was
});

// ---------------------------------------------------------------- the drawing batch, owner 12-20: a single cable is straight
test("auto: one cable between two devices is straight, two or three are curved evenly on both sides, a bend or a shape of its own wins", () => {
  const nodes = [N(1, 0, 0), N(2, 400, 0), N(3, 0, 400), N(4, 400, 400)];
  const links = [cable("a", 1, 2), cable("b", 1, 3), cable("c", 1, 3), cable("d", 2, 4), cable("e", 3, 4)], styles = { d: { bend: 60 }, e: { shape: "curved" } };
  const { L, endOf } = lay(nodes, links, styles, "auto"), path = (l) => cablePath(endOf(l.a), endOf(l.b), shapeOf(styles[l.id], "auto"), styles[l.id]?.bend || 0, L.get(l.id));
  assert.match(path(links[0]).d, /^M0,0 L400,0$/);
  const [b, c] = [path(links[1]), path(links[2])];
  assert.match(b.d, /Q/); assert.equal(Math.round(b.mid.x + c.mid.x), 0); assert.ok(Math.abs(b.mid.x - c.mid.x) >= 19);
  assert.match(path(links[3]).d, /Q/); assert.match(path(links[4]).d, /Q/);
});
test("auto: a cable whose straight line runs through a third device bows round it", () => {
  const nodes = [N(1, 0, 0), N(2, 200, 0), N(3, 400, 0)], l = cable("a", 1, 3);
  const { L, endOf } = lay(nodes, [l, cable("b", 1, 2), cable("c", 2, 3)], {}, "auto"), g = cablePath(endOf(l.a), endOf(l.b), "curved", 0, L.get("a"));
  assert.ok(Math.abs(g.mid.y - endOf({ node: 2 }).y) > 45, String(g.mid.y));
  assert.match(cablePath(endOf({ node: 1 }), endOf({ node: 2 }), "curved", 0, L.get("b")).d, /L/);
});

test("in a lab on the default, no two cables between the same devices lie on each other, whatever their shapes", () => {
  const SHAPES = ["", "straight", "curved", "orthogonal"], mixes = (n) => (n ? mixes(n - 1).flatMap((m) => SHAPES.map((s) => [...m, s])) : [[]]);
  for (const to of [[100, 0], [200, 0], [400, 4], [0, 260], [180, 140]]) for (const n of [2, 3, 4]) for (const mix of mixes(n)) {
    const links = mix.map((_, i) => ({ id: `k${i}`, a: i % 2 ? { node: 2, iface: i } : { node: 1, iface: i }, b: i % 2 ? { node: 1, iface: i } : { node: 2, iface: i } }));
    const at = (e) => (e.node === 1 ? { x: 0, y: 0 } : { x: to[0], y: to[1] }), style = (l) => (mix[+l.id.slice(1)] ? { shape: mix[+l.id.slice(1)] } : {});
    const lays = cableLayout(links, at, style, "auto");
    const mids = links.map((l) => { const g = cablePath(at(l.a), at(l.b), shapeOf(style(l), "auto"), 0, lays.get(l.id)); return g.mid; });
    for (let i = 0; i < n; i++) for (let j = 0; j < i; j++) {
      const right = [mix[i], mix[j]].filter((s) => s === "orthogonal").length === 1 && Math.abs(to[0]) >= 6 && Math.abs(to[1]) >= 6;      // its corners part it from the others
      assert.ok(right || Math.hypot(mids[i].x - mids[j].x, mids[i].y - mids[j].y) > 5, `${mix} at ${to}: ${i} on ${j}`);
    }
  }
});

test("a plain and a right-angle cable between two devices in line lie beside each other in a straight lab too", () => {
  const links = [0, 1].map((i) => ({ id: `k${i}`, a: { node: 1, iface: i }, b: { node: 2, iface: i } })), at = (e) => ({ x: e.node === 1 ? 0 : 300, y: 0 });
  const l = cableLayout(links, at, (x) => (x.id === "k1" ? { shape: "orthogonal" } : {}), "straight");
  assert.notEqual(l.get("k0").lane, l.get("k1").lane);
});

test("a straight cable bows round a device in its way that has no cable itself", () => {
  const links = [{ id: "a", a: { node: 1, iface: 0 }, b: { node: 2, iface: 0 } }], at = (e) => ({ x: e.node === 1 ? 0 : 600, y: 0 });
  const ends = [{ k: "n:1", x: 0, y: 0 }, { k: "n:2", x: 600, y: 0 }];
  assert.equal(cableLayout(links, at, () => ({}), "auto", ends).get("a").flat, true);
  assert.equal(cableLayout(links, at, () => ({}), "auto", [...ends, { k: "n:3", x: 300, y: 4 }]).get("a").flat, false);
  assert.match(fs.readFileSync(new URL("../src/lib/exporter.js", import.meta.url), "utf8"), /labShape, others\)/);
});

test("a cable's window keeps its bend when only its colour changes: every path but a straight one carries a bend", () => {
  assert.deepEqual([["", "auto"], ["", undefined], ["", "curved"], ["curved", "straight"]].map(([s, l]) => bendable(s, l)), [true, true, true, true]);
  assert.deepEqual([["", "straight"], ["", "orthogonal"], ["straight", "auto"], ["orthogonal", "curved"]].map(([s, l]) => bendable(s, l)), [false, false, false, false]);
  assert.match(dialogs, /const drawnCurved = \(\) => bendable\(form\.shape, a\.labShape\);/);
});
