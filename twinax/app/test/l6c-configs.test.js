import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { build } from "../src/lib/commands.js";
import { exportSaid, exportBad, picked, bootSaid, clearAsk, clearedSaid } from "../src/lib/l6c-configs.js";

const row = (node, name, result, reason) => ({ node, name, result, reason });

test("every device read: one plain line, not a problem", () => {
  const r = { results: [row(1, "R1", "exported", "exported"), row(2, "R2", "exported", "exported")], exported: 2 };
  assert.equal(exportSaid(r), "Running configs of 2 devices saved as startup configs");
  assert.equal(exportBad(r), false);
  assert.equal(exportSaid({ results: [row(1, "R1", "exported")] }), "Running config of 1 device saved as startup config");
  // saved, with a doubt about it: named, and red when it may be cut short (Duet B-324)
  const cut = { results: [row(1, "R1", "exported"), row(2, "R2", "exported", "exported: much shorter than before, check that it is whole")] };
  assert.equal(exportSaid(cut), "Running configs of 2 devices saved as startup configs. Look at: R2 (much shorter than before, check that it is whole)");
  assert.equal(exportBad(cut), true);
});

test("a device that did not answer is named with the server's reason, and it is a problem", () => {
  const r = { results: [row(1, "R1", "exported"), row(2, "SW1", "no_answer", "device did not answer"), row(3, "FW", "login", "its console asks for a login: enter the device's user name and password in its settings")] };
  assert.equal(exportSaid(r), "Running config of 1 device saved as startup config. Not saved: SW1 (device did not answer); FW (its console asks for a login: enter the device's user name and password in its settings)");
  assert.equal(exportBad(r), true);
});

test("families with no export method and stopped devices are named together, and are not a fault", () => {
  const r = { results: [row(1, "R1", "exported"), row(2, "PC1", "no_method", "no export method for this family"), row(3, "PC2", "no_method"), row(4, "R4", "not_running", "the device is not running")] };
  assert.equal(exportSaid(r), "Running config of 1 device saved as startup config. Not running: R4. No export method for this family: PC1, PC2");
  assert.equal(exportBad(r), false);
});

test("nothing saved, a long list, an empty lab, a save that did not reach the file", () => {
  const many = Array.from({ length: 9 }, (_, i) => row(i + 1, `PC${i + 1}`, "no_method"));
  assert.equal(exportSaid({ results: many }), "No running config was saved. No export method for this family: PC1, PC2, PC3, PC4, PC5, PC6 and 3 more");
  assert.equal(exportSaid({ results: [] }), "This lab has no devices to read a config from");
  assert.equal(exportSaid(undefined), "This lab has no devices to read a config from");
  const r = { results: [row(1, "R1", "exported")], warning: "the lab t.yaml could not be saved (its edits are kept and tried again)" };
  assert.ok(exportSaid(r).endsWith("the lab t.yaml could not be saved (its edits are kept and tried again)"));
  assert.equal(exportBad(r), true);
  assert.equal(exportSaid({ results: [row(7, "", "failed", "")] }), "No running config was saved. Not saved: device 7 (it could not be read)");
});

test("a Lab menu action works on the selected devices, or on every device when none is selected", () => {
  assert.deepEqual(picked(["n:3", "t:1", "n:12", "w:2"]), { nodes: [3, 12] });
  assert.deepEqual(picked(["t:1"]), {});
  assert.deepEqual(picked([]), {});
  assert.deepEqual(picked(undefined), {});
});

test("boot from saved or from scratch says how many, and which were left for lack of a saved config", () => {
  assert.equal(bootSaid({ from: "saved", nodes: [1, 2], skipped: [3] }),
    "2 devices set to boot from their saved config; a device takes it at its next first boot (wipe, then start); 1 device has no saved config and stays as it is");
  assert.equal(bootSaid({ from: "saved", nodes: [1], skipped: [] }), "1 device set to boot from its saved config; a device takes it at its next first boot (wipe, then start)");
  assert.equal(bootSaid({ from: "saved", nodes: [], skipped: [3, 4] }), "2 devices have no saved config and stay as they are");
  assert.equal(bootSaid({ from: "saved", nodes: [], skipped: [] }), "This lab has no devices");
  assert.equal(bootSaid({ from: "scratch", nodes: [1, 2, 3], skipped: [] }), "3 devices set to boot from scratch; saved configs are kept");
  assert.equal(bootSaid({ from: "scratch", nodes: [] }), "No device was changed");
});

test("delete saved configs asks first, in words that say what goes and what stays", () => {
  assert.equal(clearAsk([]), "Delete the saved configs of every device in this lab? Each then boots from scratch. A running device keeps what it runs.");
  assert.equal(clearAsk(["n:4"]), "Delete the saved config of the selected device? It then boots from scratch. A running device keeps what it runs.");
  assert.equal(clearAsk(["n:4", "n:5", "t:1"]), "Delete the saved configs of the 2 selected devices? Each then boots from scratch. A running device keeps what it runs.");
  assert.equal(clearedSaid({ deleted: [1, 2] }), "Saved configs of 2 devices deleted");
  assert.equal(clearedSaid({ deleted: [7] }), "Saved config of 1 device deleted");
  assert.equal(clearedSaid({ deleted: [] }), "No device had a saved config");
});

test("the Lab menu's export asks twinax's own route for the picked devices and says each device's result", () => {
  const app = fs.readFileSync(new URL("../src/App.svelte", import.meta.url), "utf8");
  const line = app.split("\n").find((l) => l.includes('case "exportconfigs"')) || "";
  assert.ok(line.includes('post("/configs/export", picked(selection))') && line.includes("exportSaid(") && line.includes("exportBad("));
  assert.ok(!line.includes("/nodes/export"));
  assert.ok(app.includes('post("/configs/boot", { from: arg, ...picked(selection) })'));
  const del = app.slice(app.indexOf('case "deleteconfigs"'), app.indexOf('case "deleteconfigs"') + 500);
  assert.ok(del.includes('kind: "confirm"') && del.includes("clearAsk(selection)") && del.includes('post("/configs/clear", which)'));   // Delete always asks first
});

test("the three saved-config actions are Configs menu commands with an icon and a word, off for a viewer", () => {
  const ctx = (role) => ({ role, lab: { nodes: {} }, selection: [], running: new Set(), act: (...a) => a });
  const by = Object.fromEntries(build(ctx("admin")).map((c) => [c.id, c]));
  for (const [id, label] of [["lab.bootsaved", "Boot from saved configs"], ["lab.bootscratch", "Boot from scratch"], ["lab.deleteconfigs", "Delete saved configs"]]) {
    assert.equal(by[id].label, label);
    assert.equal(by[id].menu, "Configs");
    assert.ok(by[id].icon, `${id} has no icon`);
    assert.ok(!label.includes("…") && !label.includes("..."));
    assert.equal(by[id].enabled(ctx("admin")), true);
    assert.equal(typeof by[id].enabled(ctx("user")), "string");
    assert.equal(by[id].keys, null);
  }
  assert.deepEqual(by["lab.bootsaved"].run(ctx("admin")), ["bootfrom", "saved"]);
  assert.deepEqual(by["lab.bootscratch"].run(ctx("admin")), ["bootfrom", "scratch"]);
  assert.deepEqual(by["lab.deleteconfigs"].run(ctx("admin")), ["deleteconfigs"]);
});
