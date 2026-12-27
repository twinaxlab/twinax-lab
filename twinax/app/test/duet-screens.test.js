// Duet's findings on the pages (final audit, 12-26): one test per fault, red on the code before.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { view, initState, applyEvent } from "../src/lib/model.js";
import { inverse } from "../src/lib/history.js";
import { readPalette, openPalette, paletteShown, _reset } from "../src/lib/palette.js";
import { failSentence } from "../src/lib/devstate.js";
import { humanize, request, session } from "../src/lib/api.js";
import { feeder } from "../src/lib/paste.js";

const src = (f) => fs.readFileSync(new URL(`../src/${f}`, import.meta.url), "utf8");

test("a hundred deletes at once copy the lab once, and the confirmed lab is untouched (C-103)", () => {
  const nodes = {}, networks = {};
  for (let i = 1; i <= 120; i++) nodes[i] = { id: i, name: `R${i}`, left: 0, top: 0, interfaces: { 0: { name: "e0", type: "ethernet", network_id: Math.ceil(i / 2) } } };
  for (let i = 1; i <= 60; i++) networks[i] = { id: i, name: `n${i}`, visibility: 0, left: 0, top: 0 };
  const base = { nodes, networks, texts: {} }, was = JSON.stringify(base);
  let s = { ...initState({ lab: base, v: 1 }), base, pending: [] };
  s = applyEvent(s, { type: "local", cid: "m", op: { op: "move", node: 120, left: 5, top: 5 } });
  for (let i = 1; i <= 100; i++) s = applyEvent(s, { type: "local", cid: `c${i}`, op: { op: "delete_node", id: i } });
  s = applyEvent(s, { type: "local", cid: "gone", op: { op: "delete_node", id: 1 } });      // already gone: no harm
  s = applyEvent(s, { type: "local", cid: "x", op: { op: "set_node", id: 120, attrs: { name: "last" } } });
  const real = globalThis.structuredClone;
  let copies = 0;
  globalThis.structuredClone = (x) => { copies++; return real(x); };
  let lab;
  try { lab = view(s); } finally { globalThis.structuredClone = real; }
  assert.equal(copies, 1);
  assert.equal(Object.keys(lab.nodes).length, 20);
  assert.equal(Object.keys(lab.networks).length, 10);
  assert.deepEqual([lab.nodes[120].left, lab.nodes[120].name], [5, "last"]);
  assert.equal(JSON.stringify(base), was);
});

test("a deleted Open vSwitch comes back with its settings and its name's place (C-106)", () => {
  const w = { id: 2, type: "ovs", name: "OVS", left: 50, top: 60, visibility: 1, ovs_controller: "tcp:192.0.2.10:6653", ovs_fail_mode: "secure", ovs_stp: "1", name_at: "0,-40" };
  const ops = inverse({ nodes: {}, networks: { 2: w } }, { op: "delete_network", id: 2 });
  assert.deepEqual(ops[1], { op: "set_network", id: 2, attrs: { ovs_controller: "tcp:192.0.2.10:6653", ovs_fail_mode: "secure", ovs_stp: "1", name_at: "0,-40" } });
});

test("the device list shows an image that arrived when it is opened, not the time after (C-202)", async () => {
  _reset();
  const at = (installed, more = []) => ({ groups: [{ kind: "router", types: [{ id: "vios", installed }, { id: "a", installed: true }, ...more] }] });
  await readPalette(async () => at(false));
  const next = at(true, [{ id: "mine", installed: true }]);
  openPalette(async () => next);
  await new Promise((r) => setTimeout(r));
  assert.equal(paletteShown(), next);
  _reset();
});

test("a start the server refused says its reason, not that the device stopped (C-214)", () => {
  assert.equal(failSentence("not started: its disk is being copied on this machine: start it again when that ends"), "Its disk is being copied on this machine: start it again when that ends.");
  assert.equal(failSentence("this router has a cable on a port it does not have: put the module with that port in its slot"), "This router has a cable on a port it does not have: put the module with that port in its slot.");
  assert.equal(failSentence("Traceback: KeyError"), "It stopped while starting.");
  assert.equal(failSentence(""), "It stopped while starting.");
});

test("a machine's own sentence is shown whatever the machine is called (C-306)", () => {
  for (const name of ["workstation", "lab2.local", "server-1"])
    assert.match(humanize(409, `${name}: this machine has no tool to open a disk's files: install libguestfs`).text, /has no tool to open a disk's files/i);
  assert.equal(humanize(400, "iface: a number").text, "The server did not accept this: check the port.");
});

test("a session that ends while something is written leaves the page where it is (C-105, C-408)", async () => {
  const was = [globalThis.fetch, globalThis.location];
  const page = { pathname: "/", search: "", href: "here" };
  globalThis.fetch = async () => ({ status: 401, ok: false, json: async () => ({}) });
  globalThis.location = page;
  try {
    session.ended = () => true;
    await assert.rejects(request("/x"), { code: 401 });
    assert.equal(page.href, "here");
    session.ended = () => false;
    await assert.rejects(request("/x"), { code: 401 });
    assert.match(page.href, /^\/login\?next=/);
  } finally { session.ended = null; [globalThis.fetch, globalThis.location] = was; }
  assert.match(src("main.js"), /mount\(SignedOut/);
  // kept only for a popup something was typed in (12-27: it held an untouched Open lab), and not in the page while closed
  const popup = src("SignedOut.svelte");
  assert.match(popup, /\{#if open\}<Dialog open/);
  const writing = (typedIn, areas = []) => new Function("typedIn", "document", "wrote", `return (${/const writing = (.+);/.exec(popup)[1]})()`)(typedIn, { querySelectorAll: () => areas }, { has: (t) => !t.untouched });
  assert.equal(writing(null), false);
  assert.equal(writing({ isConnected: true, open: true }), true);
  assert.equal(writing({ isConnected: true, open: false }), false);
  assert.equal(writing(null, [{ closest: () => null }]), true);
  assert.equal(writing(null, [{ closest: () => null, untouched: true }]), false);   // the System page's own list, only looked at
  assert.match(popup, /oninputcapture=\{\(e\) => \{ wrote\.add\(e\.target\)/);
  assert.equal(writing(null, [{ closest: () => ({}) }]), false);
  assert.match(src("panels/Workbook.svelte"), /addEventListener\("beforeunload"/);
});

test("a paste cut by a lost line ends there and says where (C-503)", async () => {
  const sent = [];
  let go;
  const feed = feeder((x) => sent.push(x), () => new Promise((r) => (go = r)));
  const done = feed("a\rb\rc\rd\r");
  go(); await new Promise((r) => setImmediate(r));
  assert.deepEqual(sent, ["a\r", "b\r"]);
  assert.deepEqual(feed.end(), [2, 4]);
  go(); await done;
  assert.equal(sent.length, 2);
  feed("x\ry\r"); assert.equal(sent.at(-1), "x\r");                 // the next paste starts clean
  go(); await new Promise((r) => setImmediate(r));
  assert.deepEqual(sent.slice(2), ["x\r", "y\r"]);
  assert.equal(feed.end(), null);
  assert.match(src("Console.svelte"), /link = "off"; cutPaste\(\)/);
});

test("Ctrl+C and Ctrl+V are known by their place on a layout without those letters (C-501)", () => {
  const line = /const k = (.+?);\s*\/\//.exec(src("Console.svelte"))[1], k = (e) => new Function("e", `return ${line}`)(e);
  assert.equal(k({ key: "ؤ", code: "KeyC" }), "c");
  assert.equal(k({ key: "ر", code: "KeyV" }), "v");
  assert.equal(k({ key: "C", code: "KeyJ" }), "c");
  assert.equal(k({ key: "x", code: "KeyV" }), "x");                 // a Dvorak V key is not V
});

test("what is typed after Save, a second Get, a list never read: nothing is lost or done twice (C-302, C-309, C-407, C-304)", () => {
  assert.match(src("L6eDiskFiles.svelte"), /if \(text === sent\) list\(dir, true\)/);
  assert.match(src("admin/L6gUpdate.svelte"), /disabled=\{!!getting\}/);
  const wb = src("panels/Workbook.svelte");
  for (const k of ["checks", "experiments"]) assert.match(wb, new RegExp(`/${k}/save", \\{ ${k}: change\\(now\\.${k}\\), rev: now\\.rev`));
  assert.match(wb, /\{:else if !got\.workbook\}/);
  const u = src("admin/Users.svelte");
  assert.ok(u.indexOf('post("/manage/users", ruleOf(u ||') < u.indexOf('post("/labs/folder"'), "the limits before the folder");
});
