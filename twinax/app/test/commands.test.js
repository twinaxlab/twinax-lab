import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { build, aimed, REQUIRED, MENUS, PLACES, TOOLS, HERE, ACCOUNT, KEYS } from "../src/lib/commands.js";

function ctx(over = {}) {
  const calls = [];
  const c = {
    calls, role: "admin", lab: { nodes: { 1: { id: 1, name: "PC1" } }, networks: {}, texts: {} }, selection: [],
    running: new Set(), layout: { palette: false, side: true, sideTab: "console", grid: true, snap: true, labels: true },
    send: (op) => calls.push(["send", op]), open: (d, a) => calls.push(["open", d, a]), act: (k, a) => calls.push(["act", k, a]),
    setLayout: (p) => calls.push(["layout", p]), canvas: { fitAll: () => calls.push(["fit"]), zoomTo: (k) => calls.push(["zoom", k]), zoomNow: () => 1 },
    ...over,
  };
  return c;
}

test("every feature in the design's feature map has a command", () => {
  const ids = new Set(build(ctx()).map((c) => c.id));
  const missing = REQUIRED.filter((id) => !ids.has(id));
  assert.deepEqual(missing, []);
});

test("every lab-wide command has one main place: one of the four menus or one named place (Duet's map, 2026-12-19)", () => {
  assert.deepEqual(MENUS, ["Lab", "Configs", "View", "Tools"]);
  for (const c of build(ctx()).filter((x) => !x.scope)) assert.ok(MENUS.includes(c.menu) || PLACES[c.menu], `${c.id} has no place`);
  for (const m of MENUS) assert.ok(build(ctx()).filter((c) => c.menu === m).length <= 14, `${m} is too long a menu`);
});

test("no command id appears twice, and no device or cable command is copied into a menu of the lab", () => {
  const list = build(ctx()), ids = list.map((c) => c.id);
  assert.deepEqual(ids.filter((id, i) => ids.indexOf(id) !== i), []);
  assert.deepEqual(list.filter((c) => c.scope && c.menu).map((c) => c.id), []);
  assert.deepEqual(ids.filter((id) => id.startsWith("device.")), []);
});

test("the tool row and the empty spot's menu are made of commands of the lab; the spot offers only what is put there", () => {
  const list = build(ctx());
  for (const id of [...TOOLS.flatMap((t) => [t.id, ...(t.more || [])]), ...HERE]) assert.equal(list.find((c) => c.id === id)?.menu, "Drawing", id);
  assert.ok(HERE.every((id) => id.startsWith("insert.") && id !== "insert.cable"));
  const row = fs.readFileSync(new URL("../src/DrawTools.svelte", import.meta.url), "utf8"), top = fs.readFileSync(new URL("../src/TopBar.svelte", import.meta.url), "utf8");
  for (const c of list.filter((x) => x.menu === "Drawing" && !x.id.startsWith("view.") && !x.id.startsWith("insert."))) assert.ok(row.includes(`"${c.id}"`), `${c.id} has no button in the tool row`);
  for (const c of list.filter((x) => x.menu === "Header")) assert.ok(top.includes(`"${c.id}"`), `${c.id} has no button in the header`);
});

test("D2: only Undo and Redo carry a key hint (a new shortcut fails the build)", () => {
  assert.deepEqual(build(ctx()).filter((c) => c.keys).map((c) => [c.id, c.keys]), [["edit.undo", "Ctrl+Z"], ["edit.redo", "Ctrl+Y"]]);
  assert.deepEqual(Object.keys(KEYS).sort(), ["edit.redo", "edit.undo"]);
  assert.ok(!build(ctx()).some((c) => c.id === "help.shortcuts"));
});

test("D2: Undo and Redo name their step, are disabled with a reason on a fresh lab", () => {
  const by = Object.fromEntries(build(ctx()).map((x) => [x.id, x]));
  assert.equal(by["edit.undo"].title(ctx({ undoKind: "move" })), "Undo move");
  assert.equal(by["edit.redo"].title(ctx({ redoKind: null })), "Redo");
  assert.equal(by["edit.undo"].enabled(ctx({ canUndo: false })), "nothing to undo");
  assert.equal(by["edit.redo"].enabled(ctx({ canRedo: false })), "nothing to redo");
  assert.equal(by["edit.undo"].enabled(ctx({ canUndo: true })), true);
});

test("the search runs a device's own command on what is selected, and never without a target", () => {
  const get = (c, id) => build(c).find((x) => x.id === id), why = (c, id) => aimed(get(c, id), c).why;
  const none = ctx();
  assert.equal(why(none, "node.wipe"), "select a device first");
  assert.equal(aimed(get(none, "node.wipe"), none).target, undefined);       // node.wipe reads n.name: never called without one
  const one = ctx({ selection: ["n:1"] }), hit = aimed(get(one, "node.wipe"), one);
  assert.deepEqual([hit.why, hit.target.id], ["", 1]);
  get(one, "node.wipe").run(one, hit.target);
  assert.equal(one.calls[0][0], "open");
  assert.match(one.calls[0][2].text, /PC1/);
  const two = ctx({ selection: ["n:1", "n:2"], lab: { nodes: { 1: { id: 1, name: "PC1" }, 2: { id: 2, name: "PC2" } }, networks: {}, texts: {} } });
  assert.equal(why(two, "node.wipe"), "select one device");
  const start = aimed(get(two, "node.start"), two);                          // start and stop act on the whole selection
  assert.equal(start.why, "");
  get(two, "node.start").run(two, start.target);
  assert.deepEqual(two.calls[0], ["send", { op: "start", nodes: [1, 2] }]);
  assert.equal(why(ctx({ selection: ["n:9"] }), "node.rename"), "select a device first");                // deleted by another user: no target
  const run1 = ctx({ selection: ["n:1"], running: new Set([1]) });
  assert.deepEqual([why(run1, "node.start"), why(run1, "node.stop")], ["already running", ""]);
  assert.notEqual(why(ctx({ role: "user", selection: ["n:1"] }), "node.rename"), "");
  const link = { id: "a", a: { node: 1, iface: 0 }, b: { node: 2, iface: 0 } }, cable = ctx({ selection: ["l:a"], links: [link], capturing: () => false, linkUp: () => true, linkPulled: () => false });
  assert.equal(aimed(get(cable, "link.quality"), cable).target, link);
  assert.equal(why(cable, "node.wipe"), "select a device first");
});

test("no chat command (product rule) and one Sign out", () => {
  const ids = build(ctx()).map((c) => c.id);
  assert.ok(!ids.some((id) => /chat/.test(id)));
  assert.deepEqual(ids.filter((id) => id.endsWith("signout")), ["file.signout"]);
});

test("role user: edits are disabled with a reason, running is allowed", () => {
  const list = build(ctx({ role: "user" }));
  const by = Object.fromEntries(list.map((c) => [c.id, c]));
  const c = ctx({ role: "user" });
  assert.equal(typeof by["insert.text"].enabled(c), "string");
  assert.equal(typeof by["file.new"].enabled(c), "string");
  assert.equal(by["file.new"].enabled(ctx()), true);
  assert.equal(by["lab.startall"].enabled(c), true);
  assert.equal(typeof by["lab.exportconfigs"].enabled(c), "string");           // it rewrites saved configs (audit 12-13, D2-08)
  assert.equal(by["lab.exportconfigs"].enabled(ctx()), true);
});

test("running a command calls through the context", () => {
  const c = ctx();
  const by = Object.fromEntries(build(c).map((x) => [x.id, x]));
  by["view.fit"].run(c);
  by["lab.startall"].run(c);
  by["lab.history"].run(c);
  assert.deepEqual(c.calls[0], ["fit"]);
  assert.deepEqual(c.calls[1], ["send", { op: "start", all: true }]);
  assert.equal(c.calls[2][0], "open");
});

test("F37/F68: one home per function: no two commands do the same thing (Screenshot = Export picture, Push after boot = Push)", () => {
  const list = build(ctx()), node = { id: 1, name: "PC1" }, link = { id: "l1", a: { node: 1, iface: 0 }, b: { node: 2, iface: 0 } };
  const effect = new Map();
  for (const c of list) {
    const k = ctx();
    c.run(k, c.scope === "link" ? link : node);
    const sig = JSON.stringify(k.calls, (key, v) => (typeof v === "function" ? String(v) : v));
    effect.set(sig, [...(effect.get(sig) || []), c.id]);
  }
  const twins = [...effect.values()].filter((ids) => ids.length > 1);
  assert.deepEqual(twins, []);
  assert.ok(!list.some((c) => ["file.screenshot", "node.pushboot"].includes(c.id)));
});

test("audit M39: every role can change its own password from the account menu, with no lab open", () => {
  for (const role of ["admin", "editor", "user"]) {
    const c = ctx({ role, lab: null });
    const by = Object.fromEntries(build(c).map((x) => [x.id, x]));
    const pw = by["file.password"];
    assert.equal(pw.menu, ACCOUNT, role);
    assert.equal(pw.needsLab, false, role);
    assert.notEqual(typeof (pw.enabled ? pw.enabled(c) : true), "string", role);
    pw.run(c);
    assert.deepEqual(c.calls.at(-1), ["act", "password", undefined], role);
  }
});

test("Move labs here: on the Labs page, no lab needed, opens its Settings page, for an administrator only", () => {
  const c = ctx({ lab: null }), cmd = build(c).find((x) => x.id === "file.movein");
  assert.equal(cmd.menu, "Labs");
  assert.equal(cmd.needsLab, false);
  assert.equal(cmd.icon, "arrow-down-to-line");
  assert.equal(cmd.enabled(c), true);
  cmd.run(c);
  assert.deepEqual(c.calls, [["open", "settings", { tab: "movein" }]]);
  assert.equal(cmd.enabled(ctx({ role: "user" })), "an administrator moves labs here");
  assert.deepEqual(["admin", "editor", "user"].map((role) => cmd.visible(ctx({ role }))), [true, false, false]);   // row 50: not shown to who cannot
});

test("a device's menu: its console first, then its power; what loses something stands last (owner 12-20)", () => {
  const ids = build(ctx()).filter((c) => c.scope === "node").map((c) => c.id), at = (id) => ids.indexOf(id);
  assert.equal(ids[0], "node.console");
  assert.ok(at("node.start") < at("node.stop") && at("node.stop") < at("node.reload") && at("node.reload") < at("node.config"));
  assert.deepEqual(ids.slice(-2), ["node.wipe", "node.delete"]);
});

test("the zoom buttons go to the next ten, from any zoom (first outside user, 12-20)", () => {
  const step = (id, now) => { const c = ctx(); let to; c.canvas = { zoomNow: () => now, zoomTo: (k) => (to = Math.round(k * 100)) }; build(c).find((x) => x.id === id).run(c); return to; };
  assert.deepEqual([0.96, 1, 1.2, 0.347].map((z) => step("view.zoomin", z)), [100, 110, 130, 40]);
  assert.deepEqual([0.96, 1, 1.2, 0.347].map((z) => step("view.zoomout", z)), [90, 90, 110, 30]);
});
