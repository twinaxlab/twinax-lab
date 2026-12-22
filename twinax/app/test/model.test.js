import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { applyOp, applyEvent, initState, view, links, OPTIMISTIC, placedOf } from "../src/lib/model.js";

const SAMPLE = JSON.parse(readFileSync(new URL("./sample.json", import.meta.url)));
const lab = () => structuredClone(SAMPLE);

test("move changes position and does not touch the input", () => {
  const a = lab();
  const b = applyOp(a, { op: "move", node: 1, left: 10, top: 20 });
  assert.deepEqual([b.nodes["1"].left, b.nodes["1"].top], [10, 20]);
  assert.equal(a.nodes["1"].left, 220);
});

test("link uses the server's network id and hides the bridge", () => {
  let l = applyOp(lab(), { op: "detach", node: 1, iface: 0 });
  l = applyOp(l, { op: "detach", node: 2, iface: 0 });
  l = applyOp(l, { op: "link", network: 2, a: { node: 1, iface: 0, iface_name: "eth0" }, b: { node: 2, iface: 0, iface_name: "eth0" } });
  assert.equal(l.networks["2"].visibility, 0);
  assert.equal(l.nodes["1"].interfaces["0"].network_id, 2);
  l = applyOp(l, { op: "unlink", network: 2 });
  assert.equal(l.networks["2"], undefined);
  assert.equal(l.nodes["1"].interfaces["0"], undefined);
});

test("delete_node frees its hidden link but keeps visible networks", () => {
  let l = applyOp(lab(), { op: "detach", node: 1, iface: 0 });
  l = applyOp(l, { op: "detach", node: 2, iface: 0 });
  l = applyOp(l, { op: "link", network: 5, a: { node: 1, iface: 0 }, b: { node: 2, iface: 0 } });
  l = applyOp(l, { op: "delete_node", id: 1 });
  assert.equal(l.nodes["1"], undefined);
  assert.equal(l.networks["5"], undefined);
  assert.equal(l.nodes["2"].interfaces["0"], undefined);
  assert.ok(l.networks["1"]);
});

test("unknown node throws", () => {
  assert.throws(() => applyOp(lab(), { op: "move", node: 99, left: 1, top: 1 }));
});

test("optimistic edit, then the server's event and ack", () => {
  let s = initState({ version: 4, lab: lab(), running: [1] });
  s = applyEvent(s, { type: "local", cid: "c1", op: { op: "move", node: 1, left: 5, top: 5 } });
  assert.equal(view(s).nodes["1"].left, 5);
  s = applyEvent(s, { type: "event", v: 5, op: { op: "move", node: 1, left: 5, top: 5 }, by: "admin" });
  s = applyEvent(s, { type: "ack", cid: "c1", v: 5 });
  assert.equal(s.pending.length, 0);
  assert.equal(view(s).nodes["1"].left, 5);
  assert.equal(s.v, 5);
});

test("optimistic rollback on error", () => {
  let s = initState({ version: 1, lab: lab(), running: [] });
  s = applyEvent(s, { type: "local", cid: "c2", op: { op: "move", node: 1, left: 7, top: 7 } });
  s = applyEvent(s, { type: "error", cid: "c2", code: 409, message: "nope" });
  assert.equal(view(s).nodes["1"].left, 220);
  assert.equal(s.lastError.message, "nope");
});

test("state events track running and busy nodes", () => {
  let s = initState({ version: 1, lab: lab(), running: [] });
  s = applyEvent(s, { type: "event", v: 2, op: { op: "state", nodes: [1, 2], state: "starting" } });
  assert.ok(s.busy.has(1) && s.busy.has(2));
  s = applyEvent(s, { type: "event", v: 3, op: { op: "state", node: 1, state: "running" } });
  assert.ok(s.running.has(1) && !s.busy.has(1));
  s = applyEvent(s, { type: "event", v: 4, op: { op: "state", node: 1, state: "stopped" } });
  assert.ok(!s.running.has(1));
});

test("only position and property edits are optimistic", () => {
  assert.ok(OPTIMISTIC.has("move") && OPTIMISTIC.has("set_node") && !OPTIMISTIC.has("link") && !OPTIMISTIC.has("add_node"));
});

test("links: node to network, and node to node over a hidden bridge", () => {
  let l = lab();
  const ls = links(l);
  assert.deepEqual(ls.map((x) => [x.a.node, x.a.iface, x.b.network ?? x.b.node]).sort(), [[1, 0, 1], [2, 0, 1], [3, 1, 1]]);
  l = applyOp(l, { op: "detach", node: 1, iface: 0 });
  l = applyOp(l, { op: "detach", node: 2, iface: 0 });
  l = applyOp(l, { op: "link", network: 9, a: { node: 1, iface: 0 }, b: { node: 2, iface: 0 } });
  const p2p = links(l).find((x) => x.network === 9);
  assert.equal(p2p.hidden, true);
  assert.deepEqual([p2p.a.node, p2p.b.node], [1, 2]);
});

test("a device on a machine that does not answer is unavailable (not running, not failed) until started again", () => {
  let s = initState({ version: 1, lab: lab(), running: [1], unavailable: { 3: "offline" } });
  assert.equal(s.unavailable[3], "offline");
  s = applyEvent(s, { type: "event", v: 2, op: { op: "state", node: 1, state: "unavailable", reason: "silent for 40 s" } });
  assert.equal(s.running.has(1), false);
  assert.equal(s.failed.has(1), false);
  assert.equal(s.unavailable[1], "silent for 40 s");
  s = applyEvent(s, { type: "event", v: 3, op: { op: "state", node: 1, state: "starting" } });
  assert.equal(s.unavailable[1], undefined);
  assert.equal(s.unavailable[3], "offline");
});


// ---- the engine API's states (step 4): snapshot `engine` + `now` on state events
import { stateOf, stateCounts, STATES } from "../src/lib/model.js";

const ENGINE = { settled: true, machines: [{ id: "master", name: "twinax" }], links: [{ id: "l1-0", state: "up" }],
  nodes: [{ id: 1, state: { name: "ready", since: 100, readiness: "ready" } }, { id: 2, state: { name: "stopped", since: 50, reason: "stopped on its own", readiness: "unknown" } }] };
const SNAP = { type: "snapshot", version: 3, lab: { name: "t", id: "x", nodes: { 1: { id: 1 }, 2: { id: 2 } }, networks: {}, texts: {} }, running: [1], engine: ENGINE };

test("a snapshot with engine objects gives every node one of the six states", () => {
  const s = initState(SNAP);
  assert.deepEqual(stateOf(s, 1), { name: "ready", since: 100, readiness: "ready" });
  assert.equal(stateOf(s, 2).reason, "stopped on its own");
  assert.equal(s.engine.links["l1-0"].state, "up");
  assert.equal(s.engine.machines[0].name, "twinax");
  assert.deepEqual(stateCounts(s), { never_built: 0, stopped: 1, queued: 0, started: 0, ready: 1, unreachable: 0 });
  assert.equal(STATES.length, 6);
});

test("a state event's `now` moves the node's state and clears an old reason", () => {
  let s = initState(SNAP);
  s = applyEvent(s, { type: "event", v: 4, op: { op: "state", nodes: [2], state: "starting", now: { name: "queued", since: 200 } } });
  assert.deepEqual([stateOf(s, 2).name, stateOf(s, 2).since, stateOf(s, 2).reason], ["queued", 200, undefined]);
  s = applyEvent(s, { type: "event", v: 5, op: { op: "state", node: 2, state: "running", action: "start", now: { name: "started", since: 203 } } });
  assert.equal(stateOf(s, 2).name, "started");
  s = applyEvent(s, { type: "event", v: 6, op: { op: "state", node: 2, state: "stopped", action: "crashed", now: { name: "stopped", since: 300, reason: "stopped on its own" } } });
  assert.deepEqual([stateOf(s, 2).name, stateOf(s, 2).reason], ["stopped", "stopped on its own"]);
  assert.equal(stateOf(s, 1).name, "ready");               // untouched
});

test("an older server (no engine objects) still gives a state from what the events said", () => {
  let s = initState({ type: "snapshot", version: 1, lab: SNAP.lab, running: [1], unavailable: { 2: "member-mac does not answer" } });
  assert.equal(stateOf(s, 1).name, "started");
  assert.deepEqual([stateOf(s, 2).name, stateOf(s, 2).reason], ["unreachable", "member-mac does not answer"]);
  s = applyEvent(s, { type: "event", v: 2, op: { op: "state", node: 1, state: "stopped", action: "stop" } });
  assert.equal(stateOf(s, 1).name, "stopped");
});


test("the device popup is filled from the lab's own objects: where, pins, sync time, a machine that does not answer", () => {
  const engine = { nodes: {
    1: { id: 1, machine: { id: "master", name: "twinax", pinned: false }, state: { name: "stopped" } },
    2: { id: 2, machine: { id: "m1", name: "mac", pinned: true }, state: { name: "started" }, disk: { synced_at: 1700 } },
    3: { id: 3, machine: { id: "m1", name: "mac", pinned: false }, state: { name: "unreachable", reason: "mac is unreachable" }, disk: { synced_at: 1600 } },
    4: { id: 4, machine: { id: "master", name: "twinax", pinned: true }, state: { name: "stopped" } } } };
  const placement = { 2: { id: "m1", name: "mac", pinned: true }, 3: { id: "m1", name: "mac", pinned: false } };
  const p = placedOf({ engine, placement, states: {} });
  assert.deepEqual(p.where, { 1: "master", 2: "m1", 3: "m1", 4: "master" });
  assert.deepEqual(p.pins, { 2: "m1", 4: "master" });
  assert.deepEqual(p.synced, { 2: 1700, 3: 1600 });
  assert.deepEqual(p.moves, { 3: { from_id: "m1", from: "mac", reason: "mac is unreachable", synced: true, as_of: 1600 } });
  // announced since the snapshot: 1 pinned to this machine, 2 moved back here and unpinned
  let s = { engine, placement, states: {}, running: new Set(), busy: new Set(), failed: new Set(), failWhy: {}, by: {} };
  s = applyEvent(s, { type: "event", v: 1, op: { op: "placement", nodes: { 1: null, 2: null }, pins: { 1: "master", 2: null } } });
  const q = placedOf(s);
  assert.deepEqual([q.pins[1], q.pins[2], q.where[2]], ["master", undefined, "master"]);
});

test("a move copies only what it moves (the canvas then redraws one device, not the lab)", () => {
  const lab = { nodes: { 1: { id: 1, left: 0, top: 0, interfaces: {} }, 2: { id: 2, left: 5, top: 5, interfaces: {} } },
                networks: { 9: { id: 9, left: 1, top: 1 } }, texts: {} };
  const next = applyOp(lab, { op: "move", node: 1, left: 10.4, top: 20.6 });
  assert.deepEqual([next.nodes[1].left, next.nodes[1].top], [10, 21]);
  assert.equal(next.nodes[2], lab.nodes[2], "an unmoved device is the same object");
  assert.equal(next.networks[9], lab.networks[9]);
  assert.equal(lab.nodes[1].left, 0, "the lab it came from is unchanged");
  const many = applyOp(lab, { op: "move_many", items: [{ kind: "network", id: 9, left: 3, top: 4 }] });
  assert.deepEqual([many.networks[9].left, many.networks[9].top], [3, 4]);
  assert.equal(many.nodes[1], lab.nodes[1]);
  assert.throws(() => applyOp(lab, { op: "move", node: 7, left: 1, top: 1 }), /no node 7/);
});
