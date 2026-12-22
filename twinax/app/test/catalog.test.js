import { test } from "node:test";
import assert from "node:assert/strict";
import { group, ORDER, search, iconSets, iconLabel, shortName } from "../src/lib/catalog.js";

const DEV = [
  { template: "vpcs", name: "Virtual PC (VPCS)", type: "vpcs", category: "Hosts", icon: "PC-2D-Desktop-Generic-S.svg", custom: false },
  { template: "fortinet", name: "Fortinet FortiGate", type: "qemu", category: "Firewalls", icon: "Firewall-2D-FGT-S.svg", custom: false },
  { template: "docker", name: "Docker.io", type: "docker", category: "Other", icon: "Docker.png", custom: false },
  { template: "csr1000vng", name: "Cisco CSR 1000V", type: "qemu", category: "Routers", icon: "Router.png", custom: false },
  { template: "viosl2", name: "Cisco vIOS Switch", type: "qemu", category: "Switches", icon: "Switch.png", custom: false },
  { template: "linux", name: "Linux", type: "qemu", category: "Servers", icon: "Server.png", custom: true },
];

test("GNS3's grouping: Routers, Switches, End devices, Security devices", () => {
  assert.deepEqual(ORDER, ["Routers", "Switches", "End devices", "Security devices"]);
  const g = Object.fromEntries(group(DEV).map((x) => [x.label, x.items.map((d) => d.template)]));
  assert.deepEqual(g["Routers"], ["csr1000vng"]);
  assert.deepEqual(g["Switches"], ["viosl2"]);
  assert.deepEqual(g["Security devices"], ["fortinet"]);
  assert.deepEqual(g["End devices"].sort(), ["docker", "linux", "vpcs"]);
});

test("search matches name, template and category", () => {
  assert.deepEqual(search(DEV, "forti").map((d) => d.template), ["fortinet"]);
  assert.deepEqual(search(DEV, "security").map((d) => d.template), ["fortinet"]);
  assert.equal(search(DEV, "").length, 6);
});

test("icon sets: twinax's own only (user 2026-11-30), in a fixed order", () => {
  const files = ["Router.png", "twinax-redhat-router.svg", "twinax-affinity-circle-blue-router.svg", "twinax-carbon-firewall.svg",
                 "gns3-affinity-square-blue-switch.svg", "twinax-affinity-square-blue-switch.svg", "uploaded/my-icon.png"];
  const s = iconSets(files);
  assert.deepEqual(s.map((x) => x.id), ["twinax-affinity-square-blue", "twinax-affinity-circle-blue", "twinax-carbon", "twinax-redhat", "twinax-uploaded"]);
  assert.deepEqual(s[0].files, ["twinax-affinity-square-blue-switch.svg"]);  // CB-18: an old name is read as the renamed file, listed once
  assert.deepEqual(s.map((x) => x.name), ["Square", "Round", "Outline", "Solid", "Uploaded"]);     // F30: by look, ids unchanged
  assert.equal(iconLabel("twinax-affinity-circle-blue-router.svg"), "Router");
  assert.equal(iconLabel("gns3-affinity-circle-blue-router.svg"), "Router");       // the legacy alias reads the same        // F26: names, not slugs
  assert.equal(iconLabel("twinax-carbon-switch-layer-3.svg"), "Layer 3 switch");
  assert.equal(iconLabel("uploaded/my-icon.png"), "My icon");
});

test("F26: every shipped symbol has a readable name (curated, else the file name cleaned), never a slug", async () => {
  const { iconLabel } = await import("../src/lib/catalog.js");
  const { readdirSync } = await import("node:fs");
  const dir = new URL("../../symbols/", import.meta.url);
  const files = readdirSync(dir).filter((f) => /\.svg$/.test(f));
  for (const f of files) {
    const n = iconLabel(f);
    assert.ok(n && /^[A-Z]/.test(n) && !/[_]|\.svg$|\d$/.test(n.replace(/\(\d+\)$/, "").replace(/, style \d+$/, "").replace(/ \d$/, "")), `${f} -> "${n}"`);
  }
  assert.equal(iconLabel("twinax-affinity-square-blue-scull.svg"), "Skull");
  assert.equal(iconLabel("twinax-affinity-square-blue-dna2.svg"), "DNA strand");
  // row 20: no symbol is named by a bare variant number ("Firewall 3"); each says what it shows
  for (const f of files) assert.doesNotMatch(iconLabel(f), /^[A-Za-z]+ \d$/, `${f} -> "${iconLabel(f)}"`);
  assert.equal(iconLabel("twinax-affinity-square-blue-firewall3.svg"), "Skip");
});

import { tileFacts, KIND_OF } from "../src/lib/catalog.js";

const PAL = { groups: [
  { kind: "router", types: [{ id: "frr", label: "FRR", kind: "router", installed: true, measured: true, ready_s: 6.84, ram_mb: 40, has_ready_line: true },
                            { id: "iol", label: "Cisco IOL", kind: "router", installed: true, measured: false, has_ready_line: true }] },
  { kind: "service", types: [{ id: "svc-dns", label: "DNS server", kind: "service", installed: false, get: "build", measured: false }] },
] };

test("a tile says its measured time to ready and nothing else (row 44)", () => {
  assert.equal(tileFacts(PAL.groups[0].types[0]), "ready in 6.8 s");
  assert.equal(tileFacts(PAL.groups[0].types[1]), "");                      // not measured: nothing, never "not measured yet"
  assert.equal(tileFacts(PAL.groups[1].types[0]), "");                      // its image is missing: the tile's chip says so
  assert.equal(tileFacts({ installed: true, measured: true, ready_s: 36.6 }), "ready in 37 s");
  assert.equal(KIND_OF["Security devices"], "firewall");
});

test("a parked device says why before anything else (vQFX, 12-09)", () => {
  assert.equal(tileFacts({ installed: true, measured: true, ready_s: 6.8, note: "Not yet supported: x" }), "Not yet supported: x");
});

import { paletteAtOpen, markInstalled } from "../src/lib/catalog.js";

test("review 1, item 12: the dock shows the last reading at once; a new one waits for the next opening", () => {
  const old = { groups: [{ kind: "router", types: [{ id: "a" }, { id: "b" }] }] };
  const fresh = { groups: [{ kind: "router", types: [{ id: "b" }, { id: "a" }] }] };
  assert.equal(paletteAtOpen(old, null), old);
  assert.equal(paletteAtOpen(old, fresh), fresh);
  assert.equal(paletteAtOpen(null, null), null);
  const m = markInstalled({ groups: [{ kind: "service", types: [{ id: "svc-dns", installed: false, get: "build" }, { id: "x", installed: false }] }] }, "svc-dns");
  assert.deepEqual(m.groups[0].types.map((t) => [t.id, t.installed, t.get]), [["svc-dns", true, undefined], ["x", false, undefined]]);
});

test("row 91: a custom device type's short name comes from the name typed, free and fit for a folder", () => {
  assert.equal(shortName("Twin firewall"), "twinfirewall");
  assert.equal(shortName("2 Routeurs d'accès"), "routeursdacces");
  assert.equal(shortName("linux", ["linux", "linux2"]), "linux3");
  assert.equal(shortName("  !! "), "");
});
