// F16, F17: one state per device for the canvas and the inspector; a failed start reads as failed, never as stopped; the
// console's "ready" event keeps a running device running.
import { test } from "node:test";
import assert from "node:assert/strict";
import { deviceState, failSentence, failShort, heldBy, noRoom, whyNot, LABEL, underName } from "../src/lib/devstate.js";
import { applyEvent, initState } from "../src/lib/model.js";

const S = (o = {}) => ({ states: {}, busy: new Set(), running: new Set(), booting: new Set(), failed: new Set(), failWhy: {}, unavailable: {}, ...o });

test("the six states, from the engine's words and from the older sets", () => {
  const rows = [
    [S(), "stopped"],
    [S({ busy: new Set([1]) }), "starting"],
    [S({ states: { 1: { name: "queued" } } }), "starting"],
    [S({ states: { 1: { name: "unreachable", reason: "x" } } }), "unavailable"],
    [S({ unavailable: { 1: "its machine does not answer" } }), "unavailable"],
    [S({ states: { 1: { name: "started" } } }), "running"],
    [S({ states: { 1: { name: "started" } }, booting: new Set([1]) }), "booting"],
    [S({ states: { 1: { name: "ready" } }, booting: new Set([1]) }), "running"],
    [S({ running: new Set([1]) }), "running"],
    [S({ failed: new Set([1]), failWhy: { 1: "console port 35715 is in use" } }), "failed"],
    [S({ states: { 1: { name: "stopped", reason: "stopped on its own" } } }), "ended"],
    [S({ states: { 1: { name: "stopped" } } }), "stopped"],
    [S({ states: { 1: { name: "never_built" } } }), "stopped"],
  ];
  for (const [s, want] of rows) assert.equal(deviceState(s, 1).name, want, JSON.stringify(s.states));
  for (const k of ["starting", "unavailable", "booting", "running", "failed", "stopped"]) assert.ok(LABEL[k]);
  assert.equal(LABEL.failed, "Failed to start");
});

test("a failed device carries its reason; other states carry none", () => {
  assert.equal(deviceState(S({ failed: new Set([3]), failWhy: { 3: "console port 1 is in use" } }), 3).reason, "console port 1 is in use");
  assert.equal(deviceState(S({ running: new Set([3]) }), 3).reason, "");
});

test("a reason becomes one sentence a person can act on, never an empty one", () => {
  assert.equal(failSentence("console port 35715 is in use on this machine: python3 (pid 759329) listens on it"),
    "Its console port is in use by another program on this machine.");
  assert.equal(failSentence("not started: needs 4 GB, 1.2 GB free"), "It needs 4 GB of memory; 1.2 GB is free for labs.");
  assert.equal(failSentence("needs 4.0 GB; free now: hp 2.9 GB, mac 512 MB; not a 9, where its image did not run (x)"), "It needs 4 GB of memory; no machine has more than 2.9 GB free for labs.");
  assert.equal(failSentence("needs 512 MB; free now: m0 0 MB"), "It needs 512 MB of memory; 0 MB is free for labs.");
  assert.equal(failSentence("image linux-debian-12 has no disk files on the master"), "Its image is missing on this machine.");
  assert.equal(failSentence("out of memory"), "There is not enough free memory for it.");
  for (const full of ["not enough disk space for veos-4.29: needs 900 MB, 100 MB free", "write failed: No space left on device"]) {
    assert.equal(failSentence(full), "There is not enough free disk space on the machine it runs on.");
    assert.equal(noRoom(full), false, "stopping another lab frees no disk");
  }
  assert.equal(failSentence("console port 32897 on server-1 is held by VPC1, a running device of lab class/ospf: stop that device first"),
    "VPC1 in lab class/ospf holds its console. Stop that device first.");
  assert.equal(failSentence("console port 32897 on hp is held by node 3, a running device of another lab: stop that device first"),
    "A device in another lab holds its console. Stop that device first.");     // the server's "node 3" when it has no name: never on screen
  assert.equal(failSentence(""), "It stopped while starting.");
  // a machine that runs no virtual machine at all is not short of memory (Duet N-101), also as an older server said it
  for (const none of ["no machine that is up can run QEMU devices: none has KVM hardware virtualization", "needs 1.0 GB; no machine that is up can run QEMU devices"]) {
    assert.match(failSentence(none), /cannot run virtual machines/);
  }
  assert.equal(noRoom("no machine that is up can run QEMU devices: none has KVM hardware virtualization"), false);
  assert.match(failSentence("this machine has no container runtime (crun)"), /^No container runtime/);
  assert.match(failSentence("QEMU is not installed on this machine"), /^QEMU is not installed/);
  // an account's limit is not the machine's memory (Duet C:13), though the quota sentence also says "needs N MB"
  assert.match(failSentence("RAM quota: 0 MB in use, R1 needs 1024 MB more, the limit is 256 MB"), /account's memory limit/);
  assert.match(failSentence("CPU quota: 2 CPUs in use, R1 needs 2 more, the limit is 2"), /account's processor limit/);
  assert.equal(failSentence(undefined), "It stopped while starting.");
  assert.ok(!/\d{3,}|pid/.test(failSentence("console port 35715 is in use: python3 (pid 759329)")), "no port or pid in the sentence");
  assert.equal(failShort("console port 1 is in use"), "its console port is in use by another program on this machine");
  assert.match(failShort("console port 33025 is held by PC1, a running device of another lab: stop it first"), /^PC1 in another lab holds its console/);   // never "pC1"
});

test("the console saying 'ready' keeps a running device running (F17)", () => {
  let s = initState({ version: 1, lab: { nodes: { 1: { id: 1, name: "PC1" } }, networks: {} }, running: [1] });
  s = applyEvent(s, { type: "event", v: 2, op: { op: "state", node: 1, state: "ready", ready_s: 4.2 } });
  assert.ok(s.running.has(1), "still running");
  assert.ok(!s.busy.has(1), "not marked as starting");
  assert.equal(deviceState(s, 1).name, "running");
});

test("the failed mark clears on the next start", () => {
  let s = initState({ version: 1, lab: { nodes: { 1: { id: 1 } }, networks: {} } });
  s = applyEvent(s, { type: "event", v: 2, op: { op: "state", node: 1, state: "failed", action: "start", reason: "console port 1 is in use" } });
  assert.equal(deviceState(s, 1).name, "failed");
  s = applyEvent(s, { type: "event", v: 3, op: { op: "state", nodes: [1], state: "starting", total: 1 } });
  assert.equal(deviceState(s, 1).name, "starting");
  s = applyEvent(s, { type: "event", v: 4, op: { op: "state", node: 1, state: "running" } });
  assert.equal(deviceState(s, 1).name, "running");
});

test("the log names the device and says why it failed, old lines still read (F16)", async () => {
  const { eventText } = await import("../src/lib/events.js");
  const nodes = { 3: { name: "PC3" } };
  assert.equal(eventText({ kind: "device.failed", node: 3, detail: { action: "start", reason: "console port 35715 is in use" } }, nodes),
    "PC3 failed to start: its console port is in use by another program on this machine");
  assert.equal(eventText({ kind: "device.start", node: 3 }, nodes), "PC3 started");
  assert.equal(eventText({ kind: "device.crashed", node: 3 }, nodes), "PC3 stopped unexpectedly");
  assert.equal(eventText({ kind: "experiment.failed", node: 3, detail: { action: "start" } }, nodes), "PC3 failed to start");
});

test("F59: every kind the canvas asks for has a 3D model, and extra kinds pick their own", async () => {
  const fs = await import("node:fs");
  const { modelKind } = await import("../src/lib/devicons.js");
  const src = fs.readFileSync(new URL("../src/lib/models3d.js", import.meta.url), "utf8");
  const kinds = JSON.parse(/export const KINDS = (\[[^\]]*\])/.exec(src)[1]);
  for (const k of kinds) assert.ok(new RegExp(`\\n  ${k}\\(\\) \\{`).test(src), `no model for ${k}`);
  for (const k of ["router", "switch", "firewall", "server", "host"]) assert.ok(kinds.includes(k), k);
  assert.equal(modelKind({ icon: "gns3-affinity-square-blue-laptop.svg" }, "host"), "laptop");
  assert.equal(modelKind({ template: "wlc-ap" }, "router"), "ap");
  assert.equal(modelKind({ template: "viosl2" }, "switch"), "switch");
  assert.ok(kinds.includes(modelKind({ icon: "twinax-carbon-object-storage.svg" }, "server")));
});

test("F58: each state has its own mark, so state reads without colour: filled, hollow, turning, an exclamation, struck through", async () => {
  const fs = await import("node:fs");
  const src = fs.readFileSync(new URL("../src/Canvas.svelte", import.meta.url), "utf8");
  const block = src.slice(src.indexOf('<g class="badge-s'), src.indexOf("</g>", src.indexOf('<g class="badge-s')));
  const shapes = {};
  for (const m of block.matchAll(/\{(?:#if|:else if) (s === "\w+"(?: \|\| s === "\w+")*)\}(.*?)(?=\{:else|\{\/if\})/gs)) for (const w of m[1].matchAll(/"(\w+)"/g)) shapes[w[1]] = m[2].trim();
  shapes.stopped = shapes.running = /\{:else\}(.*?)\{\/if\}/s.exec(block)[1].trim();
  for (const k of ["running", "booting", "starting", "stopping", "wiping", "failed", "unavailable", "stopped"]) assert.ok(shapes[k], k);
  assert.equal(new Set(Object.values(shapes)).size, 4, JSON.stringify(shapes));
  assert.match(src, /\.badge-s \.dot \{ fill: var\(--canvas\); stroke: var\(--device-off\)/);      // stopped: hollow
  assert.match(src, /\.badge-s\.running \.dot \{ fill: var\(--ok\)/);                               // running: filled
});

test("the word under a device's name: nothing while it runs or is stopped, the reason in a few words when it failed", async () => {
  assert.deepEqual(["running", "stopped", "booting"].map((name) => underName({ name })), ["", "", "Booting"]);
  const off = deviceState(S({ failed: new Set([1]), failWhy: { 1: "not started: its image vios-9 is missing on this server" } }), 1);
  assert.equal(off.name, "stopped", "a device without its image stays off: it did not break (owner, 12-20)");
  assert.equal(underName(off), "Image missing");
  assert.equal(whyNot(off), "Its image is missing on this machine.");
  assert.equal(underName({ name: "failed", reason: "something nobody has seen" }), "Failed to start");
});

test("only the server's own words for a missing image keep a device stopped; any other failed start stays failed, with its reason", () => {
  const of = (why) => deviceState(S({ failed: new Set([1]), failWhy: { 1: why } }), 1).name;
  for (const why of ["image nginx:1.27 is not on this server", "image lab/web:1 is not in twinax's image store, and this server's container engine, asked too, did not answer (refused)",
    "not started: image i86bi.bin is not on the master", "image linux-12 has no disk files on the master", "not started: its image vios-9 is missing on this server"]) {
    assert.equal(of(why), "stopped", why); assert.equal(whyNot({ name: "stopped", reason: why }), "Its image is missing on this machine.");
  }
  for (const why of ["the container could not be started: crun: executable file `/bin/nope` not found in $PATH: No such file or directory", "systemd could not start the device: x; it said: No such file or directory",
    "Could not access KVM kernel module: No such file or directory"]) {
    assert.equal(of(why), "failed", why);
    assert.doesNotMatch(failSentence(why) + underName({ name: "failed", reason: why }), /image/i, why);      // nor in words
  }
  assert.equal(failSentence("qemu-system: Could not open '/x/virtioa.qcow2': No such file or directory"), "Its image is missing on this machine.");
});

test("the lab that holds a device's number is named, only when the server names it", () => {
  assert.equal(heldBy("not started: console port 32897 on server-1 is held by VPC1, a running device of lab class/ospf v1.2: stop that device first"), "class/ospf v1.2");
  for (const r of ["console port 32897 on hp is held by node 3, a running device of another lab: stop that device first",
    "console port 35715 is in use on this machine: python3 (pid 7) listens on it", "", null]) assert.equal(heldBy(r), "");
});
