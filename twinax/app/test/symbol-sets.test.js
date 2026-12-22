// F30, F55: symbol sets are named by how they look, never after a company or product; the current symbol is marked.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { iconSets } from "../src/lib/catalog.js";
import { iconName } from "../src/lib/devicons.js";

const COMPANIES = /affinity|ibm|carbon|red ?hat|gns3|eve-?ng|cisco|juniper|arista|fortinet|vmware|pnetlab|cml/i;
const shipped = fs.readdirSync(new URL("../../symbols/", import.meta.url)).filter((f) => /\.(svg|png)$/.test(f));

test("no shown set name names a company or product", () => {
  const sets = iconSets([...shipped, "uploaded/uploaded-thing.png", "gns3-affinity-square-red-x.svg"]);
  assert.ok(sets.length >= 4);
  for (const s of sets) assert.ok(!COMPANIES.test(s.name), s.name);
  assert.equal(new Set(sets.map((s) => s.name)).size, sets.length, "every set has its own name");
});

test("a saved choice made before the rename still finds its set (CB-18: gns3-affinity-* names read as twinax-affinity-*)", () => {
  const ids = iconSets(shipped).map((s) => s.id);
  for (const id of ["twinax-affinity-square-blue", "twinax-affinity-circle-blue", "twinax-carbon", "twinax-redhat"]) assert.ok(ids.includes(id), id);
  const legacy = shipped.map((f) => f.replace(/^twinax-affinity-/, "gns3-affinity-"));       // a server that lists the old names
  assert.deepEqual(iconSets(legacy).map((s) => [s.id, s.files.length]), iconSets(shipped).map((s) => [s.id, s.files.length]));
});

test("an old lab's icon name maps to the symbol Change symbol marks as current (F55)", () => {
  const sets = iconSets(shipped), all = sets.flatMap((s) => s.files);
  for (const old of ["Desktop.png", "Router.png", "Switch.png", "Firewall-2D-FGT-S.svg"]) assert.ok(all.includes(iconName(old)), old);
});

test("the app's own markup shows no emoji as an icon (F55)", () => {
  const EMOJI = /[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}\u{2B00}-\u{2BFF}＋⤢]/u;
  for (const f of ["Canvas.svelte", "Devices.svelte", "Inspector.svelte"]) {
    const markup = fs.readFileSync(new URL(`../src/${f}`, import.meta.url), "utf8").replace(/<style>[\s\S]*<\/style>/, "");
    assert.ok(!EMOJI.test(markup), `${f}: ${markup.match(EMOJI)}`);
  }
});

test("the device rail uses twinax's own symbols, not the pictures of unconfirmed origin (F55)", () => {
  const src = fs.readFileSync(new URL("../src/Devices.svelte", import.meta.url), "utf8");
  assert.ok(!/devices_icons/.test(src));
  assert.ok(!/data-cat="link"|onLinkMode/.test(src), "no second Cable button (F7)");
});

test("the blank frame the symbols were drawn in is not offered as a symbol", () => {
  assert.ok(shipped.some((f) => f.endsWith("-template.svg")));
  assert.ok(!iconSets(shipped).some((s) => s.files.some((f) => f.endsWith("-template.svg"))));
});
