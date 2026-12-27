// What Duet's part of the final audit found in the app, medium and low (12-27).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { initState, applyEvent } from "../src/lib/model.js";

const src = (f) => readFileSync(new URL(`../src/${f}`, import.meta.url), "utf8");

test("A-304: a lab whose edits do not reach the disk says so, from the snapshot and from the event", () => {
  let s = initState({ version: 3, lab: { nodes: {} }, unsaved: "the server's disk is full" });
  assert.equal(s.unsaved, "the server's disk is full");
  s = applyEvent(s, { type: "event", v: 4, op: { op: "unsaved", said: "" } });
  assert.deepEqual([s.unsaved, s.v], ["", 4]);
  assert.match(src("StatusBar.svelte"), /\{:else if unsaved\}[^\n]*Not saved: \{unsaved\}\{:else if pending\}/);
  assert.match(src("App.svelte"), /st\?\.unsaved \|\|[^\n]*<StatusBar unsaved=/);
});

test("A-312: a serial cable drawn between running routers is not Up before their next start", async () => {
  const { cableRows } = await import("../src/lib/lablist.js");
  const lab = { nodes: { 1: { id: 1, name: "R1", interfaces: {} }, 2: { id: 2, name: "R2", interfaces: {} } }, networks: {} };
  const link = { id: "s", serial: true, a: { node: 1, iface: 1 }, b: { node: 2, iface: 1 } }, on = new Set([1, 2]);
  let s = initState({ version: 1, lab, running: [1, 2], serial_late: { 1: [1], 2: [1] } });
  assert.equal(cableRows(lab, [link], null, on, s.serialLate)[0].label, "From the next start");
  for (const id of [1, 2]) s = applyEvent(s, { type: "event", v: 2, op: { op: "state", node: id, state: "starting" } });
  assert.deepEqual(s.serialLate, {});
  assert.equal(cableRows(lab, [link], null, on, s.serialLate)[0].label, "Up");
  s = applyEvent(s, { type: "event", v: 3, op: { op: "serial_late", ports: { 2: [1] }, said: "x" } });
  assert.deepEqual(s.serialLate, { 2: [1] });
});
