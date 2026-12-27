// The last findings of the final audit in the page, each with the case it was found by.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { again } from "../src/lib/again.js";
import { deviceFilter } from "../src/lib/captures.js";
import { ask, asking } from "../src/lib/desktop.js";
import { create } from "../src/lib/history.js";
const src = (f) => fs.readFileSync(new URL("../src/" + f, import.meta.url), "utf8");

test("a failed piece is sent again, a refused one never, a cancelled one no more", async () => {
  const wait = async () => {}, bad = (code) => Object.assign(new Error("x"), { code });
  let n = 0;
  assert.equal(await again(async () => { if (++n < 4) throw bad([0, 503, 500][n - 1]); return "ok"; }, { wait }), "ok");
  for (const code of [400, 403, 404, 409, 507]) { n = 0; await assert.rejects(again(async () => { n++; throw bad(code); }, { wait })); assert.equal(n, 1); }
  n = 0; await assert.rejects(again(async () => { n++; throw bad(0); }, { wait })); assert.equal(n, 6);
  n = 0; await assert.rejects(again(async () => { n++; throw bad(0); }, { wait, stop: () => n > 1 })); assert.equal(n, 2);
  for (const f of ["panels/Store.svelte", "admin/MoveIn.svelte", "admin/L6gUpdate.svelte"]) assert.match(src(f), /await again\(/, f);
});

test("Only this device: whole addresses only, its MACs first", () => {
  const ports = Array.from({ length: 4 }, (_, i) => ({ mac: `50:00:00:01:00:0${i}`, ipv4: [`10.0.${i}.1`], ipv6: [`fe80::5200:ff:fe01:${i}`] }));
  const f = deviceFilter(ports);
  assert.ok(f.length <= 200); assert.ok(f.startsWith("eth.addr == 50:00:00:01:00:00 || "));
  for (const p of f.split(" || ")) assert.match(p, /^(eth|ip|ipv6)\.addr == [0-9a-f:.]+$/);
  assert.equal(f.split(" || ").filter((p) => p.startsWith("eth")).length, 4);
  assert.equal(deviceFilter([]), "");
});

test("the desktop window's own buttons are no leaving of the page", async () => {
  const w = { location: {} };
  assert.equal(asking(), false); ask("min", w); assert.equal(w.location.href, "twinax-window:min"); assert.equal(asking(), true);
  await new Promise((r) => setTimeout(r, 350)); assert.equal(asking(), false);
  assert.match(src("panels/TopoMaps.svelte"), /if \(asking\(\)\) return;/);
});

test("a refused edit is no undo step", () => {
  const h = create(); h.push({ op: "move" }, { op: "move" }, "c1"); h.push({ op: "set_node" }, { op: "set_node" }, "c2");
  assert.equal(h.drop(["c2"]), true); assert.equal(h.peek().undo, "move");
  assert.match(src("App.svelte"), /onError: \(m\) => \{[^\n]*history\.drop\(\[m\.cid\]\)/);
  assert.match(src("App.svelte"), /const cid = client\?\.send\(op\);[^]*?history\.push\(op, inv, cid, g\);/, "a move carries its number");
});

test("the terminal program is asked for again after a failed load", async () => {
  let fail = true;
  globalThis.window = { Terminal: 1, FitAddon: { FitAddon: 2 } };
  globalThis.document = { createElement: () => ({ remove() {} }), head: { appendChild: (e) => { if (e.src) queueMicrotask(() => (fail ? e.onerror() : e.onload())); } } };
  const { loadXterm } = await import("../src/lib/xterm.js");
  await assert.rejects(loadXterm()); fail = false;
  assert.deepEqual(await loadXterm(), { Terminal: 1, FitAddon: 2 });
  delete globalThis.window; delete globalThis.document;
});

test("closing a lab says what still waited, before its answers are let go", () => {
  const leave = /function leaveLab\(\) \{([^]*?)\n  \}/.exec(src("App.svelte"))[1];
  assert.ok(leave.indexOf("client?.close") < leave.indexOf("visit++"));
});

// second reader, 12-26
test("a late refusal of a lab left meanwhile closes nothing", async () => {
  const body = /  function travelled\(\) \{[^]*?\n  \}/.exec(src("App.svelte"))[0];
  const go = async (then) => {
    const did = [], location = { pathname: "/lab/a", hash: "" }, window = { history: { replaceState: (...x) => did.push("home") } };
    const run = new Function("location", "window", "did", `let at, labPath = "/z"; const pageOf = () => ({}), labFromUrl = (p) => p, say = () => did.push("say"),
      switchLab = (l) => did.push(l), openLab = () => Promise.reject(new Error("gone")); ${body}; travelled();`);
    run(location, window, did); location.pathname = then; await new Promise((r) => setTimeout(r)); return did;
  };
  assert.deepEqual(await go("/lab/b"), []);
  assert.deepEqual(await go("/lab/a"), ["say", "home", null]);
});

test("a new list of who may use a lab is a change as soon as it is shown", () => {
  const dirty = (r, choosing, now) => new Function("r", "choosing", "mark", "was", `return (${/export const dirty = \(\) => ([^;]+);/.exec(src("LabRights.svelte"))[1]});`)(r, choosing, () => now, "same");
  assert.equal(dirty({ manage: true, listed: false }, true, "same"), true);
  assert.equal(dirty({ manage: true, listed: false }, false, "same"), false);
  assert.equal(dirty({ manage: true, listed: true }, false, "same"), false);
  assert.equal(dirty({ manage: true, listed: true }, false, "other"), true);
  assert.equal(dirty({ manage: false, listed: false }, true, "same"), false);
});
