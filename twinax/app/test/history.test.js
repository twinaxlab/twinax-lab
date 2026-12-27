import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { create, inverse } from "../src/lib/history.js";
import { applyOp } from "../src/lib/model.js";

const SAMPLE = JSON.parse(readFileSync(new URL("./sample.json", import.meta.url)));
const lab = () => structuredClone(SAMPLE);

test("inverse of move puts the node back", () => {
  const l = lab();
  const inv = inverse(l, { op: "move", node: 1, left: 5, top: 6 });
  assert.deepEqual(inv, { op: "move", node: 1, left: 220, top: 300 });
});

test("inverse of move_many restores every item", () => {
  const inv = inverse(lab(), { op: "move_many", items: [{ kind: "node", id: 2, left: 1, top: 1 }, { kind: "network", id: 1, left: 2, top: 2 }] });
  assert.deepEqual(inv.items, [{ kind: "node", id: 2, left: 620, top: 300 }, { kind: "network", id: 1, left: 430, top: 320 }]);
});

test("inverse of set_node restores old values", () => {
  const inv = inverse(lab(), { op: "set_node", id: 3, attrs: { name: "X", ram: 2048 } });
  assert.deepEqual(inv, { op: "set_node", id: 3, attrs: { name: "FW1", ram: "1024" } });
});

test("inverse of detach re-attaches to the same network", () => {
  const inv = inverse(lab(), { op: "detach", node: 1, iface: 0 });
  assert.deepEqual(inv, { op: "attach", node: 1, iface: 0, iface_name: "eth0", network: 1 });
});

test("inverse of attach detaches a free interface, or re-attaches the old network", () => {
  assert.deepEqual(inverse(lab(), { op: "attach", node: 3, iface: 2, network: 1 }), { op: "detach", node: 3, iface: 2 });
  let l = applyOp(lab(), { op: "add_network", id: 7, name: "W" });
  assert.deepEqual(inverse(l, { op: "attach", node: 1, iface: 0, network: 7 }), { op: "attach", node: 1, iface: 0, iface_name: "eth0", network: 1 });
});

test("inverse of link (with the server's network id) is unlink; of unlink is link", () => {
  assert.deepEqual(inverse(lab(), { op: "link", network: 4, a: { node: 1, iface: 0 }, b: { node: 2, iface: 0 } }), { op: "unlink", network: 4 });
  let l = applyOp(lab(), { op: "detach", node: 1, iface: 0 });
  l = applyOp(l, { op: "detach", node: 2, iface: 0 });
  l = applyOp(l, { op: "link", network: 4, a: { node: 1, iface: 0, iface_name: "eth0" }, b: { node: 2, iface: 0, iface_name: "eth0" } });
  // review 2026-12-02: the cable comes back under its own network id (its style is keyed by it), as one undo step
  const inv = inverse(l, { op: "unlink", network: 4 });
  assert.deepEqual(inv[0], { op: "add_network", id: 4, type: "bridge", name: l.networks["4"].name, left: l.networks["4"].left, top: l.networks["4"].top, visibility: 0, icon: "lan.png" });
  assert.deepEqual(inv.slice(1), [{ op: "attach", node: 1, iface: 0, iface_name: "eth0", network: 4 }, { op: "attach", node: 2, iface: 0, iface_name: "eth0", network: 4 }]);
});

test("deleting a node cannot be undone (its disk and config are gone)", () => {
  assert.equal(inverse(lab(), { op: "delete_node", id: 1 }), null);
});

test("undo and redo walk the stack", () => {
  const h = create();
  h.push({ op: "move", node: 1, left: 1, top: 1 }, { op: "move", node: 1, left: 0, top: 0 });
  h.push({ op: "move", node: 1, left: 2, top: 2 }, { op: "move", node: 1, left: 1, top: 1 });
  assert.deepEqual(h.undo(), { op: "move", node: 1, left: 1, top: 1 });
  assert.deepEqual(h.undo(), { op: "move", node: 1, left: 0, top: 0 });
  assert.equal(h.undo(), null);
  assert.deepEqual(h.redo(), { op: "move", node: 1, left: 1, top: 1 });
  h.push({ op: "move", node: 2, left: 9, top: 9 }, { op: "move", node: 2, left: 8, top: 8 });
  assert.equal(h.redo(), null);
});

test("history keeps the last 100 steps", () => {
  const h = create();
  for (let i = 0; i < 150; i++) h.push({ op: "move", node: 1, left: i, top: 0 }, { op: "move", node: 1, left: i - 1, top: 0 });
  let n = 0;
  while (h.undo()) n++;
  assert.equal(n, 100);
});

test("peek names the next undo and redo without changing anything (D2)", async () => {
  const { stepLabel } = await import("../src/lib/history.js");
  const h = create();
  assert.deepEqual(h.peek(), { undo: null, redo: null });
  h.push({ op: "move", node: 1, left: 5, top: 6 }, { op: "move", node: 1, left: 0, top: 0 });
  h.push({ op: "link", network: 3 }, { op: "unlink", network: 3 });
  assert.deepEqual(h.peek(), { undo: "link", redo: null });
  assert.deepEqual(h.peek(), { undo: "link", redo: null });           // read only: asking twice changes nothing
  h.undo();
  assert.deepEqual(h.peek(), { undo: "move", redo: "link" });
  assert.equal(stepLabel("Undo", "move"), "Undo move");
  assert.equal(stepLabel("Redo", "link"), "Redo cable");
  assert.equal(stepLabel("Undo", "something_new"), "Undo");
  assert.equal(stepLabel("Undo", null), "Undo");
});

test("undo of a value the device did not have gives its default back, never nothing (Duet B-419)", () => {
  const inv = inverse({ ...lab(), nodes: { 77: { id: 77, name: "N", interfaces: {} } } }, { op: "set_node", id: 77, attrs: { locked: 1, z: 4, delay: 5, idlepc: "0x1", name_at: "0,40" } });
  assert.deepEqual(JSON.parse(JSON.stringify(inv.attrs)), { locked: 0, z: 0, delay: 0, idlepc: "", name_at: "" });
});
