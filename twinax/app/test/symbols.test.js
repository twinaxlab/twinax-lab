import { test } from "node:test";
import assert from "node:assert/strict";
import { category, linkLook, flowOf, flowSpeed } from "../src/lib/symbols.js";

test("category from icon and template", () => {
  assert.equal(category({ icon: "Firewall-2D-FGT-S.svg", template: "fortinet" }), "firewall");
  assert.equal(category({ icon: "Router.png", template: "csr1000vng" }), "router");
  assert.equal(category({ icon: "Switch.png", template: "viosl2" }), "switch");
  assert.equal(category({ icon: "Desktop.png", template: "vpcs" }), "host");
  assert.equal(category({ icon: "Server.png", template: "linux" }), "server");
  assert.equal(category({ icon: "Docker.png", template: "docker" }), "server");
  assert.equal(category({ icon: "", template: "asav" }), "firewall");
  assert.equal(category({ icon: "weird.png", template: "unknown" }), "router");
});


test("link look follows real state", () => {
  const rt = { up: true, quality: { delay_ms: 50, jitter_ms: 0, loss_pct: 2, rate_kbit: 0 }, capturing: false };
  assert.deepEqual(linkLook(rt, 0, { quality: true, capture: true }), { state: "degraded", badge: "50 ms · 2%", capturing: false });
  assert.equal(linkLook({ ...rt, up: false }, 0, {}).state, "suspended");
  assert.equal(linkLook({ up: true, quality: { delay_ms: 0, loss_pct: 0, rate_kbit: 0 } }, 0, {}).state, "ok");
  assert.equal(linkLook({ up: true, quality: { rate_kbit: 100000 } }, 0, { quality: true }).badge, "100 Mbit/s");
  assert.equal(linkLook({ ...rt, capturing: true }, 0, { capture: true }).capturing, true);
  assert.equal(linkLook(null, 0, {}).state, "ok");
});

test("effect 1: a cable's traffic from the real counters, and its busier way", () => {
  const cable = { a: { node: 1, iface: 0 }, b: { node: 2, iface: 0 } }, toNet = { a: { node: 3, iface: 1 }, b: { network: 7 } };
  assert.deepEqual(flowOf(cable, { "1:0": { out: 50, in: 5 }, "2:0": { out: 5, in: 48 } }), { pps: 55, back: false });
  assert.deepEqual(flowOf(cable, { "2:0": { out: 30, in: 2 } }), { pps: 32, back: true });
  assert.deepEqual(flowOf(cable, { "1:0": { out: 1, in: 90 } }), { pps: 91, back: true });
  assert.deepEqual(flowOf(toNet, { "3:1": { out: 0, in: 12 } }), { pps: 12, back: true });
  assert.deepEqual(flowOf(cable, { "1:0": 40, "2:0": 2 }), { pps: 42, back: false });        // an older server: the sum, no way
  assert.deepEqual(flowOf(cable, {}), { pps: 0, back: false });
  // owner 12-24: a switch's own frames toward a host that does not answer (spanning tree every 2 s, keepalives) are no traffic
  assert.deepEqual(flowOf(cable, { "1:0": { out: 0, in: 0.6 } }), { pps: 0, back: true });
  assert.deepEqual(flowOf(cable, { "1:0": { out: 0.1, in: 1.2 } }), { pps: 0, back: true });
  assert.deepEqual(flowOf(cable, { "1:0": { out: 1, in: 1 } }), { pps: 2, back: false });                // a ping: both ways
  assert.deepEqual(flowOf(cable, { "1:0": { out: 5, in: 0 } }), { pps: 5, back: false });                // a one-way stream
});

test("effect 1: three speeds, faster with more traffic; none without", () => {
  assert.equal(flowSpeed(0), null);
  assert.ok(flowSpeed(5) < flowSpeed(100) && flowSpeed(100) < flowSpeed(5000));
});
