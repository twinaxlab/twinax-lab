// What Duet's part of the final audit found in the app, the low ones (C-1xx and C-2xx).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { create } from "../src/lib/history.js";
import * as model from "../src/lib/model.js";
import * as dev from "../src/lib/devstate.js";
import { deviceRows } from "../src/lib/lablist.js";
import * as route from "../src/lib/labroute.js";
import * as commands from "../src/lib/commands.js";
import { humanize } from "../src/lib/api.js";
import { connect } from "../src/lib/live.js";

const src = (f) => readFileSync(new URL(`../src/${f}`, import.meta.url), "utf8");
const { initState, applyEvent, links } = model;

test("C-107: a cable made again by Redo is undone under its new number, never the old one", () => {
  const h = create();
  h.push({ op: "link", network: 3 }, { op: "unlink", network: 3 });
  h.undo(); h.redo();
  h.sent(0, "c9", true);
  assert.equal(h.undo(), null, "its number is not back yet: 3 may be a colleague's");
  assert.equal(h.answered("c9", { op: "link", network: 4 }, { op: "unlink", network: 4 }), true);
  assert.deepEqual(h.undo(), { op: "unlink", network: 4 });
  h.redo(); h.sent(0, "c10", true);
  assert.equal(h.drop(["c10"]), true, "refused: no step of the lab");
  assert.equal(h.canUndo, false);
  assert.match(src("App.svelte"), /history\.sent\(i, cid, o\.op === "link"\)/);
  assert.match(src("App.svelte"), /history\.answered\(m\.cid, op, op && inverse\(lab, op\)\)/);
});

test("C-109: what one gesture sends is one step, taken back last first", () => {
  const h = create(), g = {}, inv = (n) => [{ op: "add_network", id: n }, { op: "attach", network: n }];
  h.push({ op: "move" }, { op: "move", back: 1 });
  for (const n of [1, 2, 3]) h.push({ op: "delete_network", id: n }, inv(n), `c${n}`, g);
  h.push({ op: "delete_network", id: 4 }, inv(4), "c4", {});             // another press
  h.undo();
  assert.deepEqual(h.undo(), [...inv(3), ...inv(2), ...inv(1)]);
  assert.deepEqual(h.redo().map((o) => o.id), [1, 2, 3]);
  assert.equal(h.drop(["c2"]), true);
  assert.deepEqual(h.undo(), [...inv(3), ...inv(1)]);
  assert.deepEqual(h.undo(), { op: "move", back: 1 });
  const a = src("App.svelte");
  assert.match(a, /const run = \(\) => \{ const g = \{\}; for \(const op of ops\) send\(op, true, g\);/);
  assert.match(a, /moveData\(old\.data, t\.left, t\.top\) \}, true, g\)/);
});

test("C-110: a lab named login, console or ds keeps its own page", () => {
  assert.deepEqual(["/login", "/login/", "/console", "/ds", "/", "/lab/x"].map(route.screenAt), ["login", "login", "console", "ds", "app", "app"]);
  for (const n of ["login", "console", "ds"]) assert.equal(route.screenAt(route.labUrl(`/Week 1/${n}.yaml`)), "app", n);
  assert.match(src("main.js"), /screenAt\(location\.pathname\)/);
});

test("C-111: the end of a save point is told in its own lab's name, whatever is on screen and after lost answers", async () => {
  const a = src("App.svelte"), from = a.indexOf("  const watching"), code = a.slice(from, a.indexOf("  onJobEnd(", from));
  const run = async (answers, leave) => {
    const told = [], asked = [];
    const f = new Function("get", "say", "labTitle", "setTimeout", "leave", `let labPath = "/A.yaml", job = ""; ${code}; const p = watchJob("Save point"); return { p, go: (l) => (labPath = l), job: () => job };`);
    let w;
    w = f(async (p) => { asked.push(p); const x = answers.shift(); if (leave) w.go("/B.yaml"); if (x instanceof Error) throw x; return x; }, (t, bad) => told.push([t, !!bad]), (p) => p.slice(1, -5), (fn) => queueMicrotask(fn));
    await w.p;
    return { told, asked, job: w.job() };
  };
  const end = { running: false, last: { ok: false, message: "disk full" } };
  const b = await run([{ running: true, label: "save point" }, end], true);
  assert.deepEqual(b.told, [["A: Save point failed: disk full", true]]);
  assert.ok(b.asked.every((p) => p === "/snap/jobs?lab=%2FA.yaml"), b.asked.join());
  assert.equal(b.job, "", "B's status line never shows A's work");
  const c = await run([{ running: true, label: "x" }, new Error("no answer"), { running: true, label: "x" }, end]);
  assert.deepEqual(c.told, [["Save point failed: disk full", true]]);
});

test("C-112: a history that could not be read is said as that, never as an empty one", () => {
  const a = src("Activity.svelte");
  assert.match(a, /catch \(e\) \{ failed = e\.message; \}/);
  assert.match(a, /\{#if asked && !failed\}/);
});

test("C-113: one cable of a hidden network with three devices takes one device off it", () => {
  const net = (n) => ({ nodes: Object.fromEntries(Array.from({ length: n }, (_, i) => [i + 1, { id: i + 1, interfaces: { 0: { network_id: 9 } } }])), networks: { 9: { id: 9, visibility: 0 } } });
  assert.deepEqual(links(net(3)).map(model.cutOp), [1, 2, 3].map((node) => ({ op: "detach", node, iface: 0 })));
  assert.deepEqual(links(net(2)).map(model.cutOp), [{ op: "unlink", network: 9 }]);
  assert.deepEqual(model.cutOp({ serial: true, hidden: true, a: { node: 1, iface: 16 }, b: { node: 2, iface: 16 } }), { op: "serial_unlink", node: 1, iface: 16 });
  assert.equal(src("App.svelte").match(/op: "unlink", network: (?:arg|l)\.network/g), null, "both ways to delete a cable go through cutOp");
});

test("C-115: a lab that could not be loaded says so, and is not Saved", () => {
  const a = src("App.svelte");
  assert.match(a, /\{:else if cut\}[^\n]*could not be loaded/);
  assert.match(a, /online=\{online \|\| \(!st && !cut\)\}/);
});

test("C-116: after a dropped line the others' frames go, and my own selection is told again", async () => {
  const all = [];
  class WS { constructor() { this.sent = []; this.readyState = 0; all.push(this); } send(d) { this.sent.push(JSON.parse(d)); } close() {} }
  const c = connect("/a.yaml", {}, { WebSocketImpl: WS, location: { protocol: "http:", host: "h" }, backoff: () => 1, fetchSnapshot: async () => ({ version: 1, lab: { nodes: {}, networks: {} } }) });
  const up = (w) => { w.readyState = 1; w.onopen(); w.onmessage({ data: '{"type":"hello"}' }); };
  up(all[0]); assert.deepEqual(all[0].sent, []);
  c.select(["n:1"]);
  await new Promise((r) => setTimeout(r, 130));
  all[0].readyState = 3; all[0].onclose();
  await new Promise((r) => setTimeout(r, 20));
  up(all[1]);
  assert.deepEqual(all[1].sent, [{ type: "select", sel: ["n:1"] }]);
  c.close();
  assert.match(src("App.svelte"), /onConnection:[^\n]*if \(!up\) \{ remoteSel = \{\}; remoteDrag = \{\}; \}/);
});

test("C-201: a device being stopped says Stopping, one being wiped Wiping", () => {
  let s = initState({ version: 1, lab: { nodes: { 1: { id: 1, name: "R1" } }, networks: {} }, running: [1] });
  const says = (state, extra = {}) => { s = applyEvent(s, { type: "event", v: 2, op: { op: "state", node: 1, state, ...extra } }); const st = dev.deviceState(s, 1); return [dev.LABEL[st.name], dev.underName(st), deviceRows(s.base, s)[0].label]; };
  assert.deepEqual(says("stopping"), ["Stopping", "Stopping", "Stopping"]);
  assert.deepEqual(says("stopped"), ["Stopped", "", "Stopped"]);
  assert.deepEqual(says("wiping"), ["Wiping", "Wiping", "Wiping"]);
  assert.deepEqual(says("wiped")[0], "Stopped");
  assert.deepEqual(says("starting")[0], "Starting");
  for (const k of Object.keys(dev.LABEL)) assert.ok(dev.LOOK[k] && dev.TONE[k], k);
  assert.match(src("App.svelte"), /doing: st\?\.doing/); assert.match(src("App.svelte"), /doing=\{st\.doing\}/);
});

test("C-205: a refused name keeps its popup and says the server's own rule", () => {
  assert.equal(humanize(400, "name: letters, digits, space, - _ . + only, and no . first").text, "A name takes letters, digits, space, - _ . + only, and no . first.");
  assert.equal(humanize(400, "name: put a letter in it (a disk's snapshots are numbered)").text, "Put a letter in it (a disk's snapshots are numbered).");
  assert.equal(humanize(400, "name: a number").text, "The server did not accept this: check the name.");
  const d = src("Dialogs.svelte"), h = src("Home.svelte");
  assert.match(d, /await \(a\.fn \? a\.fn\(val\) : sendWait\(a\.op\(val\)\)\); if \(dialog === mine\) onClose\(\);/);
  assert.equal((h.match(/fn: asked\(\(v\)/g) || []).length, 3, "rename, move and new folder");
  assert.match(src("App.svelte"), /if \(bad\.length && kind === "capturewith"\) return bad\.join/);
});

test("C-206: a MAC address is sent in the form the machines read, and only for a device that takes one", () => {
  for (const v of ["500000aa0000", "5000:00AA:0000", "5000.00aa.0000", "50-00-00-aa-00-00", "50:00:00:aa:00:00"]) assert.deepEqual([commands.macFault(v), commands.sixPairs(v)], ["", "50:00:00:aa:00:00"], v);
  assert.ok(commands.macFault("50:00:00:aa:00")); assert.equal(commands.sixPairs(""), "");
  const mac = commands.build().find((c) => c.id === "node.mac");
  assert.deepEqual(["qemu", "docker", "dynamips", "iol", "vpcs", "ethswitch"].map((type) => mac.visible({}, { type })), [true, true, true, false, false, false]);
});

test("C-207, C-212: back from Images the types are read again, and a web address given by hand counts at once", () => {
  const a = src("App.svelte");
  assert.match(a, /if \(wasOn === "images" && p !== "images"\) untrack\(\(\) => \{ imageCame\(\);/);
  assert.match(a, /function imageCame\(\) \{ readDevices\(\); readPalette\(\); if \(labPath\) checkImages\(false\); \}/);
  assert.match(a, /if \(g === "web"\) readWeb\(\);/);
});

test("C-208, C-209: a refused machine leaves the list; a move's message closed stays closed", () => {
  const i = src("Inspector.svelte");
  assert.match(i, /placeMsg = e\.message; putBack\(list\);/);
  assert.match(i, /if \(r\.needs_now\) \{ putBack\(list\);/);
  assert.match(i, /OKD\.add\(moving\(node\.id\)\?\.id\)/);
  assert.match(i.slice(i.indexOf('j.state === "failed"}'), i.indexOf('j.state === "done"}')), /\{#if mv\.err\}/);
});

test("C-213: no button that the server refuses to everybody of that role", () => {
  const d = src("Dialogs.svelte");
  assert.match(d, /\{#if role !== "user"\}<button[^\n]*restorePoint\(p\)/);
  assert.match(d, /role !== "admin"\}<span data-ask-admin>/);
});

test("C-215: a device that ran and stopped by itself did not fail to start", () => {
  const end = (reason) => { const st = dev.deviceState({ failed: new Set([1]), states: { 1: { name: "stopped", reason } } }, 1); return [st.name, dev.LABEL[st.name], dev.underName(st)]; };
  assert.deepEqual(end("stopped on its own"), ["ended", "Stopped", "Stopped on its own"]);
  assert.deepEqual(end("the device stopped on its own: Guest panicked"), ["ended", "Stopped", "Stopped on its own"]);
  assert.deepEqual(end("the server was shut down"), ["ended", "Stopped", "Server was shut down"]);
  assert.equal(end("ended by the memory wall for labs: the lab devices had used all the RAM they may take")[0], "ended");
  assert.equal(end("the device was ended by the kernel: the whole machine ran out of memory")[0], "ended");
  assert.deepEqual(end("its start failed")[1], "Failed to start");
  assert.match(src("Told.svelte"), /how\.name === "ended" \? "stopped" : "did not start"/);
});

test("C-216: a lab in the Trash is brought back from Open lab, never opened there", () => {
  const o = src("OpenLab.svelte");
  assert.match(o, /onclick=\{\(\) => inTrash \|\| onopen\(l\.path\)\}/);
  assert.match(o, /"\/labs\/restore", \{ path: l\.path \}/);
});

test("C-303: a job a restart of the server cut says so, in the popup and at the foot of the page", async () => {
  const l6e = await import("../src/lib/l6e.js");
  const told = []; l6e.onJobEnd((t, bad) => told.push([t, bad]));
  const answers = [{ running: true, step: "40 %" }, new Error("502"), { running: false, label: "", step: "", last: null }];
  const f = l6e.follow("node:x:1", "k", "Save as image of R1", async () => { const a = answers.shift(); if (a instanceof Error) throw a; return a; }, 0);
  await new Promise((r) => setTimeout(r, 40));
  assert.deepEqual(told, [["Save as image of R1 failed: The server restarted before it was done. Start it again.", true]]);
  assert.equal(l6e.jobLine(f.job).state, "failed");
});

test("C-307 to C-313: what a page shows is what the server does", () => {
  assert.match(src("admin/L6gSystem.svelte"), /if \(p\.account_left\) msg = \{ bad: true/);
  assert.match(src("Settings.svelte"), /\{#if role === "admin"\}<div class="set"><h4>Your own symbols/);
  assert.match(src("admin/Backups.svelte"), /!off\?\.target \|\| !!busy \|\| formDirty\}/);
  const u = src("admin/Users.svelte");
  assert.match(u, /\{#if ed\.f\.role !== "admin"\}<div class="lock">/);
  assert.match(u, /u\.rule\.folder_lock && \(u\.rule\.role \|\| "admin"\) !== "admin"/);
  const d = src("L6fLabDetails.svelte");
  assert.match(d, /oninput=\{typed\}/);
  assert.match(d, /pics\.forEach\(\(p\) => p\.remove\(\)\); err = /);
});

test("C-314: a fault that could not be undone is not told as undone", async () => {
  const { eventText } = await import("../src/lib/events.js");
  const say = (kind, detail) => eventText({ kind, detail });
  assert.equal(say("experiment.restore", { ok: false, errors: ["R1 is not running"] }), "The fault could not be undone: R1 is not running");
  assert.equal(say("experiment.restore", { ok: true, errors: [] }), "Fault undone");
  assert.deepEqual(["failed", "cancelled", "done"].map((status) => say("experiment.done", { status })), ["Experiment failed", "Experiment cancelled", "Experiment finished"]);
});

test("C-412, C-420: an image's refusal and a restore say what happened", async () => {
  const kit = await import("../src/panels/kit.js");
  assert.equal(kit.jobReason("Failed: virtioa.qcow2 is refused: it names another file to read (base.qcow2); upload a disk image that stands alone"), "Virtioa.qcow2 is refused: it names another file to read (base.qcow2); upload a disk image that stands alone.");
  for (const t of ["Failed: <urlopen error [Errno -3] x>", "Failed: HTTP Error 404: Not Found", "wget: unable to resolve host"]) assert.match(kit.jobReason(t), /source did not answer/, t);
  assert.match(kit.jobReason("Failed: disk full"), /disk is full/);
  assert.match(kit.jobReason("qemu-img: error"), /could not be converted/);
  assert.deepEqual(kit.restoredSaid({ restored: ["R1"] }), { bad: false, text: "Restored 1 config." });
  assert.deepEqual(kit.restoredSaid({ restored: [], no_device: ["R7.cfg"], refused: ["R2"] }), { bad: true, text: "Restored 0 configs. No device here for R7. Not taken by R2." });
});

test("C-413: a refused name of a config set says the rule", () => {
  assert.equal(humanize(400, "name: letters, digits, space, _ . - (max 60)").text, "A name takes letters, digits, space, _ . - (max 60).");
});

test("C-414: a lab file corrected since it was chosen is asked for again", () => {
  const a = src("panels/Automation.svelte");
  assert.match(a, /try \{ text = await file\.text\(\); \} catch \(e\) \{ file = null; say\(/);
  assert.match(a, /e\.target\.value = "";/);
});

test("C-416: the next good answer takes a missed one's message away, never an action's", async () => {
  const kit = await import("../src/panels/kit.js");
  let msg = null; const say = (m) => (msg = kit.next(msg, m));
  await kit.look(say, async () => { throw new Error("no answer"); }); assert.equal(msg.text, "no answer");
  await kit.look(say, async () => {}); assert.equal(msg, null);
  say({ text: "Group started" }); await kit.look(say, async () => {}); assert.equal(msg.text, "Group started");
  for (const f of ["Status", "Git", "Configs", "Timing", "Automation", "Web", "LabTimer"]) assert.match(src(`panels/${f}.svelte`), /look\(say, /, f);
  for (const f of ["Status", "Git", "Configs", "Timing", "Automation", "Web", "Workbook"]) assert.match(src(`panels/${f}.svelte`), /msg = next\(msg, m\)/, f);
});

test("C-417: a box that waits for its new device is no undo step", () => {
  assert.match(src("panels/TopoMaps.svelte"), /dragging = !!drag \|\| pending != null/);
});

test("C-418: a note's invisible control character does not break the exported picture", async () => {
  const { svgString } = await import("../src/lib/exporter.js");
  const out = svgString({ nodes: { 1: { id: 1, name: "R\x0b1\x1b", left: 10, top: 10, template: "iol", type: "iol", interfaces: {} } }, networks: {}, texts: {} }, []);
  assert.match(out, /R1/); assert.doesNotMatch(out, /[\x00-\x08\x0b\x0c\x0e-\x1f]/);
});

test("C-504: Ctrl+C drops the lines of a paste still to come", async () => {
  const { feeder } = await import("../src/lib/paste.js");
  const sent = []; const feed = feeder((d) => sent.push(d), () => new Promise((r) => setTimeout(r, 5)));
  feed("a\rb\rc\rd\r"); feed("\x03"); await new Promise((r) => setTimeout(r, 40));
  assert.deepEqual(sent, ["a\r", "\x03"]);
  feed("x"); feed("e\rf\r"); await new Promise((r) => setTimeout(r, 40));
  assert.deepEqual(sent.slice(2), ["x", "e\r", "f\r"]);
});

test("C-505: on a Mac a key pressed with Cmd is let go at once, and Caps Lock is a whole press each time", async () => {
  const { Keys } = await import("../src/lib/l6b-keys.js");
  const run = (mac) => { const got = [], k = new Keys((d, s) => got.push(`${d ? "+" : "-"}${s.toString(16)}`), mac);
    k.press({ code: "MetaLeft", key: "Meta", metaKey: true }); k.press({ code: "KeyC", key: "c", metaKey: true }); k.release({ code: "MetaLeft", key: "Meta" });
    k.press({ code: "CapsLock", key: "CapsLock" }); k.release({ code: "CapsLock", key: "CapsLock" }); k.releaseAll(); return got.join(" "); };
  assert.equal(run(true), "+ffeb +63 -63 -ffeb +ffe5 -ffe5 +ffe5 -ffe5");
  assert.equal(run(false), "+ffeb +63 -ffeb +ffe5 -ffe5 -63");
});

test("C-506: the wheel gives a notch per 50 pixels, and none for a sideways swipe", async () => {
  const { wheel } = await import("../src/lib/l6b-keys.js");
  const w = wheel(), n = (ev, times) => Array.from({ length: times }, () => w(ev)).filter(Boolean);
  assert.deepEqual(n({ deltaY: 4 }, 30), [16, 16]);
  assert.deepEqual(wheel()({ deltaY: 0, deltaX: 60 }), 0);
  assert.equal(wheel()({ deltaY: -120 }), 8); assert.equal(wheel()({ deltaY: 3, deltaMode: 1 }), 16);
  assert.match(src("L6bScreen.svelte"), /bit = notch\(e\);\s*if \(!bit\) return;/);
});

test("C-508: a refused choice goes back to what is true", () => {
  assert.match(src("ds/Segmented.svelte"), /if \(\(await onchange\?\.\(v\)\) === false && value === v\) value = was;/);
  assert.match(src("ConsoleBar.svelte"), /catch \(e\) \{ said = e\.message; return false; \}/);
});

test("C-511: the sign-in page's photograph has its origin in NOTICE", () => {
  assert.match(readFileSync(new URL("../../NOTICE", import.meta.url), "utf8"), /login-rack-/);
});
