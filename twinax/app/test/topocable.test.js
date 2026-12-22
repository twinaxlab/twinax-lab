import { test } from "node:test";
import assert from "node:assert/strict";
import { cable, settle, pairKey, forget, held } from "../src/lib/topocable.js";

// A lab whose data does not arrive by itself (the test moves it) and a server that counts the link operations it gets.
function world({ answer = "ok", wait = 0 } = {}) {
  const links = [], lab = { nodes: { 1: { interfaces: {} }, 2: { interfaces: {} } } };
  let next = 0, port = 0;
  const w = { links, lab, made: new Map(), answer };
  w.freePort = async () => port++;
  w.post = async (op) => {
    links.push(op);
    if (wait) await new Promise((r) => setTimeout(r, wait));
    if (w.answer === "none") { const e = new Error("no answer"); e.code = 0; throw e; }
    if (w.answer === "refuse") { const e = new Error("port in use"); e.code = 409; throw e; }
    return { v: 1, op: { ...op, network: 10 + next++ } };
  };
  w.go = (used = new Set()) => cable({ a: 1, b: 2, lab: w.lab, made: w.made, used, freePort: w.freePort, post: w.post });
  return w;
}

test("F73: the cable is confirmed by the operation's answer, with the lab's data never arriving", async () => {
  const w = world();
  const r = await w.go();
  assert.equal(r.net, 10);
  assert.equal(r.op.op, "link");                                // goes to the Undo history
  assert.equal(w.links.length, 1);
});

test("F73: drawing the same cable again reuses the one just made, never a second link", async () => {
  const w = world();
  await w.go();
  assert.deepEqual(await cable({ a: 2, b: 1, lab: w.lab, made: w.made, used: new Set(), freePort: w.freePort, post: w.post }), { net: 10, reused: true });
  assert.equal(w.links.length, 1);
  const second = await w.go(new Set([10]));                     // once it is on the diagram, a new cable is a real second one
  assert.equal(second.net, 11);
  assert.deepEqual([w.links[1].a.iface, w.links[1].b.iface], [2, 3]);
});

test("audit 12-02: a lost answer is never sent again; the lab's view decides, and the found cable goes to Undo", async () => {
  const w = world({ answer: "none" });
  assert.ok((await w.go()).pending);
  w.answer = "ok";                                              // the connection is back
  assert.ok((await w.go()).pending, "still uncertain: wait for the lab");
  assert.equal(w.links.length, 1, "the uncertain create was sent again");
  w.lab.nodes[1].interfaces[0] = { network_id: 7 };             // the lab shows the first cable
  const r = await w.go();
  assert.deepEqual([r.net, r.reused, r.op], [7, true, { op: "link", a: { node: 1, iface: 0 }, b: { node: 2, iface: 1 }, network: 7 }]);
  assert.equal(w.links.length, 1);
});

test("audit 12-02: two Finish at once for the same pair send one link operation", async () => {
  const w = world({ wait: 20 });
  const [x, y] = await Promise.all([w.go(), w.go()]);
  assert.equal(w.links.length, 1);
  assert.deepEqual([x.net, y.net, y.reused], [10, 10, true]);
});

test("audit 12-02: the lab's update may come before the waiting line is drawn; settle attaches it either way and records it once", async () => {
  const w = world({ answer: "none" });
  await w.go();
  w.lab.nodes[1].interfaces[0] = { network_id: 7 };             // the lab update arrives first
  let lines = [{ points: [[1, 1], [2, 2]], pend: pairKey(1, 2) }];   // then the waiting line is inserted
  const s = settle(lines, w.made, w.lab);
  assert.deepEqual(s.lines, [{ points: [[1, 1], [2, 2]], net: 7 }]);
  assert.deepEqual(s.recovered, [{ op: "link", a: { node: 1, iface: 0 }, b: { node: 2, iface: 1 }, network: 7 }]);
  assert.deepEqual(settle(s.lines, w.made, w.lab).recovered, []);   // never twice
  lines = [{ points: [], pend: pairKey(1, 2) }];
  assert.equal(settle(lines, new Map(), w.lab).lines, lines);   // nothing known: unchanged
});

test("audit 12-02: removing a waiting line keeps its ports out of use, so a new cable never lands on them", async () => {
  const w = world({ answer: "none" });
  await w.go();
  assert.ok(held(w.made, 1, 0) && held(w.made, 2, 1));
  forget(w.made, pairKey(1, 2));
  assert.ok(held(w.made, 1, 0) && held(w.made, 2, 1) && !held(w.made, 1, 5));
});

test("F73: a refusal makes nothing and leaves nothing to reuse", async () => {
  const w = world({ answer: "refuse" });
  await assert.rejects(w.go(), /port in use/);
  assert.equal(w.made.size, 0);
});
