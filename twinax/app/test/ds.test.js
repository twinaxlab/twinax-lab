import { test } from "node:test";
import assert from "node:assert/strict";
import { mayClose, nextIndex, firstFocus, FOCUS_ORDER } from "../src/ds/logic.js";

test("a popup closes only when its guard allows it; a failing guard keeps it open (F72)", async () => {
  assert.equal(await mayClose(null), true);
  assert.equal(await mayClose(() => true), true);
  assert.equal(await mayClose(() => undefined), true);
  assert.equal(await mayClose(() => false), false);
  assert.equal(await mayClose(async () => false), false);
  assert.equal(await mayClose(() => { throw new Error("save failed"); }), false);
});

test("arrow keys wrap; Home and End jump; other keys stay", () => {
  assert.equal(nextIndex("ArrowRight", 2, 3), 0);
  assert.equal(nextIndex("ArrowLeft", 0, 3), 2);
  assert.equal(nextIndex("Home", 2, 3), 0);
  assert.equal(nextIndex("End", 0, 3), 2);
  assert.equal(nextIndex("ArrowDown", 0, 3), 0);
  assert.equal(nextIndex("ArrowDown", 0, 3, true), 1);
  assert.equal(nextIndex("a", 1, 3), 1);
  assert.equal(nextIndex("ArrowRight", 0, 0), -1);
});

test("a popup focuses its first field, never the close button", () => {
  const root = (found) => ({ querySelector: (sel) => found[sel] || null });
  assert.equal(firstFocus(root({ [FOCUS_ORDER[2]]: "name", [FOCUS_ORDER[6]]: "ok" })), "name");
  assert.equal(firstFocus(root({ "[autofocus]": "x", [FOCUS_ORDER[2]]: "name" })), "x");
  assert.equal(firstFocus(root({ [FOCUS_ORDER[6]]: "ok" })), "ok");
  assert.equal(firstFocus(root({ "[role=tab][aria-selected=true]": "the open tab", [FOCUS_ORDER[6]]: "the first tab" })), "the open tab");
  assert.equal(firstFocus(root({})), null);
  // a confirmation that is not destructive marks its main button; a destructive one marks nothing, so Cancel is first (F46)
  assert.equal(firstFocus(root({ "[data-focus]": "open", [FOCUS_ORDER[6]]: "cancel" })), "open");
  for (const i of [2, 6]) assert.ok(FOCUS_ORDER[i].includes(":not([hidden], [hidden] *)"), "a field in a part that is not shown cannot take it");
  assert.ok(FOCUS_ORDER.every((s) => !s.includes("data-ds-close]") || s.includes(":not([data-ds-close])")));
});

test("review: a meter without a value is not a meter (ARIA needs aria-valuenow); a value is clamped and rounded", async () => {
  const { meterOf } = await import("../src/ds/logic.js");
  const u = meterOf("CPU", null);
  assert.equal(u.attrs.role, "group"); assert.match(u.attrs["aria-label"], /unknown/); assert.equal(u.text, "–");
  const k = meterOf("CPU", 104.6);
  assert.equal(k.attrs.role, "meter"); assert.equal(k.attrs["aria-valuenow"], 100); assert.equal(k.text, "100 %");
  assert.equal(meterOf("RAM", NaN).value, null);
});

test("review 2: a state chip never wraps", async () => {
  const fs = await import("node:fs");
  const css = fs.readFileSync(new URL("../src/ds/ds.css", import.meta.url), "utf8");
  assert.match(/\.ds-chip \{([^}]*)\}/.exec(css)[1], /white-space: nowrap/);
});

test("review 2: a popup opened from a menu row gives the focus back to the menu's button when the row is gone", async () => {
  const { focusBackTo } = await import("../src/ds/logic.js");
  const trigger = { name: "File" };
  const wrap = { parentElement: null, querySelector: () => null };
  const menuWrap = { parentElement: wrap, querySelector: (q) => (q === ":scope > [aria-haspopup]" ? trigger : null) };
  const drop = { parentElement: menuWrap, querySelector: () => null };
  const row = { parentElement: drop, querySelector: () => null };
  assert.equal(focusBackTo(row), trigger);
  assert.equal(focusBackTo({ parentElement: null }), null);
});
