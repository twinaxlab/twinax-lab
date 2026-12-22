import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { count } from "../scripts/ds-lint.mjs";

test("no screen gains raw colours, px font sizes, raw radii or gradients (design-system ratchet)", () => {
  const base = JSON.parse(fs.readFileSync(new URL("../ds-baseline.json", import.meta.url), "utf8"));
  const worse = [];
  for (const [file, row] of Object.entries(count()))
    for (const [k, n] of Object.entries(row)) if (n > (base[file]?.[k] || 0)) worse.push(`${file}: ${k} ${n} > ${base[file]?.[k] || 0}`);
  assert.deepEqual(worse, [], "use the tokens in src/ds/tokens.css (see docs/design-system.md)");
});

test("review F54: the ratchet also counts a px size in the font: shorthand, not a px line height", async () => {
  const { RULES } = await import("../scripts/ds-lint.mjs");
  const n = (css) => (css.match(new RegExp(RULES.fontSize.source, "g")) || []).length;
  assert.equal(n(".a { font: 600 11.5px var(--font-ui); }"), 1);
  assert.equal(n(".a { font-size: 13px; }"), 1);
  assert.equal(n(".a { font:13px monospace; }"), 1);                       // review 2: no space after the colon
  assert.equal(n(".a { font: var(--fw-display) var(--fs-title)/36px var(--font-ui); }"), 0);
  assert.equal(n(".a { font: var(--fw-strong) var(--fs-canvas-s) var(--font-ui); }"), 0);
});
