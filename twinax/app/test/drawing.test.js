// The drawing of the look work (2026-12-19): glyphs, stacks, level of detail, the delete question.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { GLYPHS, glyphOf } from "../src/lib/glyphs.js";
import { stacksOf, freeSpot } from "../src/lib/geometry.js";
const read = (f) => fs.readFileSync(new URL(`../src/${f}`, import.meta.url), "utf8");
const canvas = read("Canvas.svelte"), app = read("App.svelte");

test("every kind an icon name falls back to has twinax's own drawing; another set's icon stays a picture", () => {
  const kinds = [...read("lib/devicons.js").matchAll(/"((?:switch_multilayer|switch|router|firewall|server|client|cloud|container|laptop|loadbalancer|ip_phone|printer|storage|vm|wifi))"/g)].map((m) => m[1]);
  assert.ok(new Set(kinds).size > 8, "the list of kinds was not read");
  for (const k of kinds) assert.ok(GLYPHS[k], k);
  for (const [icon, want] of [["Router.png", "router"], ["docker", "container"], ["twinax-carbon-router.svg", null], ["uploaded/mine/a.svg", null]]) assert.equal(glyphOf(icon), want, icon);
});

test("devices on one spot (row 11): the one on top carries the pile; neighbours and half-covered devices do not", () => {
  const n = (id, left, top) => ({ id, left, top });
  assert.deepEqual([...stacksOf([n(1, 0, 0), n(2, 0, 20), n(3, 300, 0)])], [[2, [2, 1]]]);
  assert.equal(stacksOf([n(1, 0, 0), n(2, 60, 0), n(3, 0, 40)]).size, 0);          // less than half covered
  assert.deepEqual(stacksOf([n(1, 94, 62), n(2, 98, 66)]).get(2), [2, 1]);         // across the edge of a cell
  assert.deepEqual(stacksOf([n(1, 5, 5), n(2, 5, 5), n(3, 5, 5)]).get(3), [3, 2, 1]);
  const placed = [{ left: 0, top: 0 }], p = freeSpot(placed, { left: 0, top: 0 });
  assert.equal(stacksOf([n(1, 0, 0), n(2, p.left, p.top)]).size, 0);                // laid out, it is no pile any more
  // laid out where it is seen: the first ring's first spot is up-left (PC1 went under the tool bar, live 12-19)
  const seen = freeSpot([{ left: 200, top: 200 }], { left: 200, top: 180 }, 120, 110, 12, (x, y) => x >= 160 && y >= 150);
  assert.ok(seen.left >= 160 && seen.top >= 150, JSON.stringify(seen));
  assert.deepEqual(freeSpot([{ left: 0, top: 0 }], { left: 0, top: 0 }, 120, 110, 2, () => false), freeSpot([{ left: 0, top: 0 }], { left: 0, top: 0 }, 120, 110, 2));   // nowhere in view: as before
  const t = performance.now(); stacksOf(Array.from({ length: 2000 }, (_, i) => n(i, (i % 50) * 120, Math.floor(i / 50) * 100)));
  assert.ok(performance.now() - t < 300);
});

test("level of detail (row 17): port names from 70 %, every name from 50 %, never under 11 px on screen", () => {
  assert.match(canvas, /near = \$derived\(view\.k >= 0\.7\), named = \$derived\(view\.k >= 0\.5\)/);
  assert.match(canvas, /\{#if showLabels && near\}/);
  assert.match(canvas, /const nameSize = \$derived\(view\.k < NAMED \? `font-size:\$\{11 \/ view\.k\}px` : ""\);/);
});

test("a device that is gone is never asked about by the name \"undefined\" (row 62)", () => {
  assert.match(app, /if \(!what\) \{ say\("This device is no longer in the lab\.", true\); return; \}/);
  assert.ok(app.indexOf("if (!what)") < app.indexOf("title: `Delete ${what}?`"));
});
