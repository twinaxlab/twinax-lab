import { test } from "node:test";
import assert from "node:assert/strict";
import { eventText, opText } from "../src/lib/events.js";

const nodes = { 3: { name: "R1", interfaces: { 0: { name: "e0/0" } } } };

test("F26: the activity log in words, devices by name", () => {
  assert.equal(eventText({ kind: "experiment.start", node: 3 }, nodes), "R1 started");
  assert.equal(eventText({ kind: "experiment.failed", node: 3, detail: { action: "start" } }, nodes), "R1 failed to start");
  assert.equal(eventText({ kind: "experiment.link_down", node: 3, link: "3:0" }, nodes), "R1: traffic stopped on R1 e0/0");
  assert.equal(eventText({ kind: "experiment.savepoint_taken", detail: { label: "before" } }, nodes), 'Save point "before" taken');
  assert.equal(eventText({ kind: "device.add", node: 3 }, nodes), "R1 added");
  assert.equal(eventText({ kind: "device.delete", node: 9 }, nodes), "A device deleted");
  assert.equal(eventText({ kind: "device.rename", node: 3, detail: { name: "R1" } }, nodes), "R1 renamed");
  assert.equal(eventText({ kind: "experiment.config_apply", detail: { name: "base" } }, nodes), 'Config set "base": apply');
});

test("F26: never a raw key or a device number", () => {
  for (const e of [{ kind: "experiment.start", node: 9 }, { kind: "experiment.something_new", node: 3 }, { kind: "alarm.start", node: 9, detail: { resource: "ram" } }, { kind: "" }]) {
    const t = eventText(e, nodes);
    assert.ok(t && !/\bnode \d|experiment\.|alarm\.|link\.|_/.test(t), `${JSON.stringify(e)} -> ${t}`);
  }
  assert.equal(eventText({ kind: "experiment.start", node: 9 }, nodes), "A device started");   // deleted since
});

test("review: every lab operation has a sentence in the live log; an unknown one is still logged, never as its key", async () => {
  const { opText } = await import("../src/lib/events.js");
  const nm = (id) => ({ 1: "R1", 2: "SW1" })[id], nw = (id) => ({ 7: "LAN" })[id];
  for (const op of ["add_network", "delete_network", "add_text", "set_text", "delete_text", "link_style", "duplicate", "start", "stop", "wipe", "reload", "placement", "frozen"]) {
    const t = opText({ op, id: 7, node: 1 }, nm, nw);
    assert.ok(t && !/_/.test(t) && !/undefined/.test(t), `${op}: ${t}`);   // a sentence, never a key
  }
  assert.equal(opText({ op: "delete_network", id: 7 }, nm, nw), "deleted LAN");
  assert.equal(opText({ op: "set_node", id: 1, attrs: { firstmac: "x" } }, nm, nw), "changed R1: MAC address");
  assert.equal(opText({ op: "brand_new_op" }, nm, nw), "changed the lab");
  assert.equal(opText({ op: "move", id: 1 }, nm, nw), null);
});

test("the log says what was done to a cable, and nothing when a machine confirms it (Duet A-306)", async () => {
  const { opText } = await import("../src/lib/events.js");
  const of = (o) => ({ stopped: false, disconnected: { a: false, b: false }, conditioning: { a: null, b: null }, ...o });
  const say = (now, was) => opText({ op: "link_state", link: "l1-0", now: of(now), ends: [] }, undefined, undefined, was && of(was));
  assert.equal(say({ stopped: true }, {}), "stopped traffic on a cable");
  assert.equal(say({ stopped: true }), "stopped traffic on a cable");
  assert.equal(say({}, { stopped: true }), "resumed traffic on a cable");
  assert.equal(say({ disconnected: { a: true, b: true } }, {}), "pulled a cable");
  assert.equal(say({}, { disconnected: { a: true, b: true } }), "plugged a cable back in");
  assert.equal(say({ conditioning: { a: { delay: 50 }, b: null } }, {}), "changed the quality of a cable");
  assert.equal(opText({ op: "link_state", node: 1, applied: {}, machine: "m1" }), null);
});

test("review 3, item 8: day-0 events say what happened to which device, never \"changed the lab\", and copy no lab", async () => {
  const { opText } = await import("../src/lib/events.js");
  const { applyEvent, initState } = await import("../src/lib/model.js");
  const nm = (id) => ({ 1: "R1" })[id];
  assert.equal(opText({ op: "day0", node: 1, result: "applied", files: ["startup-config"] }, nm), "day-0 files given to R1");
  assert.equal(opText({ op: "day0", node: 1, result: "failed", reason: "the config disk could not be built" }, nm), "day-0 files of R1 failed: the config disk could not be built");
  assert.equal(opText({ op: "day0", node: 1, result: "skipped", reason: "already configured" }, nm), "day-0 files of R1 not given: already configured");
  assert.equal(opText({ op: "day0", node: 1, result: "partial", reason: "the device refused 2 of them (lines 2, 3)" }, nm),
    "day-0 files of R1 given in part: the device refused 2 of them (lines 2, 3)");                       // audit 12-08, M70
  assert.equal(opText({ op: "machine_type", node: 1, asked: "pc-q35-2.4", runs: "pc-q35-9.2" }, nm),
    "R1 runs on machine type pc-q35-9.2: its saved pc-q35-2.4 is not in the QEMU it started on");         // M66
  assert.equal(opText({ op: "cloud_wait", node: 1, said: "its cloud waits: another program holds the host tap tap0" }, nm),
    "R1: its cloud waits: another program holds the host tap tap0");                                     // 12-10, lab d
  assert.equal(opText({ op: "cloud_wait", node: 1, said: "" }, nm), "every port of R1 is connected now");
  assert.equal(opText({ op: "config_push", node: 1, said: "wrong password" }, nm), "R1: its saved config was not pushed. wrong password");
  assert.equal(opText({ op: "disk_wait", node: 1, said: "it stands still" }, nm), "R1: it stands still");
  assert.equal(opText({ op: "disk_wait", node: 1, said: "" }, nm), "R1 runs on: the disk of its machine has room again");
  assert.equal(opText({ op: "day0_files", node: 1, name: "frr.conf", altered: true }, nm), "day-0 file frr.conf of R1 changed");
  assert.equal(opText({ op: "day0_files", node: 1, name: "frr.conf", altered: false }, nm), "day-0 file frr.conf of R1 given back to its type");
  // the event moves the version on, and the lab is the same object: no structuredClone of the whole lab, no throw
  const s = initState({ v: 1, lab: { nodes: { 1: { id: 1, name: "R1" } }, networks: {}, texts: {} } });
  const orig = globalThis.structuredClone; let clones = 0;
  globalThis.structuredClone = (x) => { clones++; return orig(x); };
  try {
    for (const op of [{ op: "day0", node: 1, result: "failed" }, { op: "day0_files", node: 1, name: "x", altered: true }]) {
      const n = applyEvent(s, { type: "event", v: 2, op });
      assert.equal(n.v, 2); assert.equal(n.base, s.base);
    }
  } finally { globalThis.structuredClone = orig; }
  assert.equal(clones, 0);
});

test("audit M29: the lab timer says what it saved, or why it saved nothing", () => {
  assert.equal(opText({ op: "timer", saved: 3, missed: 1 }), "the lab timer ran out; 3 configs saved, 1 not; the lab stops");
  assert.equal(opText({ op: "timer", saved: 0, reason: "the lab is locked" }), "the lab timer ran out; configs not saved: the lab is locked");
});
