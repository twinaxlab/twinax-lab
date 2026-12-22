// The popups (brief t2, rows 18, 19 and the three moves): what a popup may say, how wide it is, what it holds.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";

const src = (f) => fs.readFileSync(new URL(`../src/${f}`, import.meta.url), "utf8");
const dialogs = src("Dialogs.svelte");

// Row 18: a popup says an error, what is lost for good, or a format nobody can guess; never what the control above it does.
// Each file's count of hint and note lines may only fall. What each kept line is for is in docs/briefs/REPORT.md.
const KEPT = { "Dialogs.svelte": 7, "L6eSaveImage.svelte": 3, "L6fPictures.svelte": 0, "OpenLab.svelte": 0, "L6fLabDetails.svelte": 0, "L6eImageTools.svelte": 0,
  "admin/Cluster.svelte": 2, "admin/Users.svelte": 6, "panels/Automation.svelte": 1, "panels/Configs.svelte": 2, "panels/Git.svelte": 5,
  "panels/LabTimer.svelte": 1, "panels/Status.svelte": 2, "panels/Store.svelte": 1, "panels/Workbook.svelte": 4, "panels/Web.svelte": 0,
  "panels/Templates.svelte": 0, "panels/Timing.svelte": 0 };
test("row 18: a popup gains no line that only explains the control above it", () => {
  for (const [f, most] of Object.entries(KEPT)) {
    const n = src(f).split("\n").filter((l) => /hint=|ad-note|class="hint/.test(l)).length;
    assert.ok(n <= most, `${f}: ${n} hint or note lines, the kept list says ${most}`);
  }
});

// Row 19: every tab of a panel popup has a size chosen from what it holds (small, medium or large), never the same one for all.
test("row 19: each panel tab has its own size", () => {
  const panels = /const PANELS = \{([\s\S]*?)\n  \};/.exec(dialogs)[1];
  const views = [...panels.matchAll(/\["[^"]+", "([^"]+)"\]/g)].map((m) => m[1]).filter((v) => v !== "topomaps");
  const sizes = /const VIEW_SIZE = \{([\s\S]*?)\};/.exec(dialogs)[1];
  for (const v of views) assert.match(sizes, new RegExp(`"?${v}"?: "[sml]"`), `no size for the tab ${v}`);
  assert.ok(new Set([...sizes.matchAll(/: "([sml])"/g)].map((m) => m[1])).size >= 3, "small, medium and large are all used");
});

// Row 19 gap: a tab that holds only an empty state uses the narrowest width, not the small one.
test("row 19: an empty-state tab shrinks to xs, and xs is narrower than s", async () => {
  const { DIALOG_WIDTH } = await import("../src/ds/logic.js");
  assert.ok(DIALOG_WIDTH.xs < DIALOG_WIDTH.s);
  assert.match(dialogs, /empties > 0 && SHRINKS\.has\(view\) \? "xs"/);
  assert.match(dialogs, /k === "savepoints"\) return empties > 0 \? "xs"/);
});

// The tab leaves Shape; the groups, schedule and timer are one popup.
test("Shape has no Text tile; Groups, schedule and timer is one popup with the Timer as a tab", () => {
  const tools = /\{#each \[\["rect"[^\]]*\](?:, \[[^\]]*\])*\] as/.exec(dialogs)[0];
  assert.doesNotMatch(tools, /"text"/, "the Text tile is still in Shape");
  assert.match(dialogs, /schedule: \{ title: "Groups, schedule and timer", tabs: \[\["Groups", "groups"\], \["Schedule", "schedule"\], \["Timer", "timer"\]\] \}/);
});

// Row 22: the Store and the Logical topology say things through the shared Message; a fault there stays until closed.
test("row 22: Logical topology has no message style of its own; a Store fault has no timer", () => {
  const topo = src("panels/TopoMaps.svelte");
  assert.doesNotMatch(topo, /class="msg\b/, "its own message box is back");
  assert.match(topo, /<Message tone="warn" data-kept>/);
  const store = src("panels/Store.svelte");
  assert.match(store, /const say = \(m\) => tell\(m\.text, !!m\.bad\);/, "the Store speaks on the app's one message queue: a fault stays until it is closed");
  assert.doesNotMatch(store, /4500/);
});
