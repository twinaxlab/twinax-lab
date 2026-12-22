import { test } from "node:test";
import assert from "node:assert/strict";
import { screenToWorld, worldToScreen, snap, zoomAt, wheelView, isNotch, fit, clampZoom, reframe, bring, roomKeeper } from "../src/lib/geometry.js";

test("screen and world round-trip", () => {
  const v = { x: 30, y: -12, k: 1.5 };
  const w = screenToWorld(v, { x: 100, y: 200 });
  const s = worldToScreen(v, w);
  assert.ok(Math.abs(s.x - 100) < 1e-9 && Math.abs(s.y - 200) < 1e-9);
});

test("zoom at a point keeps that point fixed", () => {
  const v = { x: 10, y: 20, k: 1 };
  const p = { x: 300, y: 150 };
  const before = screenToWorld(v, p);
  const z = zoomAt(v, 1.25, p);
  const after = screenToWorld(z, p);
  assert.ok(Math.abs(before.x - after.x) < 1e-9 && Math.abs(before.y - after.y) < 1e-9);
  assert.equal(z.k, 1.25);
});

test("zoom is clamped between 0.2 and 4", () => {
  assert.equal(clampZoom(10), 4);
  assert.equal(clampZoom(0.01), 0.2);
  assert.equal(zoomAt({ x: 0, y: 0, k: 4 }, 2, { x: 0, y: 0 }).k, 4);
});

test("snap to a 20 px grid", () => {
  assert.equal(snap(29), 20);
  assert.equal(snap(31), 40);
  assert.equal(snap(-9), -0 || 0);
  assert.equal(snap(47, 10), 50);
});

test("fit puts every box inside the viewport", () => {
  const boxes = [{ x: 0, y: 0, w: 50, h: 50 }, { x: 1000, y: 600, w: 50, h: 50 }];
  const size = { w: 800, h: 500 };
  const v = fit(boxes, size);
  for (const b of boxes) {
    const a = worldToScreen(v, { x: b.x, y: b.y }), c = worldToScreen(v, { x: b.x + b.w, y: b.y + b.h });
    assert.ok(a.x >= 0 && a.y >= 0 && c.x <= size.w && c.y <= size.h, JSON.stringify({ a, c, v }));
  }
});

test("fit of an empty lab is the identity view", () => {
  assert.deepEqual(fit([], { w: 800, h: 500 }), { x: 0, y: 0, k: 1 });
});

test("the wheel: a mouse notch zooms where it points, a pinch follows the fingers, two fingers pan (owner 12-19)", () => {
  const v = { x: 10, y: 20, k: 1 }, p = { x: 300, y: 200 }, ev = (o) => ({ deltaX: 0, deltaY: 0, deltaMode: 0, ...o });
  assert.ok(isNotch(ev({ deltaY: 120 })) && isNotch(ev({ deltaY: 3, deltaMode: 1 })) && !isNotch(ev({ deltaY: 8 })) && !isNotch(ev({ deltaX: 60, deltaY: 60 })));
  const notch = wheelView(v, ev({ deltaY: -120 }), p, true).k;
  assert.ok(notch > 1.05 && notch < 1.1, `a notch is a small step, not a jump: ${notch}`);
  assert.equal(wheelView(v, ev({ deltaY: -3, deltaMode: 1 }), p, true).k, notch, "Firefox counts lines: the same step");
  assert.ok(wheelView(v, ev({ deltaY: -30 }), p, true).k < 1.03, "a fine wheel turns in fine steps");
  assert.ok(Math.abs(wheelView(wheelView(v, ev({ deltaY: -120 }), p, true), ev({ deltaY: 120 }), p, true).k - 1) < 1e-9, "back is back");
  let z = v; for (let i = 0; i < 20; i++) z = wheelView(z, ev({ deltaY: -5, ctrlKey: true }), p, false);
  assert.ok(z.k > 2.5 && z.k < 3, `an ordinary pinch gives ${z.k}`);                       // was 1.15: the drawing hardly moved
  assert.ok(Math.abs(screenToWorld(z, p).x - screenToWorld(v, p).x) < 1e-9);
  assert.deepEqual(wheelView(v, ev({ deltaX: 4, deltaY: 6 }), p, false), { x: 6, y: 14, k: 1 });
});

// The side opening hid half of the lab (owner, 2026-12-19): what was in sight stays in sight
const BOXES = [{ x: 0, y: 0, w: 96, h: 94 }, { x: 900, y: 500, w: 96, h: 94 }], WIDE = { w: 1430, h: 780 }, SLIM = { w: 910, h: 780 };
const seen = (b, v, s) => b.x * v.k + v.x >= 0 && b.y * v.k + v.y >= 0 && (b.x + b.w) * v.k + v.x <= s.w && (b.y + b.h) * v.k + v.y <= s.h;

test("a smaller room never changes the zoom: the lab slides into the empty room, and the picked device stays in sight", () => {
  const v = fit(BOXES, WIDE), n = reframe(BOXES, v, WIDE, SLIM);                                          // too wide for it at this zoom
  assert.ok(BOXES.every((b) => seen(b, v, WIDE)) && !BOXES.every((b) => seen(b, v, SLIM)));
  assert.equal(n.k, v.k);
  assert.ok(seen(BOXES[0], n, SLIM) && n.x < v.x, "the empty room on the left is used first");
  const p = reframe(BOXES, v, WIDE, SLIM, BOXES[1]);
  assert.ok(seen(BOXES[1], p, SLIM) && p.k === v.k);
  const small = { x: 400, y: 100, k: 0.5 }, m = reframe(BOXES, small, WIDE, { w: 800, h: 780 });         // there is room: all of it stays
  assert.ok(BOXES.every((b) => seen(b, m, { w: 800, h: 780 })) && m.k === 0.5);
  assert.equal(reframe(BOXES, v, WIDE, WIDE), v);
});

test("a drawing moved in close keeps its place; only the picked device is brought back from under the side", () => {
  const v = { x: -300, y: -100, k: 1.4 }, far = { x: 800, y: 300, w: 96, h: 94 };
  assert.equal(reframe(BOXES, v, WIDE, SLIM), v);
  const n = reframe(BOXES, v, WIDE, SLIM, far);
  assert.ok(seen(far, n, SLIM) && n.k === 1.4 && n.y === v.y);
  const half = { x: 860, y: 100, k: 1 };                      // at the right edge, half out
  assert.ok(seen({ x: 0, y: 0, w: 96, h: 94 }, bring({ x: 0, y: 0, w: 96, h: 94 }, half, SLIM), SLIM));
});

test("the side closes: the drawing is as it was, also after its border was dragged", () => {
  const v = fit(BOXES, WIDE), r = roomKeeper();
  assert.equal(r.change(WIDE, v, BOXES), v);
  const slim = r.change(SLIM, v, BOXES, BOXES[1]), slimmer = r.change({ w: 600, h: 780 }, slim, BOXES, BOXES[1]);
  assert.ok(seen(BOXES[1], slim, SLIM) && seen(BOXES[1], slimmer, { w: 600, h: 780 }) && slimmer.k === v.k);
  assert.deepEqual(r.change(WIDE, slimmer, BOXES), v);
});

test("moved in close: a device picked half out of sight is brought from under the side, and the drawing is given back", () => {
  const v = { x: -300, y: -100, k: 1.4 }, r = roomKeeper(), edge = { x: 1190, y: 300, w: 96, h: 94 };       // cut by the right edge
  r.change(WIDE, v, BOXES);
  const open = r.change(SLIM, v, BOXES, edge);
  assert.ok(seen(edge, open, SLIM) && open.k === 1.4);
  const slid = bring({ x: 0, y: 300, w: 96, h: 94 }, open, SLIM); r.moved(open, slid);                      // a second one picked, slid in by the app
  assert.deepEqual(r.change(WIDE, slid, BOXES), v);
  r.change(SLIM, v, BOXES); const mine = { x: 5, y: 5, k: 1 };                                              // moved by the user: never taken back
  assert.equal(r.change(WIDE, mine, [...BOXES, { x: 5000, y: 0, w: 9, h: 9 }]), mine);
});

test("moved in close: every width of the side keeps the picked device in sight, also one the first view never showed", () => {
  const v = { x: 0, y: 0, k: 1 }, room = (w) => ({ w, h: 900 }), dev = (x) => ({ x, y: 300, w: 96, h: 94 }), boxes = [dev(0), dev(1484), dev(1590), dev(3000)], r = roomKeeper();
  r.change(room(1590), v, boxes);
  const open = r.change(room(1170), v, boxes, boxes[1]), b = bring(boxes[2], open, room(1170)); r.moved(open, b);
  const wide = r.change(room(924), b, boxes, boxes[2]);
  assert.ok(seen(boxes[2], wide, room(924)), "the console opened and its device was gone");
  const again = r.change(room(1170), wide, boxes, boxes[2]);
  assert.ok(seen(boxes[2], again, room(1170)));
  assert.deepEqual(r.change(room(1590), again, boxes), v);
});

test("a title or a legend that was in sight stays in sight; one far away changes nothing", () => {
  const v = fit([BOXES[0]], WIDE), legend = { x: 400, y: 0, w: 200, h: 80 }, far = { x: 9000, y: 0, w: 200, h: 80 };
  const was = { x: 300, y: 0, k: 1 }, size = { w: 700, h: 780 };
  assert.ok(seen(legend, was, WIDE));
  const n = reframe([BOXES[0]], was, WIDE, size, null, [legend, far]);
  assert.ok(seen(legend, n, size) && seen(BOXES[0], n, size) && v);
});

test("a network's name stands under its whole picture in the styles that fill its square", async () => {
  const { netItem, nameBox, NAMED } = await import("../src/lib/labels.js"), w = { id: 1, left: 100, top: 100, name: "NAT" };
  for (const full of [false, true]) { const it = netItem(w, 100, 100, full); assert.ok(nameBox(it, "below", NAMED).y0 >= it.tile.y1 - 1, `full ${full}`); }
  assert.equal(netItem(w, 100, 100, true).tile.y1, 162, "the picture's lower edge: 68 units around the middle of the stored square");
});
