// Faults of the app audit, round 3: behaviour where it is a pure part (own test files); here the rule of a component that
// cannot be mounted without a browser, read from its source, beside its browser test in tests/ui_test.py (not run here).
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";

const src = (name) => fs.readFileSync(new URL(`../src/${name}`, import.meta.url), "utf8");
// the text from `marker` to the end of the block that follows it (the first line holding only `  });`)
const blockAfter = (s, marker) => {
  const i = s.indexOf(marker);
  assert.ok(i > 0, `${marker} is in the source`);
  return s.slice(i, s.indexOf("\n  });", i));
};

test("40: New lab waits for the opening and, when it fails, puts the buttons back and gives the reason in the popup", () => {
  const d = src("Dialogs.svelte"), a = src("App.svelte");
  const create = d.slice(d.indexOf("async function createLab()"), d.indexOf("// ------", d.indexOf("async function createLab()")));
  assert.match(create, /await act\("openlab"/, "the opening is awaited");
  assert.match(create, /busy = false/, "busy is put back when it fails");
  const open = a.slice(a.indexOf('case "openlab"'), a.indexOf('case "close"'));
  assert.match(open, /return e\.message/, "App answers its caller with the reason when the opening failed");
});

test("41: the Every day fields keep what is typed through the page's 3 s reads, until Save stores it", () => {
  const s = src("admin/Backups.svelte");
  const load = s.slice(s.indexOf("async function load()"), s.indexOf("let off = $state"));
  assert.match(load, /if \(!schedDirty\) sched = \{ \.\.\.d\.schedule \}/, "the read leaves a typed schedule alone");
  assert.match(s, /<input type="time" bind:value=\{sched\.daily_at\} oninput=\{\(\) => \(schedDirty = true\)\}/);
  assert.match(s, /<input type="number"[^>]*bind:value=\{sched\.keep\}[^>]*oninput=\{\(\) => \(schedDirty = true\)\}/);
  assert.match(s, /post\("\/manage\/backups\/schedule", sched\)[^)]*schedDirty = false|schedDirty = false[^;]*;\s*\}/, "stored: the fields follow the server again");
});

test("43: the workbook editor asks before Escape or a click outside drops what was typed, and only while there is something typed", () => {
  const w = src("panels/Workbook.svelte"), d = src("Dialogs.svelte");
  assert.match(w, /let \{ view = "workbook", labPath, confirm = \(\) => \{\}, setGuard = \(\) => \{\} \} = \$props\(\)/);
  assert.match(w, /setGuard\(edit && changed\(\) \? \(\) => new Promise\(\(done\) => confirm\("Discard the changes to the workbook\?"/);
  assert.match(w, /return \(\) => setGuard\(null\)/);
  assert.match(d, /<PWorkbook \{view\} \{labPath\} \{setGuard\} confirm=\{pconfirm\} \/>/);
});

test("58: Enter pressed twice in Take a save point sends one request (takePoint itself looks at busy, not only the button)", () => {
  const d = src("Dialogs.svelte");
  const f = d.slice(d.indexOf("async function takePoint()"), d.indexOf("function restorePoint"));
  assert.match(f, /async function takePoint\(\) \{\s*if \(busy\) return;[^\n]*\n\s*busy = true;/);
});

test("32: a question left set when its popup went (Escape during a save, the answer later) is cleared whenever the dialog changes", () => {
  const e = blockAfter(src("Dialogs.svelte"), "// one-time loading per dialog");
  // on a line of its own at the top of the effect, for every kind (the "images" and "panel" branches already did it for theirs)
  assert.match(e, /^    pask = null;/m, "the effect that runs for each dialog also drops the embedded question");
});

test("62: a save that was lost, then saved again, leaves one undo step", async () => {
  const { create } = await import("../src/lib/history.js");
  const h = create();
  const op = { op: "set_meta", attrs: { name: "B" } }, inv = { op: "set_meta", attrs: { name: "A" } };
  h.push(op, inv, "c1");                       // the first save: sent, its connection dropped
  h.push({ op: "move", node: 1, left: 1, top: 1 }, { op: "move", node: 1, left: 0, top: 0 }, "c0");
  assert.equal(h.drop(["c1"]), true);
  h.push(op, inv, "c2");                       // the same save again
  assert.deepEqual(h.undo(), inv);
  assert.deepEqual(h.undo().op, "move");
  assert.equal(h.undo(), null, "no third step: c1's was dropped");
  assert.equal(h.drop(["nope"]), false);
  h.push(op, inv);                             // a step without a cid (a drag, an undo) is never dropped
  assert.equal(h.drop(["c1", "c2"]), false);
  assert.equal(h.canUndo, true);
  const a = src("App.svelte");
  assert.match(a, /history\.push\(op, inv, cid\)/, "the step carries the id of its op");
  assert.match(a.slice(a.indexOf("function onLost"), a.indexOf("function onAck")), /history\.drop\(cids\)/, "a lost op's step goes");
});

test("56: the Backups page does not promise what a backup does not hold (linked lab folders, the devices' disks)", () => {
  const s = src("admin/Backups.svelte");
  assert.doesNotMatch(s, /dead server disk loses nothing/, "the devices' disks are in no copy to another machine");
  assert.match(s, /devices' disks are not in/, "said where a backup is described");
  // row 18: the page no longer promises "every lab" in a line of its own; the loss is said where a backup is described
  assert.doesNotMatch(s, /Every lab[^<]*(is|are) (in|kept)/, "no line promises every lab");
  assert.match(s, /A lab folder kept on another disk is only a pointer in it\./, "said where a backup is described");
  assert.match(s, /A lab folder kept on another disk is only a pointer in them\./, "and on the copy to another machine");
  assert.match(s, /<p[^>]*>[^<]*devices' disks are not in the copies, so a dead server disk loses them\./, "said on the copy to another machine");
});

test("61: a rename waiting for the server is drawn: the state App holds is raw, because structuredClone refuses a reactive lab", async () => {
  const { view, initState } = await import("../src/lib/model.js");
  const lab = { nodes: { 1: { id: 1, name: "R1", left: 1, top: 1, interfaces: {} } }, networks: {}, texts: {} };
  const s = { ...initState({ version: 1, lab }), pending: [{ cid: "c1", op: { op: "set_node", id: 1, attrs: { name: "Core" } } }] };
  assert.equal(view(s).nodes[1].name, "Core", "on a plain lab the new name is drawn at once");
  // what $state's deep proxy does to the lab: the copy throws, the pending rename is skipped, the old name stays on screen
  const reactive = { ...s, base: new Proxy(lab, {}) };
  assert.equal(view(reactive).nodes[1].name, "R1", "a proxy cannot be cloned (so the page must never hand view() one)");
  assert.match(src("App.svelte"), /let st = \$state\.raw\(null\);/, "App keeps the live state raw: it is replaced whole on each change, never edited inside");
});
