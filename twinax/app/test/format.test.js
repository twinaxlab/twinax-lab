import { test } from "node:test";
import assert from "node:assert/strict";
import { num } from "../src/lib/format.js";

test("F26: numbers rounded to what they mean", () => {
  assert.equal(num(1.39013671875), "1.39");
  assert.equal(num("0.5"), "0.5");
  assert.equal(num(2), "2");
  assert.equal(num(null), "–");
  assert.equal(num("n/a"), "n/a");
});

test("row 33: a popup's title names its device, and is the action alone without a name", async () => {
  const { titled } = await import("../src/lib/format.js");
  assert.equal(titled("Startup config", { name: "PC1" }), "Startup config: PC1");
  assert.equal(titled("Startup config", undefined), "Startup config");
  const s = (await import("node:fs")).readFileSync(new URL("../src/Dialogs.svelte", import.meta.url), "utf8");
  const titles = /const titleOf = [\s\S]*?\n  const /.exec(s)[0];
  assert.doesNotMatch(titles, /: \$\{x\.(node\??\.)?name/, "no title writes a name it may not have");
});

test("host networks: the server's phrase is shown as a sentence, a card's own name kept", async () => {
  const { sentence } = await import("../src/lib/format.js");
  assert.equal(sentence("an empty bridge, plug a card into it"), "An empty bridge, plug a card into it.");
  assert.equal(sentence("enp3s0, the server's own card"), "enp3s0, the server's own card.");
  assert.equal(sentence(""), "");
});

test("B8: one word set for a machine's state; an unknown key never reaches the screen", async () => {
  const { machineState } = await import("../src/lib/format.js");
  assert.equal(machineState("healthy"), "Online");
  assert.equal(machineState("degraded"), "Slow connection");
  assert.equal(machineState("weird_internal_key"), "Unknown");
  assert.equal(machineState(undefined), "–");
});

test("F36: a confirmation is titled by its question and keeps its consequence", async () => {
  const { confirmParts } = await import("../src/lib/format.js");
  assert.deepEqual(confirmParts("Wipe PC1? Its disk goes back to the image.", "Wipe"), { title: "Wipe PC1?", body: "Its disk goes back to the image." });
  assert.deepEqual(confirmParts("Stop every device in this lab?", "Stop all"), { title: "Stop every device in this lab?", body: "" });
  assert.deepEqual(confirmParts("The current state is lost.", "Reset"), { title: "Reset?", body: "The current state is lost." });
  assert.ok(!/are you sure/i.test(confirmParts("", "").title));
});

test("review: the question ends outside quotes, and a caller's own title keeps the whole text", async () => {
  const { confirmParts } = await import("../src/lib/format.js");
  assert.deepEqual(confirmParts('Restore "works?" now? Every device goes back.', "Restore"), { title: 'Restore "works?" now?', body: "Every device goes back." });
  assert.deepEqual(confirmParts("Imported as /core.yaml. Open it now?", "Open", "Lab imported"), { title: "Lab imported", body: "Imported as /core.yaml. Open it now?" });
});

test("F69 review: kinds and templates in words; an unknown one never shows its key", async () => {
  const { kindLabel, kindCount, templateLabel } = await import("../src/lib/format.js");
  assert.equal(kindLabel("qemu"), "Virtual machine"); assert.equal(kindLabel("vpcs"), "PC simulator");   // row 20: never QEMU, VPCS, Docker
  assert.equal(kindCount("qemu", 1), "1 virtual machine"); assert.equal(kindCount("docker", 3), "3 containers");
  assert.equal(kindLabel("weird"), "Other"); assert.equal(kindLabel(""), "Unknown");
  assert.equal(templateLabel("viosl2", [{ template: "viosl2", name: "vIOS-L2" }]), "vIOS-L2");
  assert.equal(templateLabel("zz9", [{ template: "vios", name: "vIOS" }]), "Unknown");
  assert.equal(templateLabel("vios", []), "–");                           // review 2: the list has not answered yet
});

test("review 2: a confirmation with no button of its own takes its question's verb, in the danger style when it destroys", async () => {
  const { confirmButton } = await import("../src/lib/format.js");
  assert.deepEqual(confirmButton('Delete the capture "x"?'), { ok: "Delete", danger: true });
  assert.deepEqual(confirmButton("Restore baseline?"), { ok: "Restore", danger: true });
  assert.deepEqual(confirmButton("Apply config set \"a\"?"), { ok: "Continue", danger: false });
});

test("an IOL device is called what its image makes it, a router or a switch (owner, 2026-12-19)", async () => {
  const { templateLabel } = await import("../src/lib/format.js"), of = (image) => templateLabel("iol", [{ template: "iol", name: "Cisco IOS on Linux process, router or switch image" }], image);
  for (const i of ["L3-ADVENTERPRISEK9-M-15.4-2T.bin", "i86bi_linux-adventerprisek9-ms.155-2.T.bin", "x86_64_crb_linux-adventerprisek9-ms.bin"]) assert.equal(of(i), "Cisco IOL router", i);
  for (const i of ["L2-ADVENTERPRISEK9-M-15.2-IRON-20151103.bin", "i86bi_linux_l2-adventerprisek9-ms.SSA.bin", "i86bi_linuxl2-upk9-ms.bin"]) assert.equal(of(i), "Cisco IOL switch", i);
  assert.equal(templateLabel("vpcs", []), "PC simulator"); assert.equal(of("own.bin"), "Cisco IOL"); assert.equal(of(undefined), "Cisco IOL");
});

test("A26: a workbook task's `command` is shown as code, not with its backticks", async () => {
  const { codeSpans } = await import("../src/lib/format.js");
  assert.deepEqual(codeSpans("Run `show ip route` on R1"), [{ code: false, s: "Run " }, { code: true, s: "show ip route" }, { code: false, s: " on R1" }]);
  assert.deepEqual(codeSpans("a ` b"), [{ code: false, s: "a ` b" }]);
  assert.deepEqual(codeSpans("`x` and `y"), [{ code: true, s: "x" }, { code: false, s: " and `y" }]);
  assert.deepEqual(codeSpans(""), []);
  assert.deepEqual(codeSpans(null), []);
});

test("A26: the workbook renders a task's text through codeSpans, never raw", async () => {
  const { readFileSync } = await import("node:fs");
  const src = readFileSync(new URL("../src/panels/Workbook.svelte", import.meta.url), "utf8");
  assert.doesNotMatch(src, /<p class="tx">\{t\.text\}<\/p>/);
  assert.match(src, /<p class="tx">\{#each codeSpans\(t\.text\)/);
});
