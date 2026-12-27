// B8 hygiene (U33, U34, F38): no leftover in the app. Every source file is reachable from an entry point, no style rule
// matches nothing, and no picture of unconfirmed origin is shipped or served.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { compile, parse } from "svelte/compiler";
import { fileURLToPath } from "node:url";

const app = fileURLToPath(new URL("..", import.meta.url));
const src = path.join(app, "src");
const walk = (d) => fs.readdirSync(d, { withFileTypes: true }).flatMap((f) => (f.isDirectory() ? walk(path.join(d, f.name)) : [path.join(d, f.name)]));
const code = walk(src).filter((f) => /\.(svelte|js|css)$/.test(f));

test("every source file is reached from an entry point (no dead file like the old MenuBar.svelte)", () => {
  const seen = new Set(), todo = [path.join(src, "main.js")];
  while (todo.length) {
    const f = todo.pop();
    if (seen.has(f) || !fs.existsSync(f)) continue;
    seen.add(f);
    const text = fs.readFileSync(f, "utf8");
    for (const m of text.matchAll(/(?:import|from)\s*\(?\s*["'](\.{1,2}\/[^"']+)["']/g)) todo.push(path.resolve(path.dirname(f), m[1]));
  }
  const dead = code.filter((f) => !seen.has(f)).map((f) => path.relative(app, f));
  assert.deepEqual(dead, []);
});

// hidden <input type=file> elements a keyboard cannot reach: inside a <label> (a label is not focusable) or with no
// bind:this (no button can open it). -> their line numbers.
function unreachablePickers(text) {
  const out = [];
  const walk = (node, inLabel) => {
    if (!node || typeof node !== "object") return;
    if (Array.isArray(node)) return node.forEach((n) => walk(n, inLabel));
    const el = node.type === "RegularElement";
    if (el && node.name === "input") {
      const attr = (n) => node.attributes.find((a) => a.type === "Attribute" && a.name === n);
      const type = attr("type"), isFile = Array.isArray(type?.value) && type.value.some((v) => v.data === "file");
      const bound = node.attributes.some((a) => a.type === "BindDirective" && a.name === "this");
      if (isFile && attr("hidden") && (inLabel || !bound)) out.push(text.slice(0, node.start).split("\n").length);
    }
    for (const k of Object.keys(node)) if (k !== "parent") walk(node[k], inLabel || (el && node.name === "label"));
  };
  walk(parse(text, { modern: true }).fragment, false);
  return out;
}

test("every file picker is reached by keyboard: a hidden file input sits outside any label and is opened by a button", () => {
  assert.deepEqual(code.filter((x) => x.endsWith(".svelte")).flatMap((f) => unreachablePickers(fs.readFileSync(f, "utf8"))
    .map((line) => `${path.relative(app, f)}:${line}`)), []);
  // the check itself: a hidden picker inside a label, or without a button that opens it, is caught (attribute order and
  // arrow functions in its handlers included)
  assert.equal(unreachablePickers(`<label>x<input type="file" onchange={(e) => f(e)} hidden /></label>`).length, 1);
  assert.equal(unreachablePickers(`<input onchange={(e) => f(e)} type="file" hidden>`).length, 1);
  assert.equal(unreachablePickers(`<script>let i;</script><input bind:this={i} type="file" hidden><button onclick={() => i.click()}>x</button>`).length, 0);
});

test("no style rule matches nothing (the compiler's unused-selector check, every component)", () => {
  const unused = [];
  for (const f of code.filter((x) => x.endsWith(".svelte"))) {
    const { warnings } = compile(fs.readFileSync(f, "utf8"), { filename: f, generate: false });
    for (const w of warnings) if (w.code === "css_unused_selector") unused.push(`${path.relative(app, f)}:${w.start?.line} ${w.message}`);
  }
  assert.deepEqual(unused, []);
});

test("the pictures of unconfirmed origin are gone, and the server no longer serves their folder (F55, B8)", () => {
  assert.ok(!fs.existsSync(path.join(app, "public", "devices_icons")));
  // the server's web front is twinax's own (webfront/); the earlier Apache config is gone (Part 8)
  const conf = fs.readFileSync(path.join(app, "..", "webfront", "__init__.py"), "utf8");
  assert.ok(!/devices_icons|\bgns3\b/.test(conf), "webfront still names devices_icons or the empty /gns3/ folder");
  const notice = fs.readFileSync(path.join(app, "..", "NOTICE"), "utf8");
  assert.ok(!/devices_icons/.test(notice));
});

test("the baseline of the design-system ratchet names only files that exist", () => {
  const base = JSON.parse(fs.readFileSync(path.join(app, "ds-baseline.json"), "utf8"));
  assert.deepEqual(Object.keys(base).filter((f) => !fs.existsSync(path.join(app, f))), []);
});

// Review round 2: the compiler keeps quiet when an element has a computed class, so a rule can outlive its markup
// (PacketViewer's .x:hover). Every class a component's style names must also appear in its markup or code; the few that
// only come from data are listed with where they come from.
const FROM_DATA = { "src/Canvas.svelte": ["degraded", "ended"],              // a cable's state (linkLook), a device's (devstate.js)
                    "src/Menu.svelte": ["go", "stop", "bad", "warn"] };         // a command's tone (commands.js TONE)
export function orphanClasses(text) {
  const m = /<style[^>]*>([\s\S]*?)<\/style>/.exec(text);
  if (!m) return [];
  const css = m[1].replace(/:global\([^)]*\)/g, "").replace(/\/\*[\s\S]*?\*\//g, ""), rest = text.replace(m[0], "");
  const names = new Set();
  for (const r of css.matchAll(/([^{}]+)\{/g)) for (const c of r[1].matchAll(/\.([a-zA-Z][\w-]*)/g)) names.add(c[1]);
  return [...names].filter((c) => !new RegExp(`(^|[^\\w-])${c.replace(/-/g, "\\-")}([^\\w-]|$)`).test(rest));
}
test("a style rule whose class no markup names is found (planted), and none is left", () => {
  assert.deepEqual(orphanClasses('<b class="y"></b><style>.y { } .x:hover { }</style>'), ["x"]);
  const bad = [];
  for (const f of code.filter((x) => x.endsWith(".svelte"))) {
    const rel = path.relative(app, f).split(path.sep).join("/");
    for (const c of orphanClasses(fs.readFileSync(f, "utf8"))) if (!(FROM_DATA[rel] || []).includes(c)) bad.push(`${rel}: .${c}`);
  }
  assert.deepEqual(bad, []);
});
