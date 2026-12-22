import { test } from "node:test";
import assert from "node:assert/strict";
import { normalize, resolve, toggled } from "../src/lib/theme.js";

test("old theme ids convert once (D4)", () => {
  assert.deepEqual(normalize("light"), { theme: "light", accent: "petrol" });
  assert.deepEqual(normalize("classic"), { theme: "light", accent: "petrol" });   // amber is a state colour: no accent
  assert.deepEqual(normalize("dark"), { theme: "dark", accent: "petrol" });
  assert.deepEqual(normalize("neon"), { theme: "dark", accent: "petrol" });
  assert.deepEqual(normalize("graphite"), { theme: "dark", accent: "violet" });     // the old Graphite was violet on dark
  assert.deepEqual(normalize("graphite", "ink"), { theme: "dark", accent: "ink" }); // a chosen accent wins
  assert.deepEqual(normalize("light", "graphite"), { theme: "light", accent: "petrol" });   // the old default, stored without a choice
  assert.deepEqual(normalize("light", "teal"), { theme: "light", accent: "petrol" });
  assert.deepEqual(normalize("bogus"), { theme: "system", accent: "petrol" });
  assert.deepEqual(normalize(undefined), { theme: "system", accent: "petrol" });   // nobody chose yet (row 56)
  assert.deepEqual(normalize("system", "magenta"), { theme: "system", accent: "petrol" });
});

test("follow system resolves live; the switch flips what is shown", () => {
  assert.equal(resolve("system", true), "dark");
  assert.equal(resolve("system", false), "light");
  assert.equal(resolve("dark", false), "dark");
  assert.equal(resolve("light", true), "light");
  assert.equal(toggled("system", true), "light");
  assert.equal(toggled("system", false), "dark");
  assert.equal(toggled("light", true), "dark");
});

test("F54: the Interface size is 90, 100 or 115 %; anything else is 100", async () => {
  const { normScale, SCALES } = await import("../src/lib/theme.js");
  assert.deepEqual(SCALES, [90, 100, 115]);
  for (const [v, want] of [[90, 90], ["115", 115], [100, 100], [120, 100], [undefined, 100], ["x", 100]]) assert.equal(normScale(v), want, String(v));
});

import { NAME_PX, SMALL_PX, CABLE } from "../src/lib/sizes.js";
test("F54: text and spacing tokens are in rem, so one root size scales them together; the canvas keeps its own", async () => {
  const fs = await import("node:fs");
  const css = fs.readFileSync(new URL("../src/ds/tokens.css", import.meta.url), "utf8");
  for (const t of ["--fs-xs", "--fs-sm", "--fs-md", "--fs-lg", "--fs-title", "--sp-1", "--sp-4", "--ctl-h"])
    assert.match(css, new RegExp(`${t}:\\s*[\\d.]+rem`), t);
  assert.match(css, new RegExp(`--fs-canvas:\\s*${NAME_PX}px; --fs-canvas-s:\\s*${SMALL_PX}px`));
  assert.match(fs.readFileSync(new URL("../src/Canvas.svelte", import.meta.url), "utf8"), new RegExp(`--lw, ${CABLE}\\)`), "the drawing and the exported picture: one thickness");
  const theme = fs.readFileSync(new URL("../src/theme.css", import.meta.url), "utf8");
  assert.match(theme, /html \{ font-size: calc\(clamp\(100%, 6\.14px \+ \.722vw, 125%\) \* var\(--ui-scale, 1\)\); \}/);
  assert.match(theme, /body \{[^}]*font: var\(--fs-md\)/, "the base text is --fs-md");
});
