// F18 (counts and measured values), D7 (no risk placeholder), D11 (console port out of everyday views), F7 (no plug hint).
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { count, measured, NONE } from "../src/lib/format.js";

const src = fs.readFileSync(new URL("../src/Inspector.svelte", import.meta.url), "utf8");

test("counts are in words: 0 ports, 1 port, 2 ports", () => {
  assert.equal(count(0, "port"), "0 ports");
  assert.equal(count(1, "port"), "1 port");
  assert.equal(count(2, "port"), "2 ports");
  assert.equal(count(1, "cable"), "1 cable");
});

test("zero is a value; no measurement is one dash with no unit", () => {
  assert.equal(measured(0, "%"), "0 %");
  assert.equal(measured(3.8, "%"), "3.8 %");
  assert.equal(measured(null, "%"), NONE);
  assert.equal(measured(undefined, " MB"), NONE);
  assert.equal(measured("", " MB"), NONE);
});

test("the inspector has no Risk placeholder (D7) and no console port in everyday views (D11)", () => {
  assert.ok(!/riskcard|data-risk|Not measured yet|Risk score/i.test(src));
  assert.ok(!/port \$\{port\(|`:\$\{port\(/.test(src), "a console port in the device view or the lab list");
  assert.ok(/data-connection/.test(src) && /consoleUrl\(/.test(src), "the address is behind Connection details, built by lib/consoles.js consoleUrl");
});

test("no hint points at the orange plug any more (F7); no ports-plural slip (F18)", () => {
  assert.ok(!/orange plug/i.test(src));
  assert.ok(!/\} ports</.test(src));
});

test("device state comes from the one state function (F16)", () => {
  assert.ok(/deviceState\(/.test(src));
  assert.ok(/LABEL\[/.test(fs.readFileSync(new URL("../src/Facts.svelte", import.meta.url), "utf8")));
  assert.ok(/data-start-again/.test(fs.readFileSync(new URL("../src/Told.svelte", import.meta.url), "utf8")));
});

test("D6: the test hooks exist only on a page the test proxy marked", () => {
  const app = fs.readFileSync(new URL("../src/App.svelte", import.meta.url), "utf8");
  const con = fs.readFileSync(new URL("../src/Console.svelte", import.meta.url), "utf8");
  assert.ok(/if \(window\.__twinaxTest === 1\) window\.__twinax = \{/.test(app), "window.__twinax made unconditionally");
  assert.ok(/if \(window\.__twinax\) window\.__twinax\.renderMs/.test(app), "the first draw writes to a hook that may not exist");
  assert.ok(/if \(window\.__twinaxTest === 1\) window\.__twinaxTerms/.test(con));
});

test("the startup config: no editing and no Save until it was read; a late answer of an earlier read is ignored", () => {
  const d = fs.readFileSync(new URL("../src/Dialogs.svelte", import.meta.url), "utf8");
  assert.ok(/disabled=\{busy \|\| !!configBad \|\| !configReady \|\| d0over\}/.test(d), "Save is on while the config is being read, or with a day-0 file over its limit");
  assert.ok(/\{:else if !configReady\}<Wait/.test(d));
  assert.ok(/if \(seq !== configSeq\) return;/.test(d), "an earlier read's late answer is not ignored");
});

test("review: the Ports heading counts ports, not cables", async () => {
  const fs = await import("node:fs");
  const s = fs.readFileSync(new URL("../src/Inspector.svelte", import.meta.url), "utf8");
  assert.match(s, /<h3>\{isSwitch\(node\) \? "Cables" : "Ports"\} \{#if [^\n]*?length\}<span class="muted">\{Object\.keys\(node\.interfaces \|\| \{\}\)\.length \+ freePorts\.length\}/);   // the uncabled ones too (row 54)
});

test("a running device with no machine to move to says the server's reason where the Move button would be", () => {
  const i = src.indexOf("data-move onclick={openMove}");
  const block = src.slice(i, src.indexOf("{/if}", i));
  assert.match(block, /\{:else if running\.has\(Number\(node\.id\)\) && !gone\(node\.id\) && !moving\(node\.id\) && mv\.plan\?\.why\}/);
  assert.match(block, /<p class="muted" data-move-why>\{mv\.plan\?\.why\}<\/p>/);
});

test("a machine is offered for a device only when its own `can` says it runs that kind (full review 12-06, C12)", () => {
  const can = src.match(/const CAN = (\{[^\n]*\});/)[1];
  const need = src.match(/const placeNeed = ([^\n]*);/)[1];
  const ok = src.match(/const placeOk = ([^\n]*);/)[1];
  const placeOk = new Function(`const CAN = ${can}; const placeNeed = ${need}; return ${ok};`)();
  const master = { id: "master", can: { qemu: true, vpcs: true, iol: false, container: false, dynamips: false, switch: false } };
  assert.equal(placeOk(master, { type: "qemu" }), true);
  assert.equal(placeOk(master, { type: "iol" }), false, "this server without IOL support");
  assert.equal(placeOk({ id: "m1", can: { switch: true } }, { type: "ethswitch" }), true);
  assert.equal(placeOk({ id: "m1", can: { switch: true } }, { type: "docker" }), false);
  assert.equal(placeOk({ id: "master" }, { type: "iol" }), true, "an older server's tile: as before");
  assert.equal(placeOk(master, { type: "vyos-future" }), true, "a kind the table does not name stays on the master (review D15)");
  assert.equal(placeOk({ id: "m1", can: { qemu: true } }, { type: "vyos-future" }), false);
});

test("every field of a device type's form is in the device settings (12-14: the old platform's form had more than the app showed)", () => {
  const api = fs.readFileSync(new URL("../../eveapi/api.py", import.meta.url), "utf8");
  const body = api.slice(api.indexOf("def template_options"), api.indexOf("def templates("));
  const keys = [...new Set([...body.matchAll(/o\["([a-z_]+)"\]/g)].map((m) => m[1]))];
  // shown elsewhere, or not a setting in twinax: name and icon (their own commands), first MAC (Custom MAC), uuid (kept
  // and generated), cpulimit (every device's CPU is capped by its unit), config (the Configs panel), qemu_version (one QEMU)
  const elsewhere = new Set(["name", "icon", "firstmac", "uuid", "cpulimit", "config", "qemu_version"]);
  assert.ok(keys.length > 15, "the form's keys were not found in eveapi/api.py");
  for (const k of keys.filter((k) => !elsewhere.has(k))) assert.ok(src.includes(`opts.${k} &&`), `the device settings miss ${k}`);
});
