// Every name a screen uses is declared or imported in it (Duet V-43: `next` was used in Workbook.svelte and imported nowhere, so
// each of its messages threw, and the build said nothing). Read on the compiled files, scope by scope.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { parse } from "acorn";
import isReference from "is-reference";
import { compile, compileModule } from "svelte/compiler";
import { fileURLToPath } from "node:url";

const src = fileURLToPath(new URL("../src", import.meta.url));
const BROWSER = new Set(`window document navigator location history screen localStorage sessionStorage addEventListener removeEventListener dispatchEvent
  getSelection getComputedStyle matchMedia requestAnimationFrame cancelAnimationFrame requestIdleCallback devicePixelRatio innerWidth innerHeight
  Image Option FileReader DOMParser XMLSerializer Node Element HTMLElement SVGElement ImageData ResizeObserver IntersectionObserver MutationObserver
  PointerEvent MouseEvent KeyboardEvent ClipboardItem EventSource visualViewport scrollTo open close`.split(/\s+/));

const kids = (n) => Object.entries(n).flatMap(([k, v]) => (k === "type" ? [] : Array.isArray(v) ? v : [v])).filter((v) => v && typeof v.type === "string");
const names = (p) => (!p ? [] : p.type === "Identifier" ? [p.name] : p.type === "ObjectPattern" ? p.properties.flatMap((x) => names(x.value || x.argument))
  : p.type === "ArrayPattern" ? p.elements.flatMap(names) : p.type === "AssignmentPattern" ? names(p.left) : p.type === "RestElement" ? names(p.argument) : []);
const isFn = (n) => /Function/.test(n.type);
const vars = (n) => kids(n).flatMap((k) => (isFn(k) ? [] : [...(k.type === "VariableDeclaration" && k.kind === "var" ? k.declarations.flatMap((d) => names(d.id)) : []), ...vars(k)]));
const own = (n) => kids(n).map((k) => (/^Export/.test(k.type) && k.declaration) || k).flatMap((k) => (k.type === "VariableDeclaration" ? k.declarations.flatMap((d) => names(d.id))
  : /^(Function|Class)Declaration$/.test(k.type) ? names(k.id) : k.type === "ImportDeclaration" ? k.specifiers.map((s) => s.local.name) : []));

export function undeclared(js, never = new Set()) {
  const out = new Set();
  (function walk(n, parent, scopes) {
    if (n.type === "Identifier") {
      if (isReference(n, parent) && !scopes.some((s) => s.has(n.name)) && (never.has(n.name) || !(n.name in globalThis) && !BROWSER.has(n.name))) out.add(n.name);
      return;
    }
    if (/^Export/.test(n.type) && n.source) return;                    // export { x } from "./y.js"
    if (n.type === "UnaryExpression" && n.operator === "typeof" && n.argument.type === "Identifier") return;
    const mine = [...own(n), ...(n.type === "Program" ? vars(n) : isFn(n) ? [...n.params.flatMap(names), ...names(n.id), ...vars(n), "arguments"] : []),
      ...(n.type === "ClassExpression" ? names(n.id) : []), ...(n.type === "CatchClause" ? names(n.param) : [])];
    const at = mine.length ? [new Set(mine), ...scopes] : scopes;
    for (const k of kids(n)) walk(k, n, at);
  })(parse(js, { ecmaVersion: "latest", sourceType: "module" }), null, []);
  return [...out];
}

test("no screen uses a name it does not have", () => {
  assert.deepEqual(undeclared("import { a } from 'x'; const f = (m) => { a(m); { const next = 1; } b(next(m)); for (const q of m) q.next; }; try {} catch (e) { e; }").sort(), ["b", "next"]);
  const bad = {}, files = fs.readdirSync(src, { recursive: true }).filter((f) => /\.(svelte|js)$/.test(f));
  assert.ok(files.length > 100);
  // a name some file imports is never the browser's own of that name (the icon File, taken out of Told.svelte, passed as Node's File)
  const imported = new Set(files.flatMap((f) => [...fs.readFileSync(path.join(src, f), "utf8").matchAll(/import\s*\{([^}]*)\}/g)].flatMap((m) => m[1].split(",").map((x) => x.trim().split(/\s+as\s+/).pop()))));
  assert.ok(imported.has("File"));
  for (const f of files) {
    const filename = path.join(src, f), text = fs.readFileSync(filename, "utf8");
    const js = f.endsWith(".svelte") ? compile(text, { filename, generate: "client" }).js.code : /\.svelte\.js$/.test(f) ? compileModule(text, { filename }).js.code : text;
    const u = undeclared(js, imported);
    if (u.length) bad[f] = u;
  }
  assert.deepEqual(bad, {});
});
