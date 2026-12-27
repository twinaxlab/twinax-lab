import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { connect } from "../src/lib/live.js";
import { view } from "../src/lib/model.js";

const SAMPLE = JSON.parse(readFileSync(new URL("./sample.json", import.meta.url)));

class FakeWS {
  static all = [];
  constructor(url) { this.url = url; this.sent = []; this.readyState = 0; FakeWS.all.push(this); }
  open() { this.readyState = 1; this.onopen?.(); this.msg({ type: "hello" }); }     // the server's first word, always
  msg(o) { this.onmessage?.({ data: JSON.stringify(o) }); }
  drop() { this.readyState = 3; this.onclose?.(); }
  send(d) { this.sent.push(JSON.parse(d)); }
  close() { this.drop(); }
}

const tick = (ms = 0) => new Promise((r) => setTimeout(r, ms));

function client(extra = {}) {
  FakeWS.all = [];
  const states = [];
  const c = connect("/evp-test.yaml", { onState: (s) => states.push(s), ...extra },
    { WebSocketImpl: FakeWS, location: { protocol: "http:", host: "h" }, backoff: () => 5,
      fetchSnapshot: async () => ({ version: 9, lab: structuredClone(SAMPLE), running: [] }) });
  return { c, states, ws: () => FakeWS.all.at(-1) };
}

test("connects to the lab with v=-1 and takes the snapshot", async () => {
  const { states, ws } = client();
  assert.match(ws().url, /^ws:\/\/h\/api\/twinax\/ws\?lab=%2Fevp-test.yaml&v=-1$/);
  ws().open();
  ws().msg({ type: "hello", me: "admin" });
  ws().msg({ type: "snapshot", version: 3, lab: structuredClone(SAMPLE), running: [1] });
  const s = states.at(-1);
  assert.equal(s.v, 3);
  assert.ok(s.running.has(1));
});

test("send applies optimistically and sends op with a cid", async () => {
  const { c, states, ws } = client();
  ws().open();
  ws().msg({ type: "snapshot", version: 3, lab: structuredClone(SAMPLE), running: [] });
  const cid = c.send({ op: "move", node: 1, left: 1, top: 2 });
  assert.equal(view(states.at(-1)).nodes["1"].left, 1);
  assert.deepEqual(ws().sent.at(-1), { type: "op", op: { op: "move", node: 1, left: 1, top: 2 }, cid });
});

test("test_reconnect_resync: after a drop it reconnects with its last version", async () => {
  const { states, ws } = client();
  ws().open();
  ws().msg({ type: "snapshot", version: 3, lab: structuredClone(SAMPLE), running: [] });
  ws().drop();
  await tick(20);
  assert.match(ws().url, /v=3$/);
  ws().open();
  ws().msg({ type: "event", v: 4, op: { op: "move", node: 2, left: 4, top: 4 } });
  ws().msg({ type: "event", v: 5, op: { op: "move", node: 2, left: 5, top: 5 } });
  assert.equal(states.at(-1).v, 5);
  assert.equal(view(states.at(-1)).nodes["2"].left, 5);
});

test("ops sent while disconnected are queued and sent on reconnect", async () => {
  const { c, ws } = client();
  ws().open();
  ws().msg({ type: "snapshot", version: 3, lab: structuredClone(SAMPLE), running: [] });
  ws().drop();
  c.send({ op: "move", node: 1, left: 9, top: 9 });
  await tick(20);
  ws().open();
  assert.equal(ws().sent.at(-1).op.left, 9);
});

test("C1-N3, C2-N5: an edit whose connection drops before its answer is told lost; an answered or queued one is not", async () => {
  const lost = [];
  const { c, ws } = client({ onLost: (cids) => lost.push(...cids) });
  ws().open();
  ws().msg({ type: "snapshot", version: 3, lab: structuredClone(SAMPLE), running: [] });
  const op = { op: "set_meta", attrs: { author: "me" } };
  const taken = c.send(op), refused = c.send(op), cut = c.send(op);
  ws().msg({ type: "ack", cid: taken, v: 4 });
  ws().msg({ type: "error", cid: refused, code: 400, message: "no" });
  ws().drop();
  assert.deepEqual(lost, [cut]);
  const queued = c.send(op);
  await tick(20);
  ws().open();                                   // sent now, and answered: never lost
  ws().msg({ type: "ack", cid: queued, v: 5 });
  ws().drop();
  assert.deepEqual(lost, [cut]);
  const never = c.send(op);
  c.close();                                     // the lab is closed with an edit still queued
  assert.deepEqual(lost, [cut, never]);
});

test("row 71: a channel gone silent is given up and opened again; a slow edit or a first snapshot gets longer; offline does it at once", async () => {
  let now = 1000, off = null;
  const ups = [];
  FakeWS.all = [];
  const c = connect("/a.yaml", { onConnection: (u) => ups.push(u) }, { WebSocketImpl: FakeWS, location: { protocol: "http:", host: "h" }, backoff: () => 1,
    fetchSnapshot: async () => ({ version: 9, lab: structuredClone(SAMPLE), running: [] }), now: () => now, beat: 1,
    page: { addEventListener: (k, f) => (off = f), removeEventListener: () => (off = null) } });
  const ws = () => FakeWS.all.at(-1), later = async (s) => { now += s * 1000; await tick(8); };
  const snap = () => ws().msg({ type: "snapshot", version: 3, lab: structuredClone(SAMPLE), running: [] });
  ws().open(); snap();
  await later(11);
  assert.deepEqual(ws().sent.at(-1), { type: "ping" });
  ws().msg({ type: "pong" });
  await later(9);
  assert.equal(FakeWS.all.length, 1, "it answered: kept");
  await later(2);                                          // a ping leaves, nothing comes back
  await later(7);
  assert.equal(FakeWS.all.length, 1, "7 s of silence: still waited for");
  await later(2);
  assert.equal(FakeWS.all.length, 2, "given up and opened again");
  assert.deepEqual(ups, [true, false]);
  ws().open();
  await later(11);
  c.send({ op: "move", node: 1, left: 1, top: 2 });        // the server works on it and answers nothing meanwhile
  await later(20);
  assert.equal(FakeWS.all.length, 2, "an edit still being worked on does not count as silence");
  await later(11);
  assert.equal(FakeWS.all.length, 3);
  ws().open(); snap();
  off();
  assert.equal(ups.at(-1), false, "the browser says it is offline: said at once");
  await tick(8);
  assert.equal(FakeWS.all.length, 4);
  c.close();
  assert.equal(off, null);
});

test("reload fetches a fresh snapshot", async () => {
  const { states, ws } = client();
  ws().open();
  ws().msg({ type: "snapshot", version: 3, lab: structuredClone(SAMPLE), running: [] });
  ws().msg({ type: "reload", v: 7 });
  await tick(5);
  assert.equal(states.at(-1).v, 9);
});

test("presence is reported", async () => {
  let seen = null;
  const { ws } = client({ onPresence: (u) => (seen = u) });
  ws().open();
  ws().msg({ type: "presence", users: ["admin", "moh"] });
  assert.deepEqual(seen, ["admin", "moh"]);
});

test("a live drag is a relay: sent as a drag frame, not applied, and others' drags reach onRemoteDrag", async () => {
  const got = [];
  const { c, states, ws } = client({ onRemoteDrag: (m) => got.push(m) });
  ws().open();
  ws().msg({ type: "snapshot", version: 3, lab: structuredClone(SAMPLE), running: [] });
  const before = states.length, left = view(states.at(-1)).nodes["1"].left;
  c.drag([{ kind: "node", id: 1, left: 900, top: 900 }]);
  assert.deepEqual(ws().sent.at(-1), { type: "drag", items: [{ kind: "node", id: 1, left: 900, top: 900 }] });
  assert.equal(states.length, before, "no new state: the lab is not redrawn for a live step");
  assert.equal(view(states.at(-1)).nodes["1"].left, left);
  ws().msg({ type: "drag", client: 7, items: [{ kind: "network", id: 1, left: 3, top: 4 }] });
  assert.equal(got.length, 1);
  assert.equal(got[0].client, 7);
});

// a client whose snapshot fetches are counted
function counted() {
  FakeWS.all = [];
  const states = [], n = { fetched: 0 };
  const c = connect("/evp-test.yaml", { onState: (s) => states.push(s) },
    { WebSocketImpl: FakeWS, location: { protocol: "http:", host: "h" }, backoff: () => 5,
      fetchSnapshot: async () => { n.fetched++; return { version: 9, lab: structuredClone(SAMPLE), running: [] }; } });
  return { c, states, n, ws: () => FakeWS.all.at(-1) };
}

test("app 3: a move whose connection dropped before its answer is no longer drawn, and a fresh snapshot is asked for once back", async () => {
  const { c, states, n, ws } = counted();
  ws().open();
  ws().msg({ type: "snapshot", version: 3, lab: structuredClone(SAMPLE), running: [] });
  const was = view(states.at(-1)).nodes["1"].left;
  c.send({ op: "move", node: 1, left: was + 600, top: 5 });
  assert.equal(view(states.at(-1)).nodes["1"].left, was + 600);           // drawn at once
  ws().drop();                                                            // no answer will ever come
  assert.equal(states.at(-1).pending.length, 0, "the lost move is not kept for good");
  assert.equal(view(states.at(-1)).nodes["1"].left, was, "the device is drawn where the server has it");
  await tick(20);
  ws().open();
  await tick(5);
  assert.equal(n.fetched, 1, "a fresh snapshot is asked for once the channel is back");
  c.close();
});

test("app 4: a hello of another run of the service (its count started again) makes the page ask for the whole lab; the same run does not", async () => {
  const { c, n, ws } = counted();
  ws().open();
  ws().msg({ type: "hello", me: "a", boot: "run1" });
  ws().msg({ type: "snapshot", version: 5, lab: structuredClone(SAMPLE), running: [] });
  await tick(5);
  assert.equal(n.fetched, 0, "the first hello is not a restart");
  ws().drop();
  await tick(20);
  ws().open();
  ws().msg({ type: "hello", me: "a", boot: "run1" });
  await tick(5);
  assert.equal(n.fetched, 0, "the same run: the events since the last count are enough");
  ws().drop();
  await tick(20);
  ws().open();
  ws().msg({ type: "hello", me: "a", boot: "run2" });
  await tick(5);
  assert.equal(n.fetched, 1, "another run: its count is not ours");
  c.close();
});

test("final list 39: the page names the run its count belongs to when it comes back, so the server never hands it another run's events", async () => {
  const { c, ws } = counted();
  ws().open();
  ws().msg({ type: "hello", me: "a", boot: "r 1" });
  ws().msg({ type: "snapshot", version: 5, lab: structuredClone(SAMPLE), running: [] });
  ws().drop();
  await tick(20);
  assert.match(ws().url, /&v=5&run=r%201$/);
  c.close();
  const first = counted();                                                   // nothing held yet: nothing to name
  first.ws().open();
  first.ws().msg({ type: "hello", me: "a", boot: "r1" });
  first.ws().drop();
  await tick(20);
  assert.match(first.ws().url, /&v=-1$/);
  first.c.close();
});

test("app 4: a server that sends no run id (an older one) never makes the page ask again", async () => {
  const { c, n, ws } = counted();
  ws().open();
  ws().msg({ type: "hello", me: "a" });
  ws().drop();
  await tick(20);
  ws().open();
  ws().msg({ type: "hello", me: "a" });
  await tick(5);
  assert.equal(n.fetched, 0);
  c.close();
});

test("app 3: an edit still queued (never sent) stays drawn through a drop, and no snapshot is asked for", async () => {
  const { c, states, n, ws } = counted();
  ws().open();
  ws().msg({ type: "snapshot", version: 3, lab: structuredClone(SAMPLE), running: [] });
  ws().drop();
  c.send({ op: "move", node: 1, left: 777, top: 5 });                     // queued while offline
  assert.equal(states.at(-1).pending.length, 1);
  await tick(20);
  ws().open();
  await tick(5);
  assert.equal(n.fetched, 0);
  assert.equal(states.at(-1).pending.length, 1);                           // sent now, waiting for its answer
  c.close();
});

// a client whose snapshots are answered by hand, in the order the test wants
function byHand() {
  FakeWS.all = [];
  const states = [], asked = [], errors = [];
  const c = connect("/a.yaml", { onState: (s) => states.push(s), onError: (e) => errors.push(e) }, { WebSocketImpl: FakeWS, location: { protocol: "http:", host: "h" }, backoff: () => 1,
    fetchSnapshot: () => new Promise((ok, no) => asked.push({ ok, no })) });
  const ws = () => FakeWS.all.at(-1), snap = (version, ids) => ({ version, running: [], lab: { nodes: Object.fromEntries(ids.map((id) => [id, { id, name: `R${id}`, left: 0, top: 0, interfaces: {} }])), networks: {}, texts: {} } });
  ws().open(); ws().msg({ type: "hello", boot: "a" }); ws().msg({ type: "snapshot", ...snap(1, [1]) });
  return { c, states, asked, errors, ws, snap, last: () => states.at(-1) };
}

test("what the channel says while the lab is fetched again stays (final audit C-02)", async () => {
  const { c, asked, ws, snap, last } = byHand();
  ws().msg({ type: "event", v: 2, op: { op: "add_node", ids: [2] } }); ws().msg({ type: "reload", v: 3 });
  ws().msg({ type: "event", v: 4, op: { op: "move", node: 1, left: 500, top: 0 } });
  ws().msg({ type: "event", v: 5, op: { op: "state", node: 1, state: "running" } });
  asked.shift().ok(snap(3, [1, 2])); await tick(5);
  assert.equal(last().base.nodes[1].left, 500); assert.deepEqual([...last().running], [1]); assert.equal(last().v, 5);
  assert.deepEqual(Object.keys(last().base.nodes), ["1", "2"]);
  c.close();
});

test("of two fetches only the newest lands, whichever answers last; an old one never undoes a restart's", async () => {
  const { c, asked, ws, snap, last } = byHand();
  ws().msg({ type: "reload", v: 7 }); ws().msg({ type: "reload", v: 9 });
  const [a, b] = asked.splice(0);
  b.ok(snap(9, [1, 2, 3, 4])); await tick(5); a.ok(snap(7, [1, 2, 3])); await tick(5);
  assert.equal(Object.keys(last().base.nodes).length, 4);
  ws().msg({ type: "reload", v: 10 }); ws().msg({ type: "event", v: 11, op: { op: "move", node: 1, left: 9, top: 0 } });
  ws().msg({ type: "hello", boot: "b" });                       // the server restarted: its count began again
  asked.at(-1).ok(snap(1, [1])); await tick(5);
  assert.equal(last().v, 1); assert.equal(last().base.nodes[1].left, 0);
  c.close();
});

test("a fetch that fails is made again when the channel opens next", async () => {
  const { c, asked, errors, ws, snap, last } = byHand();
  ws().msg({ type: "reload", v: 3 }); asked.shift().no(new Error("no")); await tick(5);
  assert.equal(errors.length, 1);
  ws().onclose(); await tick(10); ws().open();
  assert.equal(asked.length, 1); asked.shift().ok(snap(3, [1, 2])); await tick(5);
  assert.equal(Object.keys(last().base.nodes).length, 2);
  c.close();
});

test("a fetch that fails is made again by itself while the channel stays open, and said once (final audit C-05)", async () => {
  const { c, asked, errors, ws, snap, last } = byHand();
  ws().msg({ type: "reload", v: 3 });
  asked.shift().no(new Error("no")); await tick(10); asked.shift().no(new Error("no")); await tick(10);
  asked.shift().ok(snap(3, [1, 2])); await tick(10);
  assert.equal(Object.keys(last().base.nodes).length, 2);
  assert.equal(errors.length, 1); assert.equal(asked.length, 0);
  ws().msg({ type: "reload", v: 4 }); asked.shift().no(Object.assign(new Error("gone"), { code: 404 })); await tick(10);
  assert.equal(asked.length, 0);                                // the lab is gone: not asked for ever
  c.close();
});

test("a lab that was moved or deleted is left for good: its page is told once and never dials again (Duet A-311)", async () => {
  let gone = 0;
  const { ws } = client({ onGone: () => gone++ });
  ws().open();
  ws().msg({ type: "hello", me: "admin" });
  ws().msg({ type: "gone" });
  await tick(30);
  assert.equal(gone, 1);
  assert.equal(FakeWS.all.length, 1);
});
