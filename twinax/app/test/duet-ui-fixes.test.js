// Duet's browser checks (12-13): C:29/C:30 a dismissed file picker closed its popup, C:24 New lab closed on Escape with a
// typed name, C:32 Copy over http only selected and said nothing (and a refused write still said "Copied").
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { copyText, SELECTED } from "../src/lib/copy.js";

const src = (p) => fs.readFileSync(new URL(`../src/${p}`, import.meta.url), "utf8");

test("C:29/C:30: only the dialog's own cancel closes it, not a file input's dismissed picker (it bubbles)", () => {
  assert.match(src("ds/Dialog.svelte"), /function cancel\(e\) \{ if \(e\.target !== el\) return; e\.preventDefault\(\); request\(\); \}/);
});

test("C:24: New lab with something typed asks before it closes", () => {
  const d = src("Dialogs.svelte");
  assert.match(d, /guard \? guard\(\) : kind === "config" \? configTyped\(\) : newLabTyped\(\)/);
  assert.match(d, /configTyped = \(\) => \(!configReady/);             // a typed startup config asks too (final audit C-11)
  assert.match(d, /aria-label="Startup config"[^\n]*<\/textarea>\s*\{@render askBox\(\)\}/);
  assert.match(d, /kind !== "newlab" \|\| !\(form\.name \|\| form\.description\) \? true/);
  assert.match(d, /id="nl-desc"[\s\S]{0,200}\{@render askBox\(\)\}/);   // the question can show
});

function env(write) {
  const sel = { ranges: [], removeAllRanges() { this.ranges = []; }, addRange(r) { this.ranges.push(r); } };
  return { sel, navigator: { clipboard: write && { writeText: write } }, getSelection: () => sel,
           document: { createRange: () => ({ selectNodeContents(n) { this.node = n; } }) } };
}

test("C:32: copyText says true only when the clipboard took it; otherwise the text is selected", async () => {
  const ok = env(async () => {});
  assert.equal(await copyText("a", "EL", ok), true);
  assert.equal(ok.sel.ranges.length, 0);
  for (const e of [env(null), env(async () => { throw new Error("denied"); })]) {      // plain http, a refusing browser
    assert.equal(await copyText("a", "EL", e), false);
    assert.equal(e.sel.ranges[0].node, "EL");
  }
  assert.equal(await copyText("a", null, env(null)), false);                           // nothing to select: still false
  assert.match(SELECTED, /Ctrl\+C/);
  for (const f of ["Inspector.svelte", "admin/Backups.svelte", "panels/Git.svelte", "panels/Automation.svelte"]) {
    const s = src(f);
    assert.doesNotMatch(s, /navigator\.clipboard\.writeText/, f);                       // every copy goes through copyText
    const calls = s.split("copyText(").slice(1).length - (s.includes("import { copyText") ? 0 : 0);
    const used = (s.match(/await copyText\(/g) || []).length;
    assert.equal(used, calls, `${f}: a copyText whose answer nobody says`);            // review: the IP copy said nothing
  }
  // every caller hands it the element that shows the text (review: "Getting started" selected nothing)
  assert.match(src("panels/Automation.svelte"), /copy\(setup, e\.currentTarget\.parentElement\.nextElementSibling\)/);
  // a server address other than the one shown is said, never the shown one selected (RDP)
  assert.match(src("Inspector.svelte"), /copyText\(url, url === addr \? el : null\)/);
});

test("C1-N2: two labs of one user, a running device 1 in each: every row of Running devices has its own key", () => {
  const key = new Function("r", `return ${src("panels/Status.svelte").match(/\{#each s\.running as r \((`.*?`)\)\}/)[1]}`);
  const row = (member, lab_id, node) => ({ member, lab_id, node, tenant: 3, lab: "Same name" });      // Svelte stops the page at two equal keys
  const rows = [row("m1", "a", 1), row("m1", "b", 1), row("m2", "a", 1), row("m1", "a", 2)];
  assert.equal(new Set(rows.map(key)).size, rows.length);
  assert.doesNotMatch(src("admin/Cluster.svelte"), /m\.no_path[^}]*\(name\)\}/);      // two machines may have one name
});

test("C1-15: no Fix permissions card that says it repaired what the server never touches (12-14)", () => {
  assert.doesNotMatch(src("admin/L6gSystem.svelte"), /Fix permissions|Permissions fixed|fixpermissions/);
});
