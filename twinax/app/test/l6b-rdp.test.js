// The remote desktop's loader and words (src/lib/l6b-rdp.js): the client comes from this server only, once, and what
// it reports is said in words.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { loadRdp, whenReady, rdpProblem, rdpSize } from "../src/lib/l6b-rdp.js";

test("the client is loaded from this server's own folder, once, element first", async () => {
  const asked = [], inits = [];
  const load = async (url) => { asked.push(url); return { init: async (level) => inits.push(level), Backend: { name: "rdp" } }; };
  const a = await loadRdp(load), b = await loadRdp(load);
  assert.equal(a, b);
  assert.deepEqual(asked, ["/static/vendor/iron-remote-desktop.js", "/static/vendor/iron-remote-desktop-rdp.js"]);
  assert.deepEqual(inits, ["ERROR"]);
  const src = fs.readFileSync(new URL("../src/lib/l6b-rdp.js", import.meta.url), "utf8");
  assert.doesNotMatch(src, /https?:\/\//);                         // never a CDN
});

test("what the client reports is said in words", () => {
  const err = (kind, status) => ({ kind: () => kind, rdcleanpathDetails: () => (status ? { httpStatusCode: status } : undefined), backtrace: () => "x" });
  assert.equal(rdpProblem(err(1)), "Wrong user name or password");
  assert.equal(rdpProblem(err(4, 409)), "The device's remote desktop does not answer yet");
  assert.equal(rdpProblem(err(4, 503)), "The device's remote desktop could not be reached");
  assert.match(rdpProblem(err(6)), /needs TLS: set its security layer to SSL \(TLS\)/);
  assert.match(rdpProblem(err(4, 426)), /security layer to SSL \(TLS\)/);   // the gateway's own word for it (C2-18)
  assert.equal(rdpProblem(err(0)), "The remote desktop session could not be opened");
  assert.equal(rdpProblem(new Error("The remote desktop client could not be loaded from this server")), "The remote desktop client could not be loaded from this server");
  assert.equal(rdpProblem(undefined), "The remote desktop session could not be opened");
});

test("the desktop asked for is the pane's size, even, within what a guest takes", () => {
  assert.deepEqual(rdpSize({ clientWidth: 1281, clientHeight: 721 }), { width: 1280, height: 720 });
  assert.deepEqual(rdpSize({ clientWidth: 300, clientHeight: 200 }), { width: 800, height: 600 });
  assert.deepEqual(rdpSize({ clientWidth: 9000, clientHeight: 5000 }), { width: 3840, height: 2160 });
  assert.deepEqual(rdpSize(null), { width: 800, height: 600 });
});

// The client's element as the page sees it: listeners, and a start that asks the clipboard what it allows.
function element(start) {
  const on = {};
  return { addEventListener: (type, fn) => { on[type] = fn; }, ready: (ui) => on.ready({ detail: { irgUserInteraction: ui } }), start };
}

test("the client is ready when it says so, and a client that never starts is a sentence, not a wait for ever", async () => {
  const el = element(), env = { isSecureContext: false, navigator: {} };
  assert.equal(await whenReady(el, () => setTimeout(() => el.ready("ui"), 5), { env }), "ui");
  await assert.rejects(whenReady(element(), () => {}, { wait: 20, env }), /did not start in this browser/);
});

test("a browser that cannot be asked about reading the clipboard is never made to read it while the client starts", async () => {
  const reads = [];
  const clipboard = Object.create({ read: async () => { reads.push(1); return new Promise(() => {}); }, readText: async () => "" });   // read: waits for the viewer, as Firefox
  const firefox = { isSecureContext: true, navigator: { clipboard, permissions: { query: async () => { throw new TypeError("no such permission"); } } } };
  const el = element();
  const seen = [];
  const ui = await whenReady(el, () => {                        // what the client does at its start: is there a read at all?
    seen.push(firefox.navigator.clipboard.read != null, firefox.navigator.clipboard.readText != null);
    if (firefox.navigator.clipboard.read != null) firefox.navigator.clipboard.read();
    setTimeout(() => el.ready("ui"), 5);
  }, { env: firefox });
  assert.equal(ui, "ui");
  assert.deepEqual(seen, [false, true]);                        // text-only for this start
  assert.deepEqual(reads, []);
  assert.equal(typeof firefox.navigator.clipboard.read, "function");   // and as it was afterwards
  const asked = [];
  const chromium = { isSecureContext: true, navigator: { clipboard, permissions: { query: async (q) => { asked.push(q.name); return { state: "prompt" }; } } } };
  const el2 = element();
  await whenReady(el2, () => { seen.push(chromium.navigator.clipboard.read != null); setTimeout(() => el2.ready("ui"), 5); }, { env: chromium });
  assert.deepEqual([asked, seen[2]], [["clipboard-read"], true]);     // a browser that can say is left alone
  const plain = { isSecureContext: false, navigator: { clipboard, permissions: { query: async () => { throw new Error("never asked"); } } } };
  const el3 = element();
  await whenReady(el3, () => { seen.push(plain.navigator.clipboard.read != null); setTimeout(() => el3.ready("ui"), 5); }, { env: plain });
  assert.equal(seen[3], true);                                  // plain HTTP: the client does not touch the clipboard at all
});

test("the remote desktop's box stays in the page when the view changes (audit 12-08, M63)", () => {
  const src = fs.readFileSync(new URL("../src/L6bScreen.svelte", import.meta.url), "utf8");
  assert.match(src, /class:hidden=\{view !== "rdp" \|\| !up\} bind:this=\{rdpBox\}/);
  assert.doesNotMatch(src, /\{#if view === "rdp"\}\s*<div class="stage"/);
});

test("a remote-desktop device does not start the screen viewer behind its sign-in form (audit 12-08, M25)", () => {
  const src = fs.readFileSync(new URL("../src/L6bScreen.svelte", import.meta.url), "utf8");
  assert.match(src, /if \(view === "screen" && up\) \{ asked = true; connect\(\); \}/);
  assert.match(src, /let status = \$state\(""\)/);
  assert.doesNotMatch(src, /ro\.observe\(box\);\s*connect\(\);/);
});

