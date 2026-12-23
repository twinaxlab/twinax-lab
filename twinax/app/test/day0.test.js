import { test } from "node:test";
import assert from "node:assert/strict";
import { day0Path, day0Badge, day0How, canReset, resetWords, bytes, day0Said, isNetlab, fromOtherTool, otherToolName } from "../src/lib/day0.js";

test("the day-0 routes and what each tile says", () => {
  assert.equal(day0Path("L", 3), "/v1/labs/L/nodes/3/day0");
  assert.equal(day0Path("L", 3, "user-data"), "/v1/labs/L/nodes/3/day0/user-data");
  assert.equal(day0Badge({ source: "lab" }), "Saved in the lab");
  assert.equal(day0Badge({ source: "yours" }), "Changed by you");
  assert.equal(day0How({ how: "file", path: "/etc/frr/frr.conf" }), "Given as a file (/etc/frr/frr.conf) at its first boot");
  assert.equal(day0How({ how: "disk" }), "Given on its config disk at its first boot");
  assert.match(day0How({ how: null }), /kept as you wrote it/);
  assert.equal(canReset({ altered: true, source: "yours", reset: true }), true);
  assert.equal(canReset({ altered: false, source: "type", reset: false }), false);
  // review 1, item 3: an old lab's saved startup config whose type has no text of its own is never offered a reset
  assert.equal(canReset({ altered: true, source: "lab", lab_config: true, reset: false }), false);
  assert.match(resetWords({ name: "startup-config", lab_config: true }), /lab's startup config.*keeps a copy/);   // glossary: twinax lab, short sentences
  assert.equal(day0Badge({ source: "none" }), "None saved in the lab");
  assert.equal(bytes("é"), 2);
});

test("review 2, item 4: an export, import or clone says what became of the day-0 texts", () => {
  assert.equal(day0Said({ day0_files: 2 }), " It carries 2 day-0 files.");
  assert.equal(day0Said({ day0_files: 0 }), "");
  assert.match(day0Said({ day0_error: "the devices' day-0 texts are not in this file: x" }), /not in this file/);
  assert.equal(day0Said({ day0: { restored: 1, refused: [{ node: "dns1", file: "env", why: "line 1 is not NAME=value" }] } }),
    " 1 day-0 file came with it. Not taken: env of dns1 (line 1 is not NAME=value).");
  assert.equal(day0Said({ day0: { copied: 3 } }), " 3 day-0 files came with it.");
  assert.match(day0Said({ day0: { error: "the devices' day-0 texts were not copied: disk full" } }), /not copied/);
  assert.equal(day0Said({ lab: "/x.yaml" }), "");
});

import { overLimit, limitWords } from "../src/lib/day0.js";

test("rebase 12-02: a day-0 file's size is shown against the limit of the way it reaches the device; over it, Save is off", () => {
  const f = { name: "user-data", how: "disk", max_bytes: 65536 };
  assert.equal(limitWords("abc", f), "3 of 65 536 bytes");
  assert.equal(overLimit("x".repeat(65536), f), false);
  assert.equal(overLimit("x".repeat(65537), f), true);
  assert.match(limitWords("x".repeat(65537), f), /^65 537 of 65 536 bytes: over the limit of its config disk, shorten it to save$/);
  assert.match(limitWords("x".repeat(9), { how: "console", max_bytes: 8 }), /typing into its console/);
  assert.equal(limitWords("ab", { how: "file" }), "2 bytes");                     // no limit named by the server: just the size
});

import fs from "node:fs";
const dlg = fs.readFileSync(new URL("../src/Dialogs.svelte", import.meta.url), "utf8");

test("rebase 12-02: the day-0 popup is the config popup in today's style, read in full before it can be edited", () => {
  // both reads answer before anything shows (no empty box that fills); only the latest read counts
  assert.match(dlg, /Promise\.all\(\[old, day0\]\)\.then\(\(\[o, d\]\) => \{\s*if \(seq !== configSeq\) return;/);
  // one tab per file (the ds Tabs), the source as a Chip, the reset through the one Confirm, the limit named
  assert.match(dlg, /<Tabs label="Day-0 files" attr="data-day0"/);
  assert.match(dlg, /<Chip tone=\{d0text\[d0file\.name\] !== d0file\.text \? "warn" : d0file\.altered \? "info" : "neutral"\}>/);
  assert.match(dlg, /pconfirm\(resetWords\(f\), async \(\) => \{/);
  assert.match(dlg, /data-day0-limit>\{limitWords\(/);
  assert.match(dlg, /if \(d0\) return saveDay0\(\);/);
  assert.match(dlg, /config: titled\("Startup config", x\.node\)/);
});

test("a netlab topology is told from a lab of twinax's own and from a containerlab one", () => {
  assert.ok(isNetlab("name: x\nnodes: [ a, b ]\nlinks: [ a-b ]\n"));
  assert.ok(!isNetlab("format: 1\nlab:\n  name: x\nnodes:\n"));
  assert.ok(!isNetlab("name: x\ntopology:\n  nodes:\n    a:\n"));
});

test("CML, VIRL and Kathara files are told apart from twinax's own and named (release G step 2)", () => {
  const cml = "lab:\n  title: t\n  version: 0.2.2\nnodes:\n  - id: n0\nlinks: []\n";
  assert.ok(fromOtherTool(cml));
  assert.ok(!fromOtherTool("format: 1\nlab:\n  name: x\nnodes:\n"));
  assert.ok(!fromOtherTool("version: 1\nid: x\nname: y\ntopology:\n  nodes: []\n"));
  assert.ok(fromOtherTool('<?xml version="1.0"?>\n<topology xmlns="http://www.cisco.com/VIRL" schemaVersion="0.9">'));
  assert.ok(!fromOtherTool('<?xml version="1.0"?>\n<lab name="x" version="1">'));
  assert.ok(fromOtherTool('LAB_NAME="ospf"\npc1[0]="A"\nr1[0]=A\n'));
  assert.ok(!fromOtherTool('version: 1\nname: y\ntopology:\n  nodes:\n    - name: h1\n      config: |\n        IPS[0]=10.0.0.1\n'));   // a twinax lab whose script has a lab.conf-like line
  assert.equal(otherToolName('LAB_NAME="ospf area"\npc1[0]=A\n', "lab.conf"), "ospf area");
  assert.equal(otherToolName(cml, "my lab!.yaml"), "my lab_");
  assert.equal(otherToolName("", "branch.virl"), "branch");
});

test("giving a file back names the text it goes back to", () => {
  assert.match(resetWords({ name: "frr.conf", planned: true }), /^Give frr\.conf back to the planned text\? /);
  assert.match(resetWords({ name: "daemons" }), /^Give daemons back to its type's text\? /);
});
