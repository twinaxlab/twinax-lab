// F51: one animation rule for real controls only. Nothing marked as a button (canvas devices are) inherits motion, no
// control rises on hover or shrinks when pressed, and the reduced-motion rule stays.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const src = fileURLToPath(new URL("../src", import.meta.url));
const theme = fs.readFileSync(path.join(src, "theme.css"), "utf8");
const walk = (d) => fs.readdirSync(d, { withFileTypes: true }).flatMap((f) => (f.isDirectory() ? walk(path.join(d, f.name)) : [path.join(d, f.name)]));

test("the shared transition covers real controls, colours only", () => {
  const rules = [...theme.matchAll(/([^{}]+)\{([^{}]*\btransition:[^{}]*)\}/g)].filter((m) => /\bbutton\b/.test(m[1]) && /\binput\b/.test(m[1]));
  assert.equal(rules.length, 1, "one shared transition rule");
  const [, sel, body] = rules[0];
  assert.ok(!/role="button"/.test(sel), "anything marked as a button (canvas devices) must not inherit motion");
  assert.ok(!/transform/.test(body), "no control moves");
  assert.match(theme, /prefers-reduced-motion: reduce/);
});

test("no control rises on hover or shrinks when pressed, anywhere", () => {
  const bad = [];
  for (const f of walk(src).filter((x) => /\.(svelte|css)$/.test(x))) {
    const css = fs.readFileSync(f, "utf8");
    for (const m of css.matchAll(/([^{}]*:(?:hover|active)[^{}]*)\{([^{}]*)\}/g))
      if (/transform\s*:\s*(translate|scale)/.test(m[2])) bad.push(`${path.relative(src, f)}: ${m[1].trim()}`);
  }
  assert.deepEqual(bad, []);
});

test("review: no component transition animates transform on a control that no longer moves", () => {
  const bad = [];
  for (const f of walk(src).filter((x) => /\.(svelte|css)$/.test(x)))
    for (const m of fs.readFileSync(f, "utf8").matchAll(/\.(fitem|card)\s*\{([^{}]*)\}/g))
      if (/transition:[^;]*transform/.test(m[2])) bad.push(`${path.relative(src, f)}: .${m[1]}`);
  assert.deepEqual(bad, []);
});
