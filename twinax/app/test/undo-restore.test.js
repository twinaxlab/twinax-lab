// Review 2026-12-02: a delete that the confirmation says Ctrl+Z brings back must come back exactly: a text under its own
// id and data; a network with its id, place and every port that was on it. Replayed through the model as the server would.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { inverse } from "../src/lib/history.js";
import { applyOp } from "../src/lib/model.js";

const SAMPLE = JSON.parse(readFileSync(new URL("./sample.json", import.meta.url)));
const lab = () => structuredClone(SAMPLE);
const replay = (l, ops) => [].concat(ops).reduce((x, o) => applyOp(x, o), l);

test("a deleted text comes back with its id, name, type and data", () => {
  let l = applyOp(lab(), { op: "add_text", id: 7, name: "zone", type: "square", data: "PGRpdj48L2Rpdj4=" });
  const del = { op: "delete_text", id: 7 }, inv = inverse(l, del);
  assert.deepEqual(inv, { op: "add_text", id: 7, name: "zone", type: "square", data: "PGRpdj48L2Rpdj4=" });
  const back = replay(applyOp(l, del), inv);
  assert.deepEqual(back.texts["7"], l.texts["7"]);
});

test("a deleted network comes back with its id and every port that was on it", () => {
  const before = lab();
  const net = Object.values(before.networks).find((w) => Number(w.visibility) !== 0);
  assert.ok(net, "sample has a visible network");
  const del = { op: "delete_network", id: net.id }, inv = inverse(before, del);
  assert.ok(Array.isArray(inv) && inv[0].op === "add_network" && inv[0].id === net.id);
  const back = replay(applyOp(structuredClone(before), del), inv);
  assert.deepEqual(back.networks[String(net.id)], before.networks[String(net.id)]);
  for (const [id, n] of Object.entries(before.nodes)) assert.deepEqual(back.nodes[id].interfaces, n.interfaces, `ports of node ${id}`);
});

test("a node delete has no inverse: the confirmation must not promise Ctrl+Z", () => {
  assert.equal(inverse(lab(), { op: "delete_node", id: 1 }), null);
  const src = readFileSync(new URL("../src/App.svelte", import.meta.url), "utf8");
  assert.ok(/cannot be undone/.test(src) && /inverse\(lab, o\)/.test(src), "the confirmation's promise is not computed from the history's inverses");
});
