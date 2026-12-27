// What Duet's check of the fixes found in the page (12-27): each red on the code before.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { decode, encode, paragraphs, plain, readItem, sanitize } from "../src/lib/texts.js";
import * as cfg from "../src/lib/l6c-configs.js";
import * as api from "../src/lib/api.js";
import * as live from "../src/lib/live.js";
import { deviceFilter } from "../src/lib/captures.js";
import { Keys } from "../src/lib/l6b-keys.js";
const src = (f) => fs.readFileSync(new URL("../src/" + f, import.meta.url), "utf8");

test("V-8: a text of many open tags never holds the page", () => {
  const N = 9000, wrap = (x) => `<div id="customText1" class="customShape" style="left:1px;top:1px">${x}</div>`;
  for (const x of ["<a ".repeat(N), '<a "'.repeat(N), "<".repeat(4 * N), "<p ".repeat(N), "<a".repeat(3 * N), "<p".repeat(3 * N), "<" + "a".repeat(6 * N), "<aaaa".repeat(N)]) {
    const t = Date.now();
    sanitize(x); plain(x); readItem(encode(wrap(x))); decode(encode(wrap(x))); paragraphs(x);
    assert.ok(Date.now() - t < 1500, `${x.slice(0, 4)}: ${Date.now() - t} ms`);
  }
  assert.equal(sanitize('<p style="left:1px">a<br/>b</p><b>c</b>'), '<p style="left:1px">a<br/>b</p><b>c</b>');
  assert.equal(plain('<p style="color:red">one <b>two</b></p>').trim(), "one two");
});

test("V-6: a save that read some devices only says which", () => {
  assert.equal(cfg.exportShort({ results: [{ node: 1, result: "exported" }] }), false);
  assert.equal(cfg.exportShort({ results: [{ node: 1, result: "exported" }, { node: 2, result: "skipped" }] }), true);
  assert.equal(cfg.exportShort(null), false);
  for (const f of ["panels/Configs.svelte", "panels/Git.svelte"]) assert.match(src(f), /exportShort\(/, f);
});

test("B-306: a device with no startup config is told from a failure by the words the page itself has", () => {
  assert.ok(api.NO_CONFIG);
  assert.match(src("Dialogs.svelte"), /configBad === NO_CONFIG/);
});

test("C-308: a sentence with a web address in it is shown, whatever the address holds", () => {
  const said = "This list could not be read: https://lists.example/a/list.json answered 404";
  assert.equal(api.humanize(409, said).text, said);
  assert.ok(!api.readable("json is required")); assert.ok(!api.readable("invalid json at https://lists.example/a"));
});

test("V-38: a stray quote in a tag does not make text of a drawing", () => {
  const unl = fs.readFileSync(new URL("../../tests/labcorpus/synthetic-objects.unl", import.meta.url), "utf8");
  const drawn = [...unl.matchAll(/<data>([^<]+)<\/data>/g)].map((m) => decode(m[1].trim()).inner).filter((h) => /"=""/.test(h));
  assert.ok(drawn.length, "the sample holds one");
  for (const h of drawn) { const s = sanitize(h); assert.match(s, /<rect [^>]*stroke-dasharray="10,5"[^>]*>/); assert.doesNotMatch(s, /&lt;/); }
  assert.equal(sanitize('<p title="a>b">x</p>'), '<p title="a&gt;b">x</p>');
  assert.equal(sanitize("<p align = 'left' \">x</p>"), '<p align="left">x</p>');
  for (const x of ['<a ="'.repeat(20000), '<a ="x"'.repeat(12000), `<a ${'="x"'.repeat(30000)}`, "<a =" + " ".repeat(60000), "<a " + "= ".repeat(30000)]) {
    const t = Date.now(); sanitize(x); assert.ok(Date.now() - t < 1500, `${x.slice(0, 8)}: ${Date.now() - t} ms`);
  }
});

test("V-37: on a Mac, Shift pressed while Cmd is held stays down until it is let go", () => {
  const sent = [], k = new Keys((down, sym) => sent.push(`${down ? "+" : "-"}${sym.toString(16)}`), true);
  k.press({ key: "Meta", code: "MetaLeft", metaKey: true }); k.press({ key: "Shift", code: "ShiftLeft", metaKey: true });
  assert.equal(sent.filter((x) => x.startsWith("-")).length, 0);
  k.press({ key: "a", code: "KeyA", metaKey: true });
  assert.equal(sent.filter((x) => x.startsWith("-")).length, 1);
  k.release({ code: "ShiftLeft", key: "Shift" });
  assert.equal(sent.filter((x) => x.startsWith("-")).length, 2);
});

test("C-104: edits the server has not taken are counted, and leaving with them asks", () => {
  const all = [], WS = class { constructor() { all.push(this); this.readyState = 0; } send() {} close() {} };
  const c = live.connect("/a.yaml", {}, { WebSocketImpl: WS, location: { protocol: "http:", host: "h" }, page: {} });
  assert.equal(c.unsent, 0);
  c.send({ op: "move" }); assert.equal(c.unsent, 1, "the line is down");
  all[0].readyState = 1; all[0].onopen(); all[0].onmessage({ data: '{"type":"hello"}' }); assert.equal(c.unsent, 1, "sent, not answered");
  all[0].onmessage({ data: JSON.stringify({ type: "ack", cid: "other" }) }); assert.equal(c.unsent, 1);
  c.close();
  const a = src("App.svelte");
  assert.match(a, /addEventListener\("beforeunload", waiting\)/); assert.match(a, /case "reload": location\.reload\(\); break;/);
  assert.match(src("SignedOut.svelte"), /writing\(\) \|\| !!session\.unsent\?\.\(\)/);
});

test("the screens Duet's last part names", () => {
  assert.match(src("ConsolePage.svelte"), /<L6bScreen [^\n]*\{share\}/);                                  // V-33
  const d = src("Dialogs.svelte");
  assert.match(d, /busy && !answers \? false/); assert.match(d, /disabled=\{busy && !answers\}>\{busy && answers \? "Close" : "Cancel"\}/);     // V-34
  assert.match(d, /act\("imagewatch", t\.id\)/); assert.match(src("MissingImages.svelte"), /if \(start\) act\("imagewatch", id\)/);
  assert.match(src("L6bScreen.svelte"), /pasted = null; await tick\(\); setTimeout\(\(\) => typeText\(t\)\)/);   // V-36
  const o = src("OpenLab.svelte");
  assert.match(o, /catch \(e\) \{ refused = e\.message; \}/); assert.match(o, /\{#if canEdit\}<button[^\n]*data-restore/);   // V-42
  assert.match(src("Inspector.svelte"), /nodeId; devices;/);                                               // C-204
  assert.match(src("Console.svelte"), /if \(!term\) again = setTimeout\(draw, 3000\)/);                     // C-510
});

test("V-44: Only this device names the captured port first; V-45: the desktop window's buttons ask nothing", () => {
  const ports = Object.fromEntries(Array.from({ length: 12 }, (_, i) => [i, { mac: `50:00:00:01:00:${String(i).padStart(2, "0")}`, ipv4: [`203.0.113.${i}`] }]));
  const f = deviceFilter(Object.values(ports), ports[9]);
  assert.ok(f.startsWith("eth.addr == 50:00:00:01:00:09 || ")); assert.ok(f.length <= 200); assert.equal(f.split("00:09").length, 2);
  assert.match(src("PacketViewer.svelte"), /deviceFilter\(Object\.values\(ifs\), ifs\[port\]\)/);
  for (const p of ["App.svelte", "panels/TopoMaps.svelte", "panels/Workbook.svelte"]) assert.match(src(p), /\(e\) => \{ if \([^\n]*asking\(\)/, p);
});

test("V-49: edits that waited are never sent under another account", () => {
  const all = [], told = [], WS = class { constructor() { all.push(this); this.readyState = 0; this.sent = []; } send(d) { this.sent.push(JSON.parse(d)); } close() {} };
  const c = live.connect("/a.yaml", { me: "kari", onOther: (n) => told.push(n) }, { WebSocketImpl: WS, location: { protocol: "http:", host: "h" }, page: {}, backoff: () => 1 });
  const hello = (me) => { const w = all.at(-1); w.readyState = 1; w.onopen(); c.send({ op: "move" }); w.onmessage({ data: JSON.stringify({ type: "hello", me }) }); return w; };
  assert.equal(hello("ola").sent.length, 0); assert.deepEqual(told, ["ola"]); assert.equal(c.unsent, 1);
  return new Promise((r) => setTimeout(r, 20)).then(() => { assert.equal(hello("kari").sent.filter((m) => m.type === "op").length, 2); c.close(); });
});

test("C-207: a download or upload started on the Images page is followed in the lab", () => {
  assert.match(src("App.svelte"), /untrack\(\(\) => \{ imageCame\(\); watchImage\(\); \}\)/);
  assert.match(src("panels/Store.svelte"), /onstart\(\); tick\(\);/); assert.match(src("Pages.svelte"), /onstart=\{\(\) => act\("imagewatch"\)\}/);
});
