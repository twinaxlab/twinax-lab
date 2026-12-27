// Duet C-301: the settings of an Open vSwitch network threw while the panel was first drawn, before any effect had filled the
// form, for everybody who may edit. Drawn here by Svelte's own server renderer, which runs no effect either.
import { test } from "node:test";
import assert from "node:assert/strict";
import { createServer } from "vite";

test("the settings of an Open vSwitch network open filled", async () => {
  const vite = await createServer({ server: { middlewareMode: true, watch: null, hmr: false, ws: false }, appType: "custom", logLevel: "error", optimizeDeps: { noDiscovery: true, include: [] } });
  try {
    const { render } = await vite.ssrLoadModule("svelte/server");
    const Panel = (await vite.ssrLoadModule("/src/L6fOvsNet.svelte")).default;
    const net = { id: 3, name: "ovs", type: "ovs", ovs_controller: "tcp:10.0.0.9:6653", ovs_protocols: "OpenFlow13", ovs_stp: "1" };
    const out = render(Panel, { props: { net, editable: true, send: () => {}, lab: { networks: { 3: net }, nodes: {} } } }).body;
    assert.match(out, /tcp:10\.0\.0\.9:6653/);
  } finally { await vite.close(); }
});
