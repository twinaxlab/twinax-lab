// The canvas is one SVG: anything that makes it repaint per device or per frame shows as stutter with a big lab.
// Measured 2026-12-01 on server-1, 120 running devices: drag p95 41-45 ms with per-device blur filters, 17 ms without.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";

const src = fs.readFileSync(new URL("../src/Canvas.svelte", import.meta.url), "utf8");
const css = src.slice(src.lastIndexOf("<style>")).replace(/\/\*[\s\S]*?\*\//g, "");   // comments may name what was removed

test("no filter on things drawn once per device, label or link", () => {
  for (const sel of [".art", ".pill", ".halo", ".badge-s", ".node", ".link", ".comet", ".orbdot", ".pad", ".plug"])
    for (const rule of css.split("\n").filter((l) => l.trim().startsWith(sel)))
      assert.ok(!/filter\s*:/.test(rule), `filter in: ${rule.trim()}`);
  assert.ok(!/filter="url\(/.test(src), "an SVG filter attribute on a canvas element");
});

test("nothing per device animates forever", () => {
  for (const rule of css.split("\n").filter((l) => /\.badge-s\.running|\.art\.|\.halo|\.pad/.test(l)))
    assert.ok(!/animation:[^;]*infinite/.test(rule), `endless animation: ${rule.trim()}`);
});

test("the area selection is drawn outside the SVG", () => {
  assert.ok(!/<rect class="band"/.test(src));
  assert.ok(/<div class="band"/.test(src));
});
