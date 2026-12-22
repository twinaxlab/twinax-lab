// F56, the "AI look", item by item: no dashboard donuts on Home, no coloured icon tiles, no shouting labels.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const src = fileURLToPath(new URL("../src", import.meta.url));
const walk = (d) => fs.readdirSync(d, { withFileTypes: true }).flatMap((f) => (f.isDirectory() ? walk(path.join(d, f.name)) : [path.join(d, f.name)]));
const files = walk(src).filter((f) => /\.(svelte|css)$/.test(f));

// Added by the sweep (12-19): a list view lies over the drawing, so the drawing under it takes no focus; a tab's close is 24 px.
test("the covered drawing is inert and the console tab's close button is 24 px", () => {
  const app = fs.readFileSync(path.join(src, "App.svelte"), "utf8");
  assert.match(app, /<div class="drawing" inert=\{shownAs !== "topology"\}>[^\n]*\s*\{#if layout\.palette\}<div class="palette">[^\n]*\s*<div class="sheet">\s*<Canvas /);
  const shut = /\.shut \{[^}]*width: (\d+)px; height: (\d+)px/.exec(fs.readFileSync(path.join(src, "Side.svelte"), "utf8"));
  assert.ok(Number(shut[1]) >= 24 && Number(shut[2]) >= 24, `close button is ${shut?.[1]}x${shut?.[2]}`);
});

test("the header search closes when the focus is tabbed out of it", () => {
  assert.match(fs.readFileSync(path.join(src, "Find.svelte"), "utf8"), /onfocusout=\{[^\n]*!root\.contains\(e\.relatedTarget\)[^\n]*close\(\)/);
});

test("Home shows the load as one line of numbers, not donut gauges", () => {
  const s = fs.readFileSync(path.join(src, "HomeStatus.svelte"), "utf8");
  assert.ok(!/class="ring"|stroke-dasharray/.test(s), "donut gauges are back");
  assert.match(s, /data-home-status/);                              // row 13: the status is one line in the tab bar
  assert.ok(!/<Meter /.test(s), "the status is a line, not a panel of meters");
  assert.ok(!/stroke-dasharray/.test(fs.readFileSync(path.join(src, "panels", "Status.svelte"), "utf8")), "Server status donuts are back");
});

// one rule = one CSS block; an icon tile is a box of 32 px or more, centring its content, on the accent. A round avatar of
// initials is not one.
export function iconTiles(css) {
  // a class's rules are read together, its modifiers too (.fic + .fic.lab): a tint in a modifier is still a tile (review 2)
  const byClass = new Map();
  for (const m of css.matchAll(/([^{}\n]+)\{([^{}]*)\}/g))
    for (const sel of m[1].split(",")) {
      const c = /^\s*\.([a-zA-Z][\w-]*)(\.[\w-]+)*\s*$/.exec(sel)?.[1];      // the class itself or a modifier of it, not a descendant
      if (c) byClass.set(c, (byClass.get(c) || "") + ";" + m[2]);
    }
  const out = [];
  for (const [c, body] of byClass) {
    const tile = /place-items: center/.test(body) && /width: (2[4-9]|[3-9]\d)px/.test(body) && /background: var\(--accent(-soft)?\)/.test(body) && !/border-radius: (50%|var\(--r-pill\))/.test(body);
    if (tile) out.push(`.${c}`);
  }
  return out;
}

test("the tile check finds a planted tile (it can fail)", () => {
  assert.deepEqual(iconTiles(".ico { width: 42px; height: 42px; display: grid; place-items: center; background: var(--accent-soft); }"), [".ico"]);
  assert.deepEqual(iconTiles(".av { width: 42px; display: grid; place-items: center; background: var(--accent-soft); border-radius: 50%; }"), []);
  assert.deepEqual(iconTiles(".fic { width: 36px; display: grid; place-items: center; background: var(--panel-2); }\n.fic.lab { background: var(--accent-soft); }"), [".fic"]);
});

test("no coloured icon tile: an icon sits on the surface, colour is for state and the accent's own controls", () => {
  const bad = [];
  for (const f of files) for (const t of iconTiles(fs.readFileSync(f, "utf8"))) bad.push(`${path.relative(src, f)}: ${t}`);
  assert.deepEqual(bad, []);
});

test("no heavy 800/900 weights (the faces stop at 700) and no ring gauge outside the lab timer", () => {
  const heavy = [], rings = [];
  for (const f of files) {
    const t = fs.readFileSync(f, "utf8"), rel = path.relative(src, f);
    if (/font-weight:\s*(800|900)|font:\s*(800|900)\b/.test(t)) heavy.push(rel);
    if (/stroke-dasharray="\{[^"]*\}"/.test(t) && /<circle/.test(t) && !/Timing\.svelte$|Workbook\.svelte$|Canvas\.svelte$/.test(rel)) rings.push(rel);
  }
  assert.deepEqual(heavy, []);
  assert.deepEqual(rings, []);
});

test("no label is set in capitals with wide spacing", () => {
  const bad = files.filter((f) => /text-transform:\s*uppercase/.test(fs.readFileSync(f, "utf8"))).map((f) => path.relative(src, f));
  assert.deepEqual(bad, []);
});

// F53 review: a field's edge is a control boundary (WCAG 1.4.11, 3:1): inputs, selects and text areas are edged with
// --border-control, never with the faint card lines --border / --border-strong.
export function faintFields(css) {
  const out = [];
  for (const m of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const sel = m[1].trim().split("\n").pop().trim();
    if (!/(^|[\s,>.(])(input|select|textarea)\b/.test(sel) || /type=["']?(checkbox|radio|range|file)/.test(sel)) continue;
    if (/border(?:-color)?:[^;]*var\(--border(-strong)?\)/.test(m[2])) out.push(sel);
  }
  return out;
}
test("the field-edge check finds a planted faint field (it can fail)", () => {
  assert.deepEqual(faintFields(".x input { border: 1px solid var(--border); }"), [".x input"]);
  assert.deepEqual(faintFields(".x input { border: 1px solid var(--border-control); }"), []);
});
// Review 2: the classes a component puts on its fields (and on a label that wraps a borderless field) are fields too.
export function fieldClasses(markup) {
  const out = new Set();
  for (const m of markup.matchAll(/<(input|select|textarea)\b[^>]*?\bclass="([^"{]+)"/g)) for (const c of m[2].split(/\s+/)) if (c) out.add(c);
  for (const m of markup.matchAll(/<label\b[^>]*?\bclass="([^"{]+)"[^>]*>((?:(?!<\/label>)[\s\S]){0,400}?)<(input|select|textarea)\b([^>]*)>/g))
    if (!/\bhidden\b|type="(file|checkbox|radio)"/.test(m[4])) for (const c of m[1].split(/\s+/)) if (c) out.add(c);   // a drop zone around a hidden file input is not a field
  return out;
}
export function faintClassRules(css, classes) {
  const out = [];
  for (const m of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const sel = m[1].trim().split("\n").pop().trim();
    if ([...classes].some((c) => new RegExp(`\\.${c}(?![\\w-])`).test(sel)) && /border(?:-color)?:[^;]*var\(--border(-strong)?\)/.test(m[2])) out.push(sel);
  }
  return out;
}
test("the field-class check finds a planted faint field (it can fail)", () => {
  const cls = fieldClasses('<input class="mac" /><label class="tsearch"><i></i><input /></label>');
  assert.deepEqual([...cls].sort(), ["mac", "tsearch"]);
  assert.deepEqual(faintClassRules(".mac { border: 1px solid var(--border) }", cls), [".mac"]);
});
test("no field is edged with a faint card line (F53, WCAG 1.4.11)", () => {
  const bad = [];
  for (const f of files) {
    const t = fs.readFileSync(f, "utf8");
    for (const x of faintFields(t)) bad.push(`${path.relative(src, f)}: ${x}`);
    if (f.endsWith(".svelte")) for (const x of faintClassRules(t, fieldClasses(t))) bad.push(`${path.relative(src, f)}: ${x}`);
  }
  assert.deepEqual(bad, []);
});

test("review: the console's strip is a solid tested pair, not a see-through veil over the scheme", () => {
  const rule = /\.strip \{([^}]*)\}/.exec(fs.readFileSync(path.join(src, "ConsoleBar.svelte"), "utf8"))[1];
  assert.match(rule, /background: var\(--panel\)/); assert.match(rule, /color: var\(--text\)/);
});

test("review: the meter's track edge is a control line (3:1), and stale values are not faded below contrast", () => {
  const css = fs.readFileSync(path.join(src, "ds", "ds.css"), "utf8");
  assert.match(/\.ds-meter \.track \{([^}]*)\}/.exec(css)[1], /var\(--border-control\)/);
  assert.ok(!/section\.old \{ opacity/.test(fs.readFileSync(path.join(src, "HomeStatus.svelte"), "utf8")));
});

test("F48 review: no hand-rolled modal: every popup is the native dialog (focus kept, page inert, one scrim)", () => {
  const bad = [];
  for (const f of files) {
    const t = fs.readFileSync(f, "utf8"), rel = path.relative(src, f);
    if (/aria-modal="true"/.test(t) && !/TopoMaps\.svelte$/.test(rel)) bad.push(`${rel}: aria-modal`);      // TopoMaps: its in-panel Save/Discard/Keep (F72), B7
    if (/position: fixed; inset: 0;[^}]*background/.test(t)) bad.push(`${rel}: a fixed full-page veil`);
    if (/Yes, go ahead/.test(t)) bad.push(`${rel}: an embedded confirmation card`);
  }
  assert.deepEqual(bad, []);
});

test("a popup opened by a part of the lab keeps Escape and Delete, even when its focus was lost", () => {
  const app = fs.readFileSync(path.join(src, "App.svelte"), "utf8"), keys = app.slice(app.indexOf("function keydown(e)"));
  const guard = keys.indexOf('document.querySelector("dialog[open]")');
  assert.ok(guard > 0 && guard < keys.indexOf('e.key === "Delete"'), "asked before any of the lab's own keys");
});

test("a console opened beside another sends no Enter into it: only a silent one is woken, and never on a reconnect", () => {
  const con = fs.readFileSync(path.join(src, "Console.svelte"), "utf8");
  assert.equal(con.split('encode("\\r")').length, 2, "one place sends it");
  assert.match(con, /if \(enter && mode === "console"\) setTimeout\(\(\) => \{ if \(ws === sock && outAt < opened\)/);
  assert.match(con, /term\.reset\(\); connect\(false\)/);
});

test("a list opens at what is chosen on the drawing", () => {
  const l = fs.readFileSync(path.join(src, "LabList.svelte"), "utf8");
  assert.match(l, /import \{ onMount, untrack, tick as drawn \} from "svelte"/);
  assert.match(l, /querySelector\("tr\.on"\)\?\.scrollIntoView/);
});

test("a download never takes the page away from the lab: the inventory's answer does not say it is a file, so its link does", () => {
  const a = fs.readFileSync(path.join(src, "panels", "Automation.svelte"), "utf8");
  assert.match(a, /download="inventory\.ini" href=\{lurl\(labPath, "\/inventory\?format=ansible"\)\}/);
});

// The reader of 12-19: selecting a device, or somebody sharing a console, gave the keyboard to a console nobody asked for.
test("a console takes the keyboard only when somebody opened or pressed it", () => {
  const read = (f) => fs.readFileSync(path.join(src, f), "utf8"), app = read("App.svelte");
  for (const f of ["Console.svelte", "L6bScreen.svelte"]) {
    const effects = read(f).match(/\$effect\(\(\) => \{[^\n]*focus\(\)[^\n]*/g) || [];
    assert.equal(effects.length, 1, f);
    assert.match(effects[0], /grab && grab !== given\) \{ given = grab; if \(active/, f);       // asked while it is off counts as used
    assert.match(effects[0], /closest\?\.\("input, textarea, select"\)/, f);
  }
  const shares = app.slice(app.indexOf("async function sharesPoll"), app.indexOf("function closeConsole"));
  assert.ok(!shares.includes("showConsole("), "a shared console never comes forward by itself");
  assert.equal((app.match(/asked = \{/g) || []).length, 1, "one place asks: showConsole");
});

test("an account being saved is not closed or swapped under the save", () => {
  assert.match(fs.readFileSync(path.join(src, "admin/Users.svelte"), "utf8"), /const ask = \(then\) => !busy && /);
});

test("a delete question that comes late never opens in another lab", () => {
  const app = fs.readFileSync(path.join(src, "App.svelte"), "utf8"), q = app.slice(app.indexOf("const open = (lose"), app.indexOf("askLater(", app.indexOf("const open = (lose")));
  assert.match(q, /if \(mine !== visit\) return;/);
});

test("NAT cloud is in Settings too, with no lab open", () => {
  assert.match(fs.readFileSync(path.join(src, "Settings.svelte"), "utf8"), /\["natcloud", "NAT cloud", Cloud\]/);
});

test("traffic never makes a cable look dashed (owner, 12-19): streaks far apart on the solid wire, none where devices nearly touch", async () => {
  const { streaks, STREAK_LEN, FLOW_TIERS } = await import("../src/lib/symbols.js");
  for (const len of [110, 200, 400, 900, 3000]) {
    const st = streaks(len, 150, 36), free = st.to - st.from;
    assert.ok(free / st.at.length >= 170 || st.at.length === 1, `${len}: ${st.at.length}`);
    assert.ok(STREAK_LEN * st.tail <= free * 0.71 && Math.abs(st.dur - Math.max(0.6, free / 150)) < 1e-9 && Math.abs(st.dur * st.speed - free) < 1e-9);
    assert.ok(st.at.every((a) => a <= 0 && a > -st.dur));
  }
  assert.ok(streaks(120, FLOW_TIERS[2], 36).dur >= 0.6 && streaks(97, FLOW_TIERS[2], 36).dur >= 0.6, "a short busy cable glides, it does not blink");
  assert.equal(streaks(90, 150, 36), null);
  assert.equal(streaks(400, null, 36), null);
  assert.ok(FLOW_TIERS[0] >= 60, "not slow");
});
