// The design tokens are checked from src/ds/tokens.css itself: WCAG 2.2 contrast for every theme and accent, and
// accents kept away from the state hues (an accent must never look like a state; D4).
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";

const css = fs.readFileSync(new URL("../src/ds/tokens.css", import.meta.url), "utf8");
const block = (sel) => {
  const i = css.indexOf(sel + " {"); assert.ok(i >= 0, `missing block ${sel}`);
  const body = css.slice(css.indexOf("{", i) + 1, css.indexOf("}", i));
  return Object.fromEntries([...body.matchAll(/(--[\w-]+):\s*(#[0-9a-f]{6})/gi)].map((m) => [m[1], m[2]]));
};
const LIGHT = block(':root, :root[data-theme="light"]'), DARK = { ...LIGHT, ...block(':root[data-theme="dark"]') };
const ACC = {
  light: { petrol: {}, ink: block(':root[data-accent="ink"]'), violet: block(':root[data-accent="violet"]') },
  dark: { petrol: {}, ink: block(':root[data-theme="dark"][data-accent="ink"]'), violet: block(':root[data-theme="dark"][data-accent="violet"]') },
};
const rgb = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16) / 255);
const lum = (h) => { const [r, g, b] = rgb(h).map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4)); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
const ratio = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
const hsl = (h) => { const [r, g, b] = rgb(h), mx = Math.max(r, g, b), mn = Math.min(r, g, b), d = mx - mn, l = (mx + mn) / 2;
  const s = d === 0 ? 0 : d / (1 - Math.abs(2 * l - 1));
  const hue = d === 0 ? 0 : mx === r ? 60 * (((g - b) / d) % 6) : mx === g ? 60 * ((b - r) / d + 2) : 60 * ((r - g) / d + 4);
  return { h: (hue + 360) % 360, s, c: d }; };

for (const [name, base] of [["light", LIGHT], ["dark", DARK]]) {
  for (const accent of ["petrol", "ink", "violet"]) {
    const t = { ...base, ...ACC[name][accent] };
    test(`${name} / ${accent}: text 4.5:1, controls and states 3:1`, () => {
      const need = (fg, bg, min) => { const r = ratio(t[fg], t[bg]); assert.ok(r >= min, `${fg} on ${bg} is ${r.toFixed(2)}:1, needs ${min}:1`); };
      for (const bg of ["--bg", "--panel", "--panel-2", "--canvas", "--top", "--accent-soft"]) for (const fg of ["--text", "--muted", "--faint"]) need(fg, bg, 4.5);   // a selected row and the drawing too (row 63)
      for (const bg of ["--shell", "--shell-on"]) need("--shell-text", bg, 4.5);
      need("--shell-muted", "--shell", 4.5); need("--term-muted", "--term-bg", 4.5);
      need("--device", "--canvas", 7); need("--device", "--sym-fill", 7); need("--device-off", "--canvas", 3);        // a device's lines on the drawing and on its own body; a stopped one's
      for (const s of ["ok", "warn", "bad", "info"]) { need(`--${s}-text`, "--panel", 4.5); need(`--${s}-text`, "--panel-2", 4.5); need(`--${s}-text`, `--${s}-soft`, 4.5); need(`--${s}`, "--canvas", 3); }
      need("--top-text", "--top", 4.5); need("--top-muted", "--top", 4.5);
      need("--on-accent", "--accent", 4.5); need("--accent-text", "--panel", 4.5); need("--accent-text", "--accent-soft", 4.5);
      need("--accent", "--panel", 3); need("--accent", "--canvas", 3);   // selection and focus ring
      need("--link", "--canvas", 3);                                       // cables
      for (const bg of ["--panel", "--panel-2", "--bg"]) need("--border-control", bg, 3);   // field and switch edges (WCAG 1.4.11)
      need("--term-text", "--term-bg", 4.5);
      for (const k of ["--term-add", "--term-del", "--term-info", "--term-warn"]) need(k, "--term-bg", 4.5);   // diffs on the terminal
      for (const s of ["--bad", "--ok"]) need("--panel", s, 4.5);         // a label on a solid state fill (notice, badge)
      need("--sel-text", "--sel-bg", 4.5);                                 // selected text (F57)
      for (const bg of ["--bg", "--panel", "--panel-2"]) need("--sel-bg", bg, 1.5);   // the highlight is seen on every surface
    });
    test(`${name} / ${accent}: the accent never looks like a state`, () => {
      const a = hsl(t["--accent"]); if (a.c < 0.12) return;                // Graphite (ink) has no hue (chroma under 12 %)
      for (const s of ["ok", "warn", "bad", "info"]) {
        const d = Math.abs(a.h - hsl(t[`--${s}`]).h), gap = Math.min(d, 360 - d);
        assert.ok(gap >= 30, `${accent} accent is ${gap.toFixed(0)} degrees from ${s}`);
      }
    });
  }
}

test("row 19: a selected cable's halo stands off the drawing in every theme and accent (accent-soft was 1.1:1 to 1.4:1)", () => {
  const src = fs.readFileSync(new URL("../src/Canvas.svelte", import.meta.url), "utf8");
  assert.match(src, /\.link\.sel \.hitline \{ stroke: var\(--sel-bg\)/);
  for (const [name, base] of [["light", LIGHT], ["dark", DARK]])
    for (const accent of ["petrol", "ink", "violet"]) {
      const t = { ...base, ...ACC[name][accent] }, r = ratio(t["--sel-bg"], t["--canvas"]);
      assert.ok(r >= 1.5, `${name} / ${accent}: halo ${r.toFixed(2)}:1 on the drawing`);
    }
});

test("row 18: in Dark no device is a bright square: its body stays near the panels, its lines stand out on it", () => {
  assert.ok(lum(DARK["--sym-fill"]) < 0.06, `the body's luminance is ${lum(DARK["--sym-fill"]).toFixed(3)}`);
  assert.ok(ratio(DARK["--device"], DARK["--sym-fill"]) >= 7);
});
