import { readFileSync } from "node:fs";
import { test } from "node:test";
import assert from "node:assert/strict";
import { load, loadExtra, save, DEFAULT, LOOK, SIDE_MIN } from "../src/lib/layout.js";

function store() {
  const m = new Map();
  return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), m };
}

test("defaults when nothing is stored", () => {
  assert.deepEqual(load("admin", store()), DEFAULT);
});

test("save and load per user", () => {
  const s = store();
  save("admin", { ...DEFAULT, side: true, sheetWidth: 600, palette: true }, s);
  assert.equal(load("admin", s).side, false);                       // a lab opens on its drawing alone, whatever was open before
  assert.equal(load("admin", s).sheetWidth, 600);
  assert.equal(load("admin", s).palette, false);                    // the palette is never open when a lab opens
  assert.deepEqual(load("moh", s), DEFAULT);
});

test("blocked or broken storage never throws", () => {
  const bad = { getItem() { throw new Error("blocked"); }, setItem() { throw new Error("blocked"); } };
  assert.deepEqual(load("admin", bad), DEFAULT);
  save("admin", DEFAULT, bad);
  const junk = store();
  junk.setItem("twinax.layout.admin", "{not json");
  assert.deepEqual(load("admin", junk), DEFAULT);
});

test("stored values are clamped to sane ones, and a layout of the old panes gives the new defaults", () => {
  const s = store();
  s.setItem("twinax.layout.admin", JSON.stringify({ sheetWidth: 10, sideTab: "drawer" }));
  assert.equal(load("admin", s).sheetWidth, SIDE_MIN);
  assert.equal(load("admin", s).sideTab, "console");
  s.setItem("twinax.layout.admin", JSON.stringify({ sheetWidth: -3 }));
  assert.equal(load("admin", s).sheetWidth, 0);
  s.setItem("twinax.layout.admin", JSON.stringify({ devices: true, inspector: false, drawer: true, drawerTab: "log", drawerHeight: 300 }));
  assert.deepEqual(load("admin", s), { ...DEFAULT, scale: 100 });
});

test("F54 review: the Display size survives a reload, and only 90, 100 or 115 come back", () => {
  const s = store();
  save("admin", { ...DEFAULT, scale: 115 }, s);
  assert.equal(load("admin", s).scale, 115);
  save("admin", { ...DEFAULT, scale: 140 }, s);
  assert.equal(load("admin", s).scale, 100);
  save("admin", { ...DEFAULT, scale: "90" }, s);
  assert.equal(load("admin", s).scale, 90);
});

test("the status line is closed per person and comes back (M0063)", () => {
  const s = store();
  assert.equal(load("admin", s).status, true);
  save("admin", { ...DEFAULT, status: false }, s);
  assert.equal(load("admin", s).status, false);
  assert.equal(load("moh", s).status, true);
});

test("the device pictures chosen before the new drawing go back to the line symbols once; a choice made since is kept", () => {
  const s = store();
  s.setItem("twinax.layout.admin", JSON.stringify({ symbols: "panel", grid: false, theme: "dark" }));
  const first = loadExtra("admin", s);
  assert.deepEqual(first, { grid: false, theme: "dark", look: LOOK });
  save("admin", { ...DEFAULT, symbols: "icons", ...first }, s);                          // anything saved since carries the new mark
  save("admin", { ...DEFAULT, ...first, symbols: "panel" }, s);
  assert.equal(loadExtra("admin", s).symbols, "panel");
  assert.deepEqual(loadExtra("moh", s), { look: LOOK });
  assert.deepEqual(loadExtra("x", { getItem() { throw new Error("blocked"); } }), { look: LOOK });
});

test("a pinned device list opens with the lab", () => {
  const s = store();
  save("admin", { ...DEFAULT, pinned: true, palette: true }, s);
  assert.equal(load("admin", s).palette, true);
  assert.equal(load("admin", s).pinned, true);
});

test("the side has one width, whatever its tab (owner, 12-20: the console was \"too wide for nothing\"): 420 px, else the one it was dragged to", () => {
  const s = store();
  s.setItem("twinax.layout.admin", JSON.stringify({ sideTab: "captures", sideWidth: 700 }));      // saved by a version whose console was wide
  assert.equal(load("admin", s).sheetWidth, 0);
  assert.ok(!("sideWidth" in load("admin", s)));
  save("admin", { ...DEFAULT, sheetWidth: 500 }, s);
  assert.equal(load("admin", s).sheetWidth, 500);
  assert.match(readFileSync(new URL("../src/App.svelte", import.meta.url), "utf8"), /min\(var\(--side, 420px\), calc\(100% - 420px\)\)/);
  assert.equal((readFileSync(new URL("../src/App.svelte", import.meta.url), "utf8").match(/\.bench \{[^}]*grid-template/g) || []).length, 1, "one width rule for every window: a second one under 1500 px lost its variable");
});
