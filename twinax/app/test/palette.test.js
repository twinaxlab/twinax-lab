// The palette (engine step 7) brought onto today's device panel and Add device popup (rebase 12-02).
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { paletteSections, KIND_WORD } from "../src/lib/catalog.js";
import { onPalette, openPalette, readPalette, installed, paletteShown, _reset } from "../src/lib/palette.js";

const PAL = { groups: [
  { kind: "router", types: [{ id: "frr", label: "FRR", kind: "router", installed: true, measured: true, ready_s: 6.8, ram_mb: 40 },
                            { id: "iol", label: "Cisco IOL", kind: "router", installed: true, measured: false, has_ready_line: true }] },
  { kind: "switch", types: [{ id: "viosl2", label: "vIOS-L2", kind: "switch", installed: true, measured: true, ready_s: 92, ram_mb: 768 }] },
  { kind: "service", types: [{ id: "svc-dns", label: "DNS server", kind: "service", installed: false, get: "build" }] },
] };

test("one kind: its types in the server's order (fastest first), no heading; All and typed words: one section per kind", () => {
  assert.deepEqual(paletteSections(PAL, "Routers").map((s) => [s.g, s.items.map((t) => t.id)]), [[null, ["frr", "iol"]]]);
  assert.deepEqual(paletteSections(PAL, "Services")[0].items.map((t) => t.id), ["svc-dns"]);
  assert.deepEqual(paletteSections(PAL, "All devices").map((s) => s.g), ["Routers", "Switches", "Services"]);
  assert.deepEqual(paletteSections(PAL, "Routers", "dns").map((s) => [s.g, s.items.map((t) => t.id)]), [["Services", ["svc-dns"]]]);   // words search every kind
  assert.deepEqual(paletteSections(PAL, "Security devices"), [{ g: null, items: [] }]);
  assert.equal(paletteSections(null, "Routers"), null);                                    // no palette yet: the template list
  assert.equal(KIND_WORD.host, "Hosts");
});

test("the shared reading: the first one shows at once; a newer one only when a list opens; an arrived image changes only its tile", async () => {
  _reset();
  let seen = null, n = 0;
  onPalette((p) => (seen = p));
  const A = { groups: [{ kind: "router", types: [{ id: "a" }, { id: "b" }] }] };
  const B = { groups: [{ kind: "router", types: [{ id: "b" }, { id: "a" }] }] };
  const read = async () => (++n === 1 ? A : B);
  await readPalette(read);
  assert.equal(seen, A);                                    // nothing was shown: the first reading at once
  await readPalette(read);
  assert.equal(seen, A);                                    // a newer reading waits: tiles never move under the hand
  openPalette(read);
  assert.equal(seen, B);                                    // shown when a list opens
  await new Promise((r) => setTimeout(r));                  // its background read settles
  const S = { groups: [{ kind: "service", types: [{ id: "svc-dns", installed: false, get: "build" }, { id: "x", installed: false }] }] };
  _reset(); onPalette((p) => (seen = p)); await readPalette(async () => S);
  installed("svc-dns", async () => S);
  assert.deepEqual(paletteShown().groups[0].types.map((t) => [t.id, t.installed]), [["svc-dns", true], ["x", false]]);
  _reset();
});

const dev = fs.readFileSync(new URL("../src/Devices.svelte", import.meta.url), "utf8");
const dlg = fs.readFileSync(new URL("../src/Dialogs.svelte", import.meta.url), "utf8");
const cmds = fs.readFileSync(new URL("../src/lib/commands.js", import.meta.url), "utf8");

test("the device picker (row 44): tiles, the search first, Enter adds the first match, a missing image says so in words", () => {
  assert.match(dev, /\{ value: "Services", label: "Services" \}/);
  assert.match(dev, /const sections = \$derived\(paletteSections\(palette, open, q\) \?\? /);         // the template list stays the fallback
  assert.match(dev, /const press = \(d\) => \{ if \(!blocked\) \(d\.installed \? onAdd/);
  assert.match(dev, /e\.key === "Enter" && q\.trim\(\) && flat\[0\]/);                                // an empty search adds nothing
  assert.match(dev, /onclick=\{\(e\) => \{ if \(e\.detail < 2\) press\(d\); \}\}/);                // a double-click is one device
  assert.match(dev, /<Chip tone="warn">Needs its image<\/Chip>/);
  assert.match(dev, /<small data-facts>\{facts\}<\/small>/);
});

test("Add device opens the one picker; Get its image is one ds popup with progress and one sentence on failure", () => {
  const app = fs.readFileSync(new URL("../src/App.svelte", import.meta.url), "utf8");
  assert.match(app, /if \(kind === "adddevice"\) \{ shownAs = \"topology\"; forList = !!spot; setLayout\(\{ palette: true \}\); return; \}/);
  assert.ok(!dlg.includes("adddevice"), "a second list of devices");
  assert.match(dlg, /\{#if job\?\.state === "running"\}<Meter label="Progress"/);
  assert.match(dlg, /data-get-failed[^\n]*\{job\.reason\}/);
  assert.match(dlg, /\{job\?\.state === "failed" \? "Try again" : \(GET_WORDS\[a\.tile\.get\] \|\| GET_WORDS\.pull\)\.title\}/);
  assert.match(dlg, /if \(job\?\.installed\) \{ installed\(t\.id\); act\("imagecame"\); \}/);
  assert.match(dlg, /clearInterval\(jobTimer\); jobTimer = null;/);          // no poll left running after close
  assert.match(cmds, /N\("node\.config", "Startup config", 3,/);                                    // in the Device menu and the device's menu
});

import { backdropCloses, OPEN_GRACE_MS } from "../src/ds/logic.js";
test("review 3, item 5: a popup opened by a click ignores a backdrop press for its first moments", () => {
  const el = {};
  assert.equal(OPEN_GRACE_MS, 400);
  assert.equal(backdropCloses(el, el, 1000, 1150), false);       // the second press of the double-click that opened it
  assert.equal(backdropCloses(el, el, 1000, 1400), true);        // a real outside click
  assert.equal(backdropCloses({}, el, 1000, 5000), false);       // a press inside is never a close
  const dlg = fs.readFileSync(new URL("../src/ds/Dialog.svelte", import.meta.url), "utf8");
  assert.match(dlg, /function down\(e\) \{ if \(backdropCloses\(e\.target, el, openedAt, performance\.now\(\)\)\) request\(\); \}/);
  assert.match(dlg, /if \(open && !el\.open\) \{ openedAt = performance\.now\(\);/);
});
