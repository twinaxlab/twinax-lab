// F22: device actions that do what they say. A shell only in a container; a
// web page only where the type declares one (or an address was set by hand).
import { test } from "node:test";
import assert from "node:assert/strict";
import { build, aimed } from "../src/lib/commands.js";

const ctx = (over = {}) => ({ role: "admin", lab: { nodes: { 1: { id: 1, name: "PC1", type: "vpcs" }, 2: { id: 2, name: "C1", type: "docker" } }, networks: {}, texts: {} },
  selection: [], running: new Set(), layout: { side: true, sideTab: "details" }, send() {}, open() {}, act() {}, setLayout() {}, ...over });
const by = (c) => Object.fromEntries(build(c).map((x) => [x.id, x]));

test("the container shell has its own name and only containers offer it", () => {
  const c = ctx(), t = by(c)["node.terminal"];
  assert.equal(t.label, "Container shell");
  assert.equal(t.visible(c, { id: 1, type: "vpcs" }), false);
  assert.equal(t.visible(c, { id: 2, type: "docker" }), true);
  assert.equal(t.enabled(c, { id: 2, type: "docker" }), "start the device first");                     // row 12
  assert.equal(t.enabled(ctx({ running: new Set([2]) }), { id: 2, type: "docker" }), true);
  const sel = ctx({ selection: ["n:1"] });
  assert.equal(aimed(by(sel)["node.terminal"], sel).why, "only a container has a shell");
});

test("Open web page follows the device's type data, not its name", () => {
  const c = ctx({ webOk: (n) => n.id === 2 });
  assert.equal(by(c)["node.web"].visible(c, { id: 1, type: "vpcs" }), false);
  assert.equal(by(c)["node.web"].visible(c, { id: 2, type: "docker" }), true);
});

test("a device on its way is not offered Start again, only Stop (row 61); a cable being recorded offers Stop capture (row 13)", () => {
  const pc = { id: 1, type: "vpcs" }, c = ctx({ busy: new Set([1]) });
  assert.equal(by(c)["node.start"].visible(c, pc), false);
  assert.equal(by(c)["node.stop"].visible(c, pc), true);
  const cable = { id: "l1", a: { node: 1, iface: 0 }, b: {} }, rec = ctx({ capturing: () => true }), off = ctx({ capturing: () => false });
  assert.deepEqual(["link.capture", "link.capstop"].map((id) => by(rec)[id].visible(rec, cable)), [false, true]);
  assert.deepEqual(["link.capture", "link.capstop"].map((id) => by(off)[id].visible(off, cable)), [true, false]);
});

test("a built-in switch has no startup config and no snapshots to offer (row 82)", () => {
  const c = ctx();
  for (const id of ["node.config", "node.snapshot"]) {
    assert.equal(by(c)[id].visible(c, { id: 3, type: "ethswitch" }), false, id);
    assert.equal(by(c)[id].visible(c, { id: 1, type: "vpcs" }), true, id);
  }
});
