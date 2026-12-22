import { test } from "node:test";
import assert from "node:assert/strict";
import { readiness, order, STATE_WORD } from "../src/lib/examples.js";

const lab = { id: "a", images: ["L3-ADV.bin", "vios-15"], image_types: { "L3-ADV.bin": ["iol"], "vios-15": ["qemu"] } };

test("D8: plain states, never a provider name", () => {
  assert.ok(!Object.values(STATE_WORD).some((w) => /labfabric/i.test(w)));
  const r = readiness(lab, { iol: { "L3-ADV.bin": { name: "Cisco IOL", status: "installed" } }, qemu: { "vios-15": { name: "Cisco vIOS", status: "available" } } });
  assert.deepEqual(r.rows.map((x) => [x.name, STATE_WORD[x.status], x.tone]), [["Cisco IOL", "Installed", "ok"], ["Cisco vIOS", "In the image store", "info"]]);
  assert.equal(r.all, false);
});

test("D8: a failed image check says Status unknown, never Not installed; while loading, Checking", () => {
  assert.deepEqual(readiness(lab, null, true).rows.map((x) => x.status), ["unknown", "unknown"]);
  assert.deepEqual(readiness(lab, null, false).rows.map((x) => x.status), ["checking", "checking"]);
  assert.deepEqual(readiness({ id: "b", images: ["i86bi-x.bin"] }, null, true).rows.map((x) => [x.name, x.status]), [["Cisco IOL", "unknown"]]);
});

test("D8: labs whose images are all installed come first, the rest keep their order", () => {
  const labs = [{ id: "x" }, { id: "y" }, { id: "z" }, { id: "w" }];
  const ready = { x: { all: false }, y: { all: true }, z: { all: false }, w: { all: true } };
  assert.deepEqual(order(labs, ready).map((l) => l.id), ["y", "w", "x", "z"]);
  assert.equal(readiness({ id: "none", images: [] }, {}).all, true);              // a lab that needs no image is ready
});

import { OWN_IMAGE } from "../src/lib/examples.js";
test("LG-17: labs on free images come before labs that need the user's own vendor image; each of those is marked", async () => {
  const fs = await import("node:fs");
  const labs = [{ id: "v1", own_image: true }, { id: "f1", own_image: false }, { id: "v2", own_image: true }, { id: "f2", own_image: false }];
  assert.deepEqual(order(labs, {}).map((l) => l.id), ["f1", "f2", "v1", "v2"]);
  assert.deepEqual(order(labs, { v2: { all: true } }).map((l) => l.id), ["v2", "f1", "f2", "v1"]);   // what runs here still leads
  const cat = JSON.parse(fs.readFileSync(new URL("../../catalogue/labs.json", import.meta.url), "utf8")).labs;
  const firstOwn = cat.findIndex((l) => l.own_image);
  assert.ok(firstOwn > 0 && cat.slice(firstOwn).every((l) => l.own_image), "the catalogue lists its free-image labs first");
  const card = fs.readFileSync(new URL("../src/Catalogue.svelte", import.meta.url), "utf8");
  assert.match(card, /\{#if l\.own_image && !\(r\.rows\.length && r\.all\)\}<span class="ds-chip warn own" data-cat-own>\{OWN_IMAGE\}<\/span>\{\/if\}/);
  assert.equal(OWN_IMAGE, "Needs your own image");
});
