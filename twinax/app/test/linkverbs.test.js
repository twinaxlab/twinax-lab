import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { linkPath, rtOf, linkOf, stateOf, directions, profilePorts, roundTripMs } from "../src/lib/linkverbs.js";

const cable = { a: { node: 1, iface: 0 }, b: { node: 2, iface: 0 } };
const attach = { a: { node: 3, iface: 1 }, b: { network: 7 } };
const runtime = { links: [{ node: 1, iface: 0, up: true, link: { id: "l1-0", end: "a", state: "stopped", stopped: true, disconnected: { a: false, b: false } } },
                          { node: 3, iface: 1, up: false }] };

test("the verbs' paths", () => {
  assert.equal(linkPath("abc", "l1-0", "stop"), "/v1/labs/abc/links/l1-0/stop");
  assert.equal(linkPath("abc", "l1-0"), "/v1/labs/abc/links/l1-0");
});

test("a link's state comes from its object, else from the old interface state", () => {
  assert.equal(rtOf(runtime, cable).iface, 0);
  assert.equal(linkOf(runtime, cable).id, "l1-0");
  assert.equal(stateOf(runtime, cable), "stopped");
  assert.equal(stateOf(runtime, attach), "stopped");                  // an old suspend: interface down
  assert.equal(stateOf({ links: [] }, cable), "up");
});

test("directions: both by default, one end each; an attachment goes toward its device only, and says so", () => {
  assert.deepEqual(directions(cable, { a: "R1", b: "R2" }).map((d) => d.label), ["Both directions", "Toward R1", "Toward R2"]);
  assert.deepEqual(directions(attach, { a: "PC1" }), [{ id: "both", label: "Toward PC1" }]);
});

test("a profile lands on the ports of the chosen direction", () => {
  assert.deepEqual(profilePorts(cable), [{ node: 1, iface: 0 }, { node: 2, iface: 0 }]);
  assert.deepEqual(profilePorts(cable, "b"), [{ node: 2, iface: 0 }]);
  assert.deepEqual(profilePorts(attach), [{ node: 3, iface: 1 }]);
  assert.equal(roundTripMs({ delay_ms: 50 }), 100);
  assert.equal(roundTripMs({ delay_ms: 50 }, "a"), 50);
  // a cable to a network holds its values on its one port: paid one way (live 12-19: +50 ms, the popup said +100)
  assert.equal(roundTripMs({ delay_ms: 50 }, "both", attach), 50);
  assert.equal(roundTripMs({ delay_ms: 50 }, "both", cable), 100);
  const src = fs.readFileSync(new URL("../src/Dialogs.svelte", import.meta.url), "utf8");
  assert.match(src, /roundTripMs\(form, form\.dir, a\.link\)/);
});

import { formFor, changedFields } from "../src/lib/linkverbs.js";

test("the popup opens with what the link holds per direction (review 1, item 11)", () => {
  const lo = { conditioning: { a: { on: false, delay_ms: 30, corrupt_pct: 0 }, b: { on: true, delay_ms: 0, corrupt_pct: 5 } } };
  assert.equal(formFor(lo, {}, "b").values.corrupt_pct, 5);
  assert.equal(formFor(lo, {}, "a").values.delay_ms, 30);
  assert.equal(formFor(lo, {}, "a").on, false);                       // a link turned off shows its kept values
  assert.equal(formFor(lo, {}, "both").differ, true);
  assert.equal(formFor({}, { delay_ms: 40 }, "a").values.delay_ms, 40);  // never set through the link: the wire's value
  assert.equal(formFor({}, { delay_ms: 40 }, "a").on, true);
});

test("only what the user changed is sent", () => {
  const initial = { delay_ms: 30, jitter_ms: 0, loss_pct: 0, rate_kbit: 0, duplicate_pct: 0, reorder_pct: 0, corrupt_pct: 5 };
  assert.deepEqual(changedFields(initial, { ...initial, delay_ms: "35" }), { delay_ms: 35 });
  assert.deepEqual(changedFields(initial, { ...initial }), {});
});
