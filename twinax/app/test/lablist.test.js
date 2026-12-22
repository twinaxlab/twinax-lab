// The lab as lists (look work 2026-12-19, rows 16 and 79).
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { deviceRows, cableRows, qualityText, sift, deviceWords, cableWords, order, pick, SHOWS } from "../src/lib/lablist.js";
const LAB = { nodes: { 1: { id: 1, name: "R10", template: "r", interfaces: { 0: { name: "e0" } } }, 2: { id: 2, name: "R2", template: "r", interfaces: { 0: { name: "e0" }, 1: { name: "e1" } } }, 3: { id: 3, name: "R1", template: "r", interfaces: {} } }, networks: { 5: { id: 5, name: "LAN" } } };
const live = { states: {}, running: new Set([1]), failed: new Set([3]), failWhy: { 3: "not started: its image vios-9 is missing on this server" } };

test("device rows: the same state as on the drawing, numbers only while it runs", () => {
  const rows = deviceRows(LAB, live, { 1: { uptime_s: 60, cpu_pct: 3.6, mem_mb: 40 }, 2: { cpu_pct: 9 } });
  assert.deepEqual(rows.map((r) => [r.name, r.state, r.cpu, r.mem]), [["R10", "running", 4, 40], ["R2", "stopped", null, null], ["R1", "stopped", null, null]]);
  assert.equal(rows[2].label, "Image missing");                 // it stays off, and the list says why
  assert.equal(rows[2].why, "Its image is missing on this machine.");
  assert.deepEqual(rows.filter(SHOWS.bad).map((r) => r.name), ["R1"]);
  assert.deepEqual(order(rows, "name").map((r) => r.name), ["R1", "R2", "R10"]);                       // numbers as numbers
  assert.deepEqual(order(rows, "cpu", true).map((r) => r.name), ["R10", "R1", "R2"]);                  // nothing to say: last
  assert.deepEqual(order(rows, "cpu").map((r) => r.name)[0], "R10");
  assert.deepEqual(sift(rows, "r image m", deviceWords).map((r) => r.name), ["R1"]);
});

test("cable rows: state, quality and capture in words; a cable to a network and a serial one too", () => {
  const links = [{ id: "a", a: { node: 1, iface: 0 }, b: { node: 2, iface: 0 } }, { id: "b", a: { node: 2, iface: 1 }, b: { network: 5 } }, { id: "c", serial: true, a: { node: 1, iface: 0 }, b: { node: 1, iface: 0 } }];
  const rt = { links: [{ node: 1, iface: 0, capturing: true, quality: { delay_ms: 50, loss_pct: 2 } }, { node: 2, iface: 1, link: { state: "disconnected" } }] };
  const rows = cableRows(LAB, links, rt, new Set([1, 2]));
  assert.deepEqual(rows.map((r) => [r.a.name, r.b.name, r.label, r.quality, r.capturing]), [["R10", "R2", "Up", "50 ms · 2 %", true], ["R2", "LAN", "Pulled", "–", false], ["R10", "R10", "Up", "–", false]]);
  assert.equal(cableRows(LAB, links, null, new Set([1]))[0].label, "Not running");
  assert.deepEqual(sift(rows, "lan", cableWords).map((r) => r.id), ["b"]);
  assert.equal(qualityText({ delay_ms: 5, jitter_ms: 1, rate_kbit: 1500 }), "5 ms ±1 · 1.5 Mbit/s");
});

test("row 16: each view's list is its own (the cables' sort key read device rows), and picked cables have the traffic switch", async () => {
  const fs = await import("node:fs"), read = (f) => fs.readFileSync(new URL(`../src/${f}`, import.meta.url), "utf8");
  assert.match(read("App.svelte"), /\{#key shownAs\}\s*<LabList /);
  assert.match(read("LabList.svelte"), /role="switch" aria-checked=\{carries\}[\s\S]{0,300}Carries traffic/);
});

test("picking rows: one, Ctrl adds or drops, Shift takes the range", () => {
  const ids = [1, 2, 3, 4];
  assert.deepEqual(pick([1], ids, 3), [3]);
  assert.deepEqual(pick([1], ids, 3, { ctrl: true }), [1, 3]);
  assert.deepEqual(pick([1, 3], ids, 3, { ctrl: true }), [1]);
  assert.deepEqual(pick([4], ids, 2, { shift: true, from: 4 }), [2, 3, 4]);
});

test("several cables are shaped and captured at once; only typed values are sent (row 16)", () => {
  const dlg = fs.readFileSync(new URL("../src/Dialogs.svelte", import.meta.url), "utf8"), app = fs.readFileSync(new URL("../src/App.svelte", import.meta.url), "utf8");
  assert.match(dlg, /form\[k\] !== undefined && form\[k\] !== ""/);
  assert.match(dlg, /\.\.\.quality, \.\.\.typed/);                                    // the old route takes a whole set: what was there stays
  assert.match(app, /catch \(e\) \{ bad\.push\(`\$\{label\}: \$\{e\.message\}`\); \}/);       // one refused capture stops no other
});
