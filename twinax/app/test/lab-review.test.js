// What the review of the rebuilt lab screen found (12-19): each stays fixed.
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
const src = (f) => readFileSync(new URL(`../src/${f}`, import.meta.url), "utf8");

test("the machine a device is on, or was lost with, is always offered to an editor (it is started elsewhere from there)", () => {
  const line = src("Inspector.svelte").match(/const seen = \$derived\(([\s\S]*?)\);\n/)[1];
  const seen = (role, members, placed, node) => new Function("ctx", "members", "placed", "node", "gone", `return ${line}`)({ role }, members, placed, node, (id) => placed.moves?.[id]).map((m) => m.id);
  const ms = [{ id: "master", state: "healthy" }, { id: "b", state: "offline" }, { id: "c", state: "draining" }], n = { id: 4 };
  assert.deepEqual(seen("editor", ms, {}, n), ["master"]);                                             // nothing to do with it: a machine that is off is not shown
  assert.deepEqual(seen("editor", ms, { moves: { 4: { from_id: "b" } } }, n), ["master", "b"]);
  assert.deepEqual(seen("editor", ms, { where: { 4: "c" } }, n), ["master", "c"]);
  assert.deepEqual(seen("admin", ms, {}, n), ["master", "b", "c"]);
});

test("Reset lab: one at a time, said at its start and its end by the app, not by a popup that may be closed", () => {
  const app = src("App.svelte"), c = app.slice(app.indexOf('case "reset":'), app.indexOf('case "draw":'));
  assert.match(c, /if \(resetting\.has\(which\)\)[\s\S]*resetting\.add\(which\); say\("Resetting the lab"\)[\s\S]*finally \{ resetting\.delete\(which\); \}/);
  assert.match(src("Dialogs.svelte"), /onReset=\{\(o\) => \{ onClose\(\); act\("reset", o\); \}\}/);
});

test("a tool used from a list goes back to the drawing; a machine that answers is online", () => {
  const app = src("App.svelte");
  for (const k of ["text", "draw", "cable", "insert"]) assert.match(app, new RegExp(`case "${k}": \\{? ?shownAs = "topology";`), k);
  assert.match(src("HomeStatus.svelte"), /m\.answers \?\? m\.counted/);
  assert.match(app, /layout\.status !== false \|\| powerProgress \|\| job \|\| missing/);
});
