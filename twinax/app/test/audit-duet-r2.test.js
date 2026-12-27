// Faults of the Duet audit, round 2 (app side): each fix's rule, behaviour where it is a pure part, the component's source
// where the rule lives in a component (the components themselves run in the browser tests).
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import * as api from "../src/lib/api.js";
import * as l6e from "../src/lib/l6e.js";
import { waits, saveThenClose, DROPPED } from "../src/lib/waits.js";
import { Keys } from "../src/lib/l6b-keys.js";
import { build, REQUIRED } from "../src/lib/commands.js";

const src = (name) => fs.readFileSync(new URL(`../src/${name}`, import.meta.url), "utf8");

test("C1-05: the Delete question waits at most 1.5 s for the save points", () => {
  const s = src("App.svelte");
  assert.match(s, /get\("\/snap\/points", \{ signal: AbortSignal\.timeout\(1500\) \}\)\.then\(\(pts\) => open\(pointsLose\(pts, gone\)\)\)\.catch\(\(\) => open\(\)\)/);
  assert.doesNotMatch(s, /get\("\/snap\/points"\)\.then/);
});

test("C1-08: the compatible API's sentences lose their number, and its 412 (session gone) leads to sign-in", async () => {
  assert.equal(api.humanize(400, "Lab already exists (60016).").text, "A lab with this name already exists in this folder.");
  assert.equal(api.humanize(200, "Startup config not available (60058).").text, "This device has no startup config to edit.");
  assert.equal(api.humanize(500, "Cannot create user, check if already exists (60045).").text, "Cannot create user, check if already exists.");
  const name = "An account name holds letters, digits and . _ @ - only, 64 at most. Choose another.";
  assert.equal(api.humanize(400, name).text, name);                                    // case (c): the server's own reason
  assert.equal(api.humanize(400, "Export not supported (19).").text, "Export not supported.");
  assert.equal(api.humanize(400, "It has too many ports (24).").text, "It has too many ports (24).");
  assert.equal(api.humanize(409, "The lab is locked: unlock it in Lab, Lock lab.").text, "The lab is locked: unlock it in Lab, Lock lab.");
  const keep = { location: globalThis.location, fetch: globalThis.fetch };
  globalThis.location = { pathname: "/lab/x.yaml", search: "", href: "" };
  globalThis.fetch = async () => ({ status: 412, ok: false, json: async () => ({ code: 412, status: "fail", message: "User is not authenticated or session timed out (90001)." }) });
  try {
    await assert.rejects(api.request("/api/labs/x.yaml"), (e) => e.code === 401 && e.message === api.SENTENCE[401]);
    assert.equal(globalThis.location.href, "/login?next=" + encodeURIComponent("/lab/x.yaml"));
  } finally { globalThis.location = keep.location; globalThis.fetch = keep.fetch; }
  assert.doesNotMatch(src("admin/Users.svelte"), /replace\(\/\\s\*\\\(\\d\+\\\)/);   // one rule, in api.js
});

test("C1-09: sign-in blames the name or password only for the API's 90014", () => {
  assert.equal(api.signinSentence('Authentication failed: invalid username/password. Default username is "admin" with password "unl" (90014).'), "Wrong user name or password.");
  assert.equal(api.signinSentence(undefined), "The server could not sign you in. Try again in a moment.");
  assert.equal(api.signinSentence(""), "The server could not sign you in. Try again in a moment.");
  assert.doesNotMatch(api.signinSentence("No POD available (90022)."), /POD|90022/);
  assert.match(src("Login.svelte"), /err = signinSentence\(j\.message\);/);
});

test("C1-10: a lab file that is not JSON is said in twinax's words, never with the browser's parser text", () => {
  const s = src("App.svelte");
  assert.doesNotMatch(s, /const topo = JSON\.parse\(await f\.text\(\)\);/);
  assert.match(s, /try \{ topo = JSON\.parse\(await f\.text\(\)\); \} catch \(e\) \{ topo = null; \}/);
  assert.match(s, /say\("This is not a twinax lab file", true\)/);
});

test("C1-14: every command is in the required list, so dropping one fails a test", () => {
  for (const id of ["file.movein", "file.password", "insert.ovs", "lab.consoles", "lab.bootsaved", "lab.bootscratch",
                    "lab.deleteconfigs", "lab.details", "node.saveimage", "node.diskfiles"]) assert.ok(REQUIRED.includes(id), id);
  const unlisted = build().map((c) => c.id).filter((id) => !REQUIRED.includes(id.replace(/^device\./, "node.")));
  assert.deepEqual(unlisted, []);
});

test("C1-16: no page shows the old platform's package version (\"device runtime\")", () => {
  for (const name of ["admin/L6gSystem.svelte", "panels/Status.svelte"]) {
    const s = src(name);
    assert.doesNotMatch(s, /device runtime|eve_installed|eve_candidate/i, name);
  }
});

// a popup that never gets its answer is the fault itself ("Saving" for good): the test says so instead of waiting for ever
const soon = (p) => { let t; return Promise.race([p, new Promise((_, no) => { t = setTimeout(() => no(new Error("still waiting: stays on Saving")), 300); })]).finally(() => clearTimeout(t)); };

// C2-10 / C1-N3 / C2-N5, run: Lab details' Save with the answers the live channel can give (lib/waits.js holds the rule,
// App.svelte and the popup only call it)
test("C2-10: Lab details closes once the server took the change, and keeps the dialog with the error on a refusal", async () => {
  const w = waits(), closed = [];
  const op = { op: "set_meta", attrs: { author: "Ana" } };
  const asked = (cid) => saveThenClose((o) => { assert.deepEqual(o, op); return w.wait(cid); }, op, () => true, () => closed.push(cid));
  const taken = asked("c1");
  assert.deepEqual(closed, [], "nothing closes before the answer");
  w.ack({ cid: "c1", v: 5 });
  assert.equal(await soon(taken), "");
  assert.deepEqual(closed, ["c1"]);
  const refused = asked("c2");
  w.refused({ cid: "c2", code: 403, message: "The lab is locked." });
  assert.equal(await soon(refused), "The lab is locked.");
  const bare = asked("c3");
  w.refused({ cid: "c3" });
  assert.equal(await soon(bare), "The server refused the change");
  assert.deepEqual(closed, ["c1"], "a refusal leaves the popup open");
  assert.equal(w.has("c2") || w.has("c3"), false, "an answered wait is forgotten");
});

test("C1-N3: a popup cancelled while it waited is not closed again, nor is the one opened after it", async () => {
  const w = waits(); let alive = true; const closed = [];
  const p = saveThenClose(() => w.wait("c1"), {}, () => alive, () => closed.push("closed"));
  alive = false;                                                         // Escape; Lab details opened again
  w.ack({ cid: "c1" });
  assert.equal(await p, "");
  assert.deepEqual(closed, []);
});

test("C2-N5: a dropped connection ends every wait it carried, so no popup stays on Saving", async () => {
  const w = waits(), closed = [];
  const p1 = saveThenClose(() => w.wait("c1"), {}, () => true, () => closed.push(1));
  const p2 = saveThenClose(() => w.wait("c2"), {}, () => true, () => closed.push(2));
  assert.equal(w.lost(["c1", "c9"]), true, "c9 had nobody waiting: that one is said in the status line");
  assert.equal(await soon(p1), DROPPED);
  assert.match(DROPPED, /Save again/);
  assert.equal(w.has("c1"), false);
  w.ack({ cid: "c2" });                                                  // the other one is still answered
  assert.equal(await soon(p2), "");
  assert.deepEqual(closed, [2]);
  assert.equal(w.lost(["c2"]), true, "answered already: nobody waits");
  const p3 = saveThenClose(() => w.wait("c3"), {}, () => true, () => {});
  assert.equal(w.lost(["c3"]), false, "everyone lost had a popup to tell");
  assert.equal(await soon(p3), DROPPED);
  // wiring: the pieces the rule runs through are the ones the page uses
  const app = src("App.svelte");
  assert.match(app, /answers\.lost\(cids\)/);
  assert.match(app, /onConnection: \(up\) => \{ online = up;[^\n]*\s*onLost,/);
  assert.match(src("L6fLabDetails.svelte"), /saveThenClose\(send, /);
  assert.match(src("Dialogs.svelte"), /<L6fLabDetails [^\n]*send=\{sendWait\}/);
});

test("C2-N3: the save of one lab's device 7 is never shown for another lab's device 7", () => {
  assert.notEqual(l6e.nodeJobKey("/a.yaml", 7), l6e.nodeJobKey("/b.yaml", 7));
  assert.notEqual(l6e.nodeJobKey("/a.yaml", 7), l6e.nodeJobKey("/a.yaml", 8));
  // the job ends at its first look (no timer is left); it is looked up before that look is answered
  l6e.follow(l6e.nodeJobKey("/a.yaml", 7), "k-a", "Save as image of R1", async () => ({ running: false, last: { ok: true, message: "saved" } }), 1e6);
  assert.equal(l6e.jobOf(l6e.nodeJobKey("/a.yaml", 7))?.key, "k-a");
  assert.equal(l6e.jobOf(l6e.nodeJobKey("/b.yaml", 7)), null, "the other lab's device 7 has no job");
  assert.match(src("L6eSaveImage.svelte"), /const id = nodeJobKey\(labPath, node\.id\);/);
  assert.match(src("App.svelte"), /if \(kind === "saveimage"\) args = \{ \.\.\.args, labPath \};/);
});

test("C1-N4: a shrink whose popup was closed is shown on the image's own row, its end and its failure too", () => {
  const said = (job) => l6e.shrinkSaid(l6e.jobLine(job));
  assert.equal(said(null), "", "nothing shrinking: the row says nothing");
  assert.equal(said({ running: true, step: "40 %" }), "Shrinking 40 %");
  assert.equal(said({ running: true }), "Shrinking");
  assert.equal(said({ running: false, last: { ok: true, message: "Freed 2 GB" } }), "Freed 2 GB");
  assert.equal(said({ running: false, last: { ok: true } }), "Shrunk");
  assert.equal(said({ running: false, last: { ok: false, message: "the disk is full" } }), "Shrink failed: the disk is full");
  const s = src("L6eImageTools.svelte");
  assert.match(s, /\{#if !open && shrinkSaid\(line\)\}<span class="said"[^\n]*data-shrink-said>\{shrinkSaid\(line\)\}/);
  assert.match(s, /let stop = watch\(id, \(j\) => \(job = j\)\);/);       // closing the popup does not stop the look
});

test("C2-11: a Save as image or Shrink whose popup closed says its end, and the popup opened again shows it running", async () => {
  const told = [], said = [];
  l6e.onJobEnd((t, bad) => told.push([t, bad]));
  const answers = [{ running: true, step: "40 %" }, { running: true, step: "80 %" }, { running: false, last: { ok: false, message: "the disk is full" } }];
  const ask = async () => answers.shift();
  l6e.follow("node:7", "k1", "Save as image of R1", ask, 0);
  assert.equal(l6e.jobOf("node:7").key, "k1");                          // opened again: the running job is found
  const stop = l6e.watch("node:7", (j) => said.push(j));
  stop();                                                                // the popup closed at 40 %
  for (let i = 0; i < 20 && !told.length; i++) await new Promise((r) => setTimeout(r, 5));
  assert.deepEqual(told, [["Save as image of R1 failed: the disk is full", true]]);
  assert.equal(l6e.jobOf("node:7"), null);                               // ended: a new popup opens a fresh form
  assert.ok(said.length <= 2);                                           // a closed popup is told nothing more
  const save = src("L6eSaveImage.svelte"), tools = src("L6eImageTools.svelte");
  assert.match(save, /let key = \$state\(jobOf\(id\)\?\.key \|\| ""\)/);
  assert.match(tools, /key = jobOf\(id\)\?\.key \|\| ""; job = null; stop = watch\(id,/);
  assert.match(src("App.svelte"), /onJobEnd\(\(t, bad\) => say\(t, bad\)\);/);
});

test("C2-17: a screen types the clipboard's text through its own keys, asked only on the button's click", async () => {
  const sent = [];
  await new Keys((down, sym) => sent.push([down, sym])).type("ab\r\n\t", undefined, async () => {});
  assert.deepEqual(sent, [[true, 0x61], [false, 0x61], [true, 0x62], [false, 0x62], [true, 0xff0d], [false, 0xff0d], [true, 0xff09], [false, 0xff09]]);
  const s = src("L6bScreen.svelte");
  assert.match(s, /data-typeclip [^\n]*onclick=\{typeClipboard\}>[^\n]*"Paste"\}<\/span><\/button>/);
  assert.equal((s.match(/navigator\.clipboard\.readText/g) || []).length, 1);
  assert.match(s, /async function typeClipboard\(\) \{\s*if \(typing\) \{ typing = 0; return; \}\s*if \(!navigator\.clipboard\?\.readText\) \{ pasted = ""; return; \}[^\n]*\s*let text = "";\s*try \{ text = await navigator\.clipboard\.readText\(\);/);
  assert.match(s, /mine\.type\(text, \(\) => typing === id && live && !readOnly && keys === mine\)/);
});

test("E3-11: Move labs here says how a whole old server comes from its disk, and what it leaves", () => {
  const s = src("admin/MoveIn.svelte");
  assert.match(s, /sudo python3 -m movein\.copystep \/mnt\/old-disk/);
  assert.match(s, /<code>--do<\/code>/);
  assert.match(s, /Save points, lab history, config sets and the cluster pairing come with its backup/);
  assert.match(s, /It leaves the machine's own settings and home folders, its icons and stock device types/);   // row 20: "templates" is no word of ours
  assert.doesNotMatch(s.replace(/<!--[\s\S]*?-->/g, ""), new RegExp(["\\bE" + "VE\\b", "E" + "VE-NG", "PNET" + "Lab", "pnet" + "lab"].join("|")));
});

test("C2-19: the switch popup sends the port count and its table as one change, so one undo puts both back", async () => {
  const s = src("L6fSwitchPorts.svelte");
  assert.doesNotMatch(s, /op: "set_node"/);                               // was a set_node, then a set_switch: two undo steps
  assert.match(s, /out\[serial \? "serial" : "ethernet"\] = count/);
  const { applyOp } = await import("../src/lib/model.js");
  const { inverse } = await import("../src/lib/history.js");
  const lab = { nodes: { 4: { id: 4, type: "ethswitch", ethernet: 8, interfaces: {} } }, networks: {}, lines: {}, texts: {}, pictures: {} };
  const op = { op: "set_switch", id: 4, attrs: { ethernet: 12, switchports: "11=access 20" } };
  assert.deepEqual(inverse(lab, op), { op: "set_switch", id: 4, attrs: { ethernet: 8, switchports: "" } });
  const after = applyOp(lab, op);
  assert.equal(after.nodes[4].ethernet, 12);
});
