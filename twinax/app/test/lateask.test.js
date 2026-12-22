// App audit faults 42 and 57: a late question never takes a popup's place, and Delete pressed twice asks once.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { askLate, once } from "../src/lib/lateask.js";

const app = fs.readFileSync(new URL("../src/App.svelte", import.meta.url), "utf8");

test("42: a late question is shown when no popup is open, and said in a notice when one is (the popup stays)", () => {
  const args = { title: "Lab imported", text: "Imported as /x.yaml. Open it now?" };
  assert.deepEqual(askLate(null, args, "Imported as /x.yaml"), { dialog: { kind: "confirm", args }, notice: null });
  const open = { kind: "labdetails" };
  const r = askLate(open, args, "Imported as /x.yaml");
  assert.equal(r.dialog, open, "the open popup is kept as it is");
  assert.equal(r.notice, "Imported as /x.yaml");
});

test("42: App's import answers and the Delete question go through askLate, never straight into `dialog`", () => {
  const imp = app.slice(app.indexOf("async function importTopology("), app.indexOf("async function uploadLabFile(")) + app.slice(app.indexOf('case "import"'), app.indexOf('case "missingimages"'));
  assert.doesNotMatch(imp, /dialog = \{/);
  assert.equal((imp.match(/askLater\(/g) || []).length, 2, "both imports (a lab file, an archive)");
  const del = app.slice(app.indexOf("const open = (lose = \"\")"), app.indexOf("// No keyboard shortcuts"));
  assert.doesNotMatch(del, /\bdialog = \{/);
  assert.match(del, /askLater\(/);
  assert.match(app, /const r = askLate\(dialog, args, notice\);\s*dialog = r\.dialog;/);
});

test("57: Delete pressed again while its question is on its way is ignored; after the question it works again", () => {
  const g = once();
  assert.equal(g.enter(), true);
  assert.equal(g.enter(), false);
  assert.equal(g.enter(), false);
  g.leave();
  assert.equal(g.enter(), true);
});

test("57: deleteSelection takes the gate before it reads the save points and lets it go on every way out", () => {
  const del = app.slice(app.indexOf("function deleteSelection"), app.indexOf("// No keyboard shortcuts"));
  assert.match(del, /if \(!deleting\.enter\(\)\) return;/);
  assert.match(del, /deleting\.leave\(\)/);
});
