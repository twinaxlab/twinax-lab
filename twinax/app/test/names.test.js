// Row 17 / the 120-device lab: under 50 % zoom every name is written where it has room (11 px on screen): under its device,
// else over it, else beside it; one with no room anywhere is left out and counted, the pointed-at and selected ones and their neighbours first.
import { test } from "node:test";
import assert from "node:assert/strict";
import { namesPlaced, nameY, nameBox, wordsBox, planLabels, NAMED, nameSpot, movedName, deviceItem, netItem } from "../src/lib/labels.js";
import { inverse } from "../src/lib/history.js";
import { LINE } from "../src/lib/sizes.js";
import { cableLayout, cablePath, shapeOf } from "../src/lib/geometry.js";

const dev = (key, left, top, name) => ({ key, cx: left + 48, base: top + 57, name, tile: { x0: left + 23, x1: left + 73, y0: top + 7, y1: top + 57 } });

test("the name sits under its tile at any zoom: where it always was at 100 %, lower as its 11 px grow in the drawing", () => {
  assert.equal(nameY(57, 1), 75);
  assert.ok(nameY(57, 0.3) - 10 / 0.3 >= 57, "its top is under the tile");
});

test("a name over its device clears the marks on the device's upper corners at every zoom (12-21: the console mark lay on WAN-1)", () => {
  const it = dev("n:1", 0, 0, "WAN-1");
  for (const k of [0.3, 0.5, NAMED]) assert.ok(nameBox(it, "above", k).y1 <= it.tile.y0 + 1 - 7.5, `zoom ${k}`);
});

test("devices 150 apart at 36 %: every name is drawn", () => {
  const items = Array.from({ length: 12 }, (_, i) => dev(`n:${i + 1}`, 120 + i * 150, 120, `R${i + 100}`));
  assert.equal(namesPlaced(items, 0.355).size, 12);
});

test("two names that would overlap: the first keeps its place, the other goes over its own device; the selected one comes first", () => {
  const items = [dev("n:1", 0, 0, "core-router-1"), dev("n:2", 60, 0, "core-router-2")];
  assert.deepEqual([...namesPlaced(items, 0.3)], [["n:1", "below"], ["n:2", "above"]]);
  assert.deepEqual([...namesPlaced(items, 0.3, ["n:2"])], [["n:2", "below"], ["n:1", "above"]]);
});

test("a name never lies on another device or another name; with no room on any side it is left out", () => {
  // n:2 sits right under n:1, where n:1's name goes at this zoom: the name is written over n:1
  const two = [dev("n:1", 0, 0, "R1"), dev("n:2", 0, 80, "R2")];
  assert.equal(namesPlaced(two, 0.3).get("n:1"), "above");
  // closed in on every side: no name, unless it is the one selected
  const tight = [dev("n:0", 0, 0, "middle-one"), ...[[0, 70], [0, -70], [70, 0], [-70, 0]].map(([x, y], i) => dev(`n:${i + 1}`, x, y, `R${i}`))];
  assert.ok(!namesPlaced(tight, 0.3).has("n:0"));
  assert.equal(namesPlaced(tight, 0.3, ["n:0"]).get("n:0"), "below");
});

test("500 items are placed in well under a frame's worth of a second", () => {
  const items = Array.from({ length: 500 }, (_, i) => dev(`n:${i}`, (i % 25) * 130, Math.floor(i / 25) * 110, `device-${i}`)), t = performance.now();
  namesPlaced(items, 0.3);
  assert.ok(performance.now() - t < 200, `${performance.now() - t} ms`);
});

test("no cable through a name (owner 12-20): the name goes to a side without one; with a cable on every side it stays where there is room", () => {
  const it = dev("n:1", 0, 0, "SW1"), c = { x: 48, y: 32 }, to = (x, y) => [c, { x, y }];
  assert.equal(namesPlaced([it], 1, [], [to(48, 400)]).get("n:1"), "above");
  assert.equal(namesPlaced([it], 1, [], [to(48, 400), to(48, -400)]).get("n:1"), "right");
  assert.equal(namesPlaced([it], 1, [], [to(48, 400), to(48, -400), to(400, 32)]).get("n:1"), "left");
  assert.equal(namesPlaced([it], 1, [], [to(48, 400), to(48, -400), to(400, 32), to(-400, 32)]).get("n:1"), "below");
  // a long cable between two other devices counts too
  assert.equal(namesPlaced([it], 1, [], [[{ x: -2000, y: 72 }, { x: 2000, y: 72 }]]).get("n:1"), "above");
});

test("the two port names of a short upright cable never lie on each other: one over the other, or side by side (seen 12-20)", async () => {
  const { planLabels, pillW } = await import("../src/lib/labels.js"), { cablePath } = await import("../src/lib/geometry.js");
  for (const [dx, dy] of [[0, 140], [0, 90], [20, 110], [140, 0], [100, 0], [70, 70]]) {
    const a = { x: 0, y: 0 }, b = { x: dx, y: dy };
    const { plan } = planLabels([{ id: 1, sig: "x", nodes: { a: 1, b: 2 }, names: { a: "e0/0", b: "e0/0" }, geo: () => cablePath(a, b) }], new Map());
    const p = plan.get("1:a"), q = plan.get("1:b");
    assert.ok(Math.abs(p.x - q.x) >= pillW("e0/0") - 2 || Math.abs(p.y - q.y) >= 16, JSON.stringify([dx, dy, p, q]));
  }
});

test("the place kept for a name holds the words under it, wider than a short name (review, 12-20)", () => {
  const it = dev("n:1", 0, 0, "R1"), words = "Failed: image missing";
  for (const at of ["below", "above", "right", "left"]) {
    const n = nameBox(it, at, NAMED), w = wordsBox(it, at, NAMED, words);
    assert.ok(w.x1 - w.x0 > 150 && w.x0 <= n.x0 + 1e-9 && w.x1 >= n.x1 - 1e-9 && Math.abs(w.y1 - w.y0 - (n.y1 - n.y0) - LINE) < 1e-9, at);
  }
  assert.equal(wordsBox(it, "right", NAMED, words).x0, nameBox(it, "right", NAMED).x0);
});

test("a name goes over a long cable before it goes among the port names of a short one (example labs, 12-20)", () => {
  const it = dev("n:1", 0, 0, "Core2"), m = { x: (it.tile.x0 + it.tile.x1) / 2, y: (it.tile.y0 + it.tile.y1) / 2 }, to = (x, y) => [m, { x: m.x + x, y: m.y + y }];
  assert.equal(namesPlaced([it], 11 / 15, [], [to(0, 110), to(0, -110), to(-110, 0), to(400, 0)]).get("n:1"), "right");
});

test("two short cables between the same two devices: their four port names lie apart", () => {
  for (const [dx, dy] of [[0, 109], [8, 105], [0, 125]]) {
    const at = (e) => (e.node === 1 ? { x: 0, y: 0 } : { x: dx, y: dy }), links = [1, 2].map((id) => ({ id, a: { node: 1, iface: id }, b: { node: 2, iface: id } }));
    const lay = cableLayout(links, at, () => ({}), "auto");
    const { plan } = planLabels(links.map((l) => ({ id: l.id, sig: "x", nodes: { a: 1, b: 2 }, names: { a: "e0/1", b: "e0/2" }, geo: () => cablePath(at(l.a), at(l.b), shapeOf({}, "auto"), 0, lay.get(l.id)) })), new Map());
    const all = [...plan.values()];
    assert.equal(all.length, 4);
    for (let i = 0; i < 4; i++) for (let j = 0; j < i; j++) assert.ok(Math.abs(all[i].x - all[j].x) >= all[i].hw + all[j].hw - 2 || Math.abs(all[i].y - all[j].y) >= 16, `${dx},${dy}: ${JSON.stringify([all[i], all[j]])}`);
  }
});

test("a name keeps off the author's notes when a side is free", () => {
  const it = dev("n:1", 0, 0, "Switch-1"), note = { x0: -40, x1: 140, y0: 60, y1: 80 };
  assert.equal(namesPlaced([it], 11 / 15, [], [], [note]).get("n:1"), "above");
  assert.equal(namesPlaced([it], 11 / 15, ["n:1"], [], [{ x0: -900, x1: 900, y0: -900, y1: 900 }]).get("n:1"), "below", "notes all round: where it always is");
});

test("three short level cables: six port names apart", () => {
  const at = (e) => (e.node === 1 ? { x: 0, y: 0 } : { x: 150, y: 0 }), links = [1, 2, 3].map((id) => ({ id, a: { node: 1, iface: id }, b: { node: 2, iface: id } })), lay = cableLayout(links, at, () => ({}), "auto");
  const all = [...planLabels(links.map((l) => ({ id: l.id, sig: "x", nodes: { a: 1, b: 2 }, names: { a: "e0/1", b: "e0/2" }, geo: () => cablePath(at(l.a), at(l.b), shapeOf({}, "auto"), 0, lay.get(l.id)) })), new Map()).plan.values()];
  assert.equal(all.length, 6);
  for (let i = 0; i < 6; i++) for (let j = 0; j < i; j++) assert.ok(Math.abs(all[i].x - all[j].x) >= all[i].hw + all[j].hw - 4 || Math.abs(all[i].y - all[j].y) >= 15, JSON.stringify([all[i], all[j]]));
});

test("a long cable's port name keeps off the names of a short one at the same device, both of them", () => {
  const P = { 1: [0, 0], 2: [8, -99], 3: [380, -340] }, at = (n) => ({ x: P[n][0], y: P[n][1] });
  const cab = (id, a, b, names) => ({ id, sig: "x", nodes: { a, b }, names, geo: () => cablePath(at(a), at(b), "straight") });
  const { plan } = planLabels([cab(1, 1, 3, { a: "e1/0", b: "e0/1" }), cab(2, 1, 2, { a: "e0/0", b: "e0/2" })], new Map()), p = plan.get("1:a");
  for (const q of [plan.get("2:a"), plan.get("2:b")]) assert.ok(Math.abs(p.x - q.x) >= p.hw + q.hw - 4 || Math.abs(p.y - q.y) >= 15, JSON.stringify([p, q]));
});

test("a note as large as a country costs nothing and names still keep off it", () => {
  const item = (key, x) => ({ key, cx: x, base: 64, name: "R1", tile: { x0: x - 28, x1: x + 28, y0: 0, y1: 56 } }), t0 = performance.now();
  const at = namesPlaced([item("n:1", 0)], 1, ["n:1"], [], [{ x0: -1e7, x1: 1e7, y0: 58, y1: 1e7 }]);
  assert.ok(performance.now() - t0 < 500);
  assert.equal(at.get("n:1"), "above");
});

test("a port name leaves the lab's written notes readable while its cable has another spot (owner, 12-20: one lay on \".10\")", () => {
  const a = { x: 0, y: 0 }, b = { x: 400, y: 0 }, cable = [{ id: 1, sig: "x", nodes: { a: 1, b: 2 }, names: { a: "Gi0/0" }, geo: () => cablePath(a, b) }];
  const hit = (p, n) => p.x + p.hw > n.x0 && p.x - p.hw < n.x1 && p.y + 9 > n.y0 && p.y - 9 < n.y1;
  const bare = planLabels(cable, new Map()), was = bare.plan.get("1:a"), note = { x0: was.x - 10, x1: was.x + 14, y0: 2, y1: 22 };
  assert.ok(hit(was, note));
  const now = planLabels(cable, new Map([["note:0", note]]), bare.memo).plan.get("1:a");        // the note was written after the cable was there
  assert.ok(!hit(now, note), JSON.stringify(now));
  // a note over the whole cable: the name stays on it, as before
  assert.deepEqual(planLabels(cable, new Map([["note:0", { x0: -50, x1: 450, y0: -30, y1: 30 }]])).plan.get("1:a"), was);
});

test("a port name never goes to the other device's half to spare a note (review, 12-20); cables no note touches are as without notes", () => {
  const cable = [{ id: 1, sig: "x", nodes: { a: 1, b: 2 }, names: { a: "Gi0/0" }, geo: () => cablePath({ x: 0, y: 0 }, { x: 400, y: 0 }) }];
  const p = planLabels(cable, new Map([["note:0", { x0: 40, x1: 250, y0: 0, y1: 16 }]])).plan.get("1:a");
  assert.ok(p.r <= 200 && p.side !== 0, JSON.stringify(p));
  const block = [1, { x0: 0, x1: 260, y0: -40, y1: 40 }], far = ["note:0", { x0: 0, x1: 50, y0: 300, y1: 320 }];
  assert.deepEqual(planLabels(cable, new Map([block, far])).plan, planLabels(cable, new Map([block])).plan);
});

test("a name dragged by hand (owner 12-24) stands where it was let go, at every zoom and side, and is shown before the placed ones", () => {
  assert.deepEqual(movedName("-30,42"), { x: -30, y: 42 });
  for (const bad of ["", "1,2,3", "a,b", "12345,0", undefined]) assert.equal(movedName(bad), null, String(bad));
  const it = { ...dev("n:1", 0, 0, "Firewall-1"), moved: { x: 100, y: -20 } };
  for (const side of ["below", "above", "right", "left"]) for (const k of [0.3, NAMED, 2])
    assert.deepEqual(nameSpot(it, side, k), { x: 148, y: 37, a: "middle" });
  const b = nameBox(it, "above", 1);
  assert.ok(b.x0 < 148 && b.x1 > 148 && b.y0 < 37 && b.y1 > 37);
  // a device lying right where the moved name was put: the name stays there all the same (it was put there by hand)
  const other = dev("n:2", 100, -60, "R2");
  assert.equal(namesPlaced([other, it], NAMED, ["n:2", "n:1"]).get("n:1"), "below");
  assert.deepEqual(deviceItem({ id: 1, name: "R", left: 0, top: 0, name_at: "5,6" }, { x0: 0, x1: 10, y0: 0, y1: 10 }).moved, { x: 5, y: 6 });
  const w = netItem({ id: 3, name: "LAN", left: 0, top: 0, name_at: "-40,25" });
  assert.deepEqual(w.moved, { x: -40, y: 25 }, "a network's name too");
  assert.deepEqual(nameSpot(w, "right", NAMED), { x: w.cx - 40, y: w.base + 25, a: "middle" });
});

test("Ctrl+Z after the first drag of a name puts it back where it was placed for it", () => {
  const lab = { nodes: { 1: { id: 1, name: "R" } }, networks: {} };
  assert.deepEqual(inverse(lab, { op: "set_node", id: 1, attrs: { name_at: "3,4" } }), { op: "set_node", id: 1, attrs: { name_at: "" } });
  lab.nodes[1].name_at = "3,4";
  assert.deepEqual(inverse(lab, { op: "set_node", id: 1, attrs: { name_at: "9,9" } }), { op: "set_node", id: 1, attrs: { name_at: "3,4" } });
  lab.networks = { 2: { id: 2, name: "LAN" } };
  assert.deepEqual(inverse(lab, { op: "set_network", id: 2, attrs: { name_at: "1,2" } }), { op: "set_network", id: 2, attrs: { name_at: "" } });
});
