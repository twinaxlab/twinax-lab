// F36/F68 (one word per thing), F34 (no three dots), F29/F32 (no EVE, no old name), F55 (no typed characters as icons):
// every piece of text the app can show is read from the sources (markup text, titles and labels, and every string in
// the code that reads as words) and checked against the glossary below. docs/design-system.md, "Words", is the same list.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { parse } from "svelte/compiler";

// The glossary: what the user reads, one word per thing. [rule, the word to use instead]
export const BANNED = [
  [/…|\.\.\./, "no three dots in a label (product rule): the word alone, or an activity mark"],
  [/\bare you sure\b/i, "a confirmation names its action: \"Delete PC3?\""],
  [/\blinks?\b/i, "cable (a line drawn between two ports, or a port and a network)"],
  [/\bnodes?\b/i, "device"],
  [/\binterfaces?\b/i, "port"],
  [/\bmembers?\b|\bon satellites\b/i, "machine (a computer that runs devices; the master is one of them)"],
  [/\bEVE\b|EVE-NG|EVE\+/i, "nothing: the app names no other product (F29)"],   // the earlier names: test_a7_names (kept private)
  [/[✓✔✗✕⟲]/, "an icon from the one icon set (F55), not a typed character"],
];

// Text that is not ours: a device's own command line, quoted as it is typed.
const ALLOW = new Set(["R1# show ip interface brief"]);
const SHOWN_ATTRS = new Set(["title", "aria-label", "placeholder", "alt", "label"]);
const app = fileURLToPath(new URL("..", import.meta.url));
const SKIP = new Set(["src/lib/lucide.js", "src/lib/symbolDefs.js"]);           // generated icon data
const walkDir = (d) => fs.readdirSync(d, { withFileTypes: true }).flatMap((f) => (f.isDirectory() ? walkDir(path.join(d, f.name)) : [path.join(d, f.name)]));

// Strings that read as words: a letter, and a space or a capital first letter. Paths, keys, ids and selectors do not.
const wordy = (s) => /[A-Za-z]/.test(s) && (/\s/.test(s.trim()) || /^[A-Z][a-z]/.test(s.trim())) && !/^[\w.-]+\/[\w./-]*$/.test(s.trim());

export function shownText() {
  const out = [];
  for (const f of walkDir(path.join(app, "src")).filter((x) => /\.(svelte|js)$/.test(x))) {
    const rel = path.relative(app, f).split(path.sep).join("/");
    if (SKIP.has(rel)) continue;
    const src = fs.readFileSync(f, "utf8");
    const ast = parse(f.endsWith(".js") ? `<script>${src}</script>` : src, { modern: true });
    const seen = new Set();
    const visit = (n, parent) => {
      if (!n || typeof n !== "object" || seen.has(n)) return;
      seen.add(n);
      if (Array.isArray(n)) { for (const x of n) visit(x, parent); return; }
      if (n.type === "ImportDeclaration" || n.type === "ExportAllDeclaration") return;
      if (n.type === "Attribute" && !SHOWN_ATTRS.has(n.name)) {          // ids, classes and data-* are not read; their expressions may hold text
        for (const v of [n.value].flat()) if (v?.type !== "Text") visit(v, n);
        return;
      }
      if (parent?.type === "CallExpression" && /^(console|import)/.test(parent.callee?.object?.name || parent.callee?.name || "")) return;
      if (n.type === "Text" && n.data?.trim()) out.push([rel, n.data.trim()]);
      if (n.type === "Literal" && typeof n.value === "string" && wordy(n.value)) out.push([rel, n.value]);
      const piece = n.type === "TemplateElement" ? n.value?.cooked || "" : "";   // words between ${...}: one word is still a sentence
      if (piece && (wordy(piece) || (/\s/.test(piece) && /[A-Za-z]{3}/.test(piece) && !/[\/=?&#:;{}<>|]/.test(piece)))) out.push([rel, piece]);
      for (const [k, v] of Object.entries(n)) if (k !== "parent" && k !== "metadata" && v && typeof v === "object") visit(v, n);
    };
    visit(ast.fragment, null);
    visit(ast.instance?.content, null);
    visit(ast.module?.content, null);
  }
  return out;
}

test("every text the app shows follows the glossary (one word per thing, no dots, no other product's name)", () => {
  const bad = [];
  for (const [file, text] of shownText())
    for (const [rule, use] of BANNED) if (!ALLOW.has(text) && rule.test(text)) bad.push(`${file}: "${text.slice(0, 90)}" -> ${use}`);
  assert.deepEqual(bad, []);
});

// F56: a label names the thing, a tooltip explains it once, the documentation teaches it. A sentence longer than 90
// characters is a ratchet: a screen may lose them, never gain one (warnings and consequences are the ones that stay).
const LONG = {"src/App.svelte":1,"src/Dialogs.svelte":3,"src/Inspector.svelte":1,"src/Settings.svelte":1,"src/admin/Backups.svelte":3,"src/panels/TopoMaps.svelte":2};
test("no screen gains a long explaining sentence (F56 ratchet)", () => {
  const by = {};
  for (const [f, t] of shownText()) if (t.length > 90 && /\s/.test(t) && !/[<>{};=]/.test(t)) (by[f] ||= []).push(t);
  const worse = Object.entries(by).filter(([f, ts]) => ts.length > (LONG[f] || 0)).map(([f, ts]) => `${f}: ${ts.length} > ${LONG[f] || 0}\n  ${ts.join("\n  ")}`);
  assert.deepEqual(worse, []);
});

// Row 64: typed arrows and marks, and a place that does not exist ("Insert > Network"), each file may only lose them.
const TYPED = /[↔→←›‹▸▾×]|\bInsert ›/;
export const typedMarks = () => { const by = {}; for (const [f, t] of shownText()) if (TYPED.test(t)) by[f] = (by[f] || 0) + 1; return by; };
const MARKS = {"src/Dialogs.svelte": 2, "src/Inspector.svelte": 1, "src/L6fPictures.svelte": 1};
test("row 64: no screen gains a typed arrow or mark (Lucide icons, and the word \"to\" between two ends)", () => {
  const worse = Object.entries(typedMarks()).filter(([f, n]) => n > (MARKS[f] || 0)).map(([f, n]) => `${f}: ${n} > ${MARKS[f] || 0}`);
  assert.deepEqual(worse, []);
});
test("row 82: a count and its noun go through count(): never \"1 devices\"", () => {
  const bad = [];
  for (const f of walkDir(path.join(app, "src")).filter((x) => /\.(svelte|js)$/.test(x)))
    for (const m of fs.readFileSync(f, "utf8").matchAll(/\}\s(devices|ports|cables|labs|machines|images|accounts|backups|files|items)\b/g)) bad.push(`${path.relative(app, f).split(path.sep).join("/")}: ${m[1]}`);
  const by = {}; for (const b of bad) { const f = b.split(":")[0]; by[f] = (by[f] || 0) + 1; }
  const worse = Object.entries(by).filter(([f, n]) => n > (COUNTED[f] || 0)).map(([f, n]) => `${f}: ${n} > ${COUNTED[f] || 0}`);
  assert.deepEqual(worse, []);
});
const COUNTED = {"src/App.svelte": 4,"src/Dialogs.svelte": 1, "src/L6eImageTools.svelte": 1, "src/MissingImages.svelte": 1, "src/StatusBar.svelte": 2, "src/lib/events.js": 2, "src/panels/Configs.svelte": 3};   // row 23: Home, Inspector, Backups, Cluster, MoveIn, Store, Catalogue at 0
