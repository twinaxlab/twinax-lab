// Review 2026-12-02: two parallel cables between the same devices are styled apart (the key is the cable's own identity);
// styles saved under the old pair key still draw; a style change is one undo step that restores what was shown.
import { test } from "node:test";
import assert from "node:assert/strict";
import { styleKey, styleFor, applyStyleEvent } from "../src/lib/linkstyles.js";
import { links } from "../src/lib/model.js";
import { inverse } from "../src/lib/history.js";

const lab = { nodes: { 1: { id: 1, name: "A", interfaces: { 0: { name: "g0", network_id: 5 }, 1: { name: "g1", network_id: 6 }, 2: { name: "g2", network_id: 7 } } },
                       2: { id: 2, name: "B", interfaces: { 0: { name: "g0", network_id: 5 }, 1: { name: "g1", network_id: 6 } } } },
  networks: { 5: { id: 5, visibility: 0 }, 6: { id: 6, visibility: 0 }, 7: { id: 7, visibility: 1, name: "LAN" } }, texts: {} };

test("parallel cables have their own keys; a port on a network has its own", () => {
  const ls = links(lab), keys = ls.map(styleKey);
  assert.deepEqual(keys.sort(), ["network5", "network6", "node1:2|network7"]);
  const styles = { network5: { color: "#e11d48" } };
  const [c5, c6] = [ls.find((l) => l.network === 5), ls.find((l) => l.network === 6)];
  assert.equal(styleFor(styles, c5).color, "#e11d48");
  assert.deepEqual(styleFor(styles, c6), {}, "styling one cable styled its parallel one");
});

test("a style saved under the old pair key still draws on both cables until it is moved", () => {
  const ls = links(lab), old = { "node2|node1": { color: "#111111" }, "network7|node1": { color: "#222222" } };
  for (const l of ls.filter((x) => x.b.node !== undefined)) assert.equal(styleFor(old, l).color, "#111111");
  assert.equal(styleFor(old, ls.find((l) => l.b.network === 7)).color, "#222222");
});

test("a style change is one undo step back to what the cable showed; events from anyone update the map", () => {
  const op = { op: "link_style", key: "network5", style: { color: "#e11d48" }, was: { color: "#111111" } };
  assert.deepEqual(inverse(lab, op), { op: "link_style", key: "network5", style: { color: "#111111" }, was: { color: "#e11d48" } });
  assert.deepEqual(applyStyleEvent({ a: 1 }, { key: "network5", style: {}, styles: { network6: { width: 2 } } }), { network6: { width: 2 } });
  assert.deepEqual(applyStyleEvent({ network5: { width: 1 } }, { key: "network5", style: {} }), {});
});

test("a cable with a deleted one's number does not take its look (Duet B-326)", () => {
  const c5 = links(lab).find((l) => l.network === 5), own = { color: "#e11d48", ends: "1:0|2:0" };
  assert.equal(styleFor({ network5: own }, c5), own);
  assert.deepEqual(styleFor({ network5: { ...own, ends: "1:0|3:0" } }, c5), {});
  assert.equal(styleFor({ network5: { color: "#111111" } }, c5).color, "#111111");
});
