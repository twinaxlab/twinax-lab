// The search in a lab's header: devices first, then every command by its words.
import { test } from "node:test";
import assert from "node:assert/strict";
import { find, rank, PLACE } from "../src/lib/find.js";
import { build, MENUS, PLACES } from "../src/lib/commands.js";

const ctx = { role: "admin", lab: { nodes: { 1: { id: 1, name: "PC1", type: "vpcs" } }, networks: {}, texts: {} }, selection: ["n:1"], running: new Set([1]), busy: new Set(), layout: { side: true, sideTab: "console" }, capturing: () => false };
const commands = build(ctx), nodes = [{ id: 1, name: "PC1", template: "vpcs" }, { id: 2, name: "R10", template: "vios" }, { id: 3, name: "R2", template: "vios" }];
const typeOf = (n) => ({ vpcs: "Virtual PC", vios: "Cisco vIOS Router" })[n.template];
const ask = (q, most) => find(q, { nodes, typeOf, commands, ctx }, most);

test("the start of a name comes before a word inside it, before letters in the middle", () => {
  assert.deepEqual([rank("Start all", "sta"), rank("Start all", "all"), rank("Restart", "start"), rank("Stop", "x")], [0, 1, 2, -1]);
});

test("a device is found by its name and by its type, in counting order, before the commands", () => {
  assert.equal(ask("pc1")[0].label, "PC1");
  assert.deepEqual(ask("cisco").filter((x) => x.kind === "device").map((x) => x.label), ["R2", "R10"]);
});

test("every command that can show is found by its own name, a device's own ones too", () => {
  assert.deepEqual([...MENUS, ...Object.keys(PLACES)].filter((m) => !PLACE[m]), []);
  const lost = commands.filter((c) => (c.scope ? c.scope === "node" && (!c.visible || c.visible(ctx, ctx.lab.nodes[1])) : !c.visible || c.visible(ctx))).filter((c) => !ask(c.label, 400).some((x) => x.id === c.id)).map((c) => c.id);
  assert.deepEqual(lost, []);
  const wipe = ask("wipe").find((x) => x.id === "node.wipe");
  assert.deepEqual([wipe.note, wipe.target.name, wipe.why], ["PC1", "PC1", ""]);                  // it says which device it works on
  const bare = { ...ctx, selection: [] }, none = find("wipe", { nodes, typeOf, commands: build(bare), ctx: bare }).find((x) => x.id === "node.wipe");
  assert.equal(none.why, "select a device first");
});

test("an empty search offers a few things to do and no device; many devices never push the commands out", () => {
  const first = ask("");
  assert.ok(first.length > 2 && first.every((x) => x.kind === "command"));
  const many = Array.from({ length: 60 }, (_, i) => ({ id: i, name: `start${i}`, template: "vpcs" }));
  const got = find("start", { nodes: many, typeOf, commands, ctx });
  assert.equal(got.length, 12);
  assert.ok(got.some((x) => x.id === "lab.startall"));
});
