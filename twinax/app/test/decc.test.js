// Brief DEC-C: the Dynamips module picker's changes and their undo, the part consoles, the console-login form.
import { test } from "node:test";
import assert from "node:assert/strict";
import { slotChanges, moduleLabel, partConsoles, loginForm, loginError, loginBody } from "../src/lib/decc.js";
import { inverse, stepLabel } from "../src/lib/history.js";
import { applyOp } from "../src/lib/model.js";

const BAYS = [{ slot: 1, name: "Slot 1", module: "NM-4T", offered: [] }, { slot: 8, name: "WIC bay 0", module: "", offered: [] }];

test("a pick sends only the bays that change, with what they held", () => {
  assert.equal(slotChanges(BAYS, { 1: "NM-4T", 8: "" }), null);
  assert.deepEqual(slotChanges(BAYS, { 1: "", 8: "WIC-2T" }), { slots: { 1: "", 8: "WIC-2T" }, was: { 1: "NM-4T", 8: "" } });
  assert.deepEqual(slotChanges(BAYS, { 8: "WIC-1T" }), { slots: { 8: "WIC-1T" }, was: { 8: "" } });
});

test("set_slots is undone by the same op the other way, and named in the Edit menu", () => {
  const op = { op: "set_slots", id: 1, slots: { 8: "WIC-2T" }, was: { 8: "" } };
  assert.deepEqual(inverse({ nodes: {} }, op), { op: "set_slots", id: 1, slots: { 8: "" }, was: { 8: "WIC-2T" } });
  assert.equal(inverse({ nodes: {} }, { op: "set_slots", id: 1, slots: { 8: "WIC-2T" } }), null);     // no `was`: not undoable
  assert.equal(stepLabel("Undo", "set_slots"), "Undo router modules");
});

test("the page's copy of the lab keeps the router's modules", () => {
  const lab = { nodes: { 1: { id: 1, name: "R1", type: "dynamips", slots: { 1: "NM-4T" } } }, networks: {}, texts: {} };
  const out = applyOp(lab, { op: "set_slots", id: 1, slots: { 1: "", 8: "WIC-2T" } });
  assert.deepEqual(out.nodes[1].slots, { 8: "WIC-2T" });
});

test("module labels: ports, kind, empty, kept as imported", () => {
  assert.equal(moduleLabel({ module: "" }), "Empty");
  assert.equal(moduleLabel({ module: "NM-4T", ports: 4, kind: "serial" }), "NM-4T (4 serial ports)");
  assert.equal(moduleLabel({ module: "NM-1FE-TX", ports: 1, kind: "ethernet" }), "NM-1FE-TX (1 Ethernet port)");
  assert.equal(moduleLabel({ module: "PA-2FE-TX", ports: 2, kind: "ethernet", kept: true }), "PA-2FE-TX (2 Ethernet ports), kept as imported");
});

test("part consoles: every part but the control one, which is the device's own console", () => {
  assert.deepEqual(partConsoles([{ name: "vcp", label: "VCP", control: true }, { name: "vfp", label: "VFP", control: false }]),
                   [{ part: "vfp", label: "VFP console" }]);
  assert.deepEqual(partConsoles(undefined), []);
});

test("a console login opens with the saved or factory user, never a password, and asks one until saved", () => {
  const blank = { enable: "", licence: "", loginOptional: false, noPassword: false, noEnable: false, dropEnable: false, dropLicence: false };
  assert.deepEqual(loginForm({ factory_user: "root", user: "root", has_password: false }), { user: "root", password: "", needsPassword: true, ...blank });
  assert.deepEqual(loginForm({ factory_user: "admin", user: "ops", has_password: true }), { user: "ops", password: "", needsPassword: false, ...blank });
  assert.match(loginError({ user: "root", password: "", needsPassword: true }), /password is required/);
  assert.equal(loginError({ user: "root", password: "", needsPassword: false }), "");
  assert.match(loginError({ user: " ", password: "x", needsPassword: false }), /user name is required/);
});

test("a login with no password is said once and kept, never asked again (audit 12-13, D2-04)", () => {
  const info = { factory_user: "admin", user: "admin", has_password: false };
  const form = { ...loginForm(info), noPassword: true };
  assert.equal(loginError(form), "");
  assert.deepEqual(loginBody(form, info, 3), { node: 3, user: "admin", no_password: true });
  const kept = { ...info, no_password: true };
  assert.equal(loginForm(kept).noPassword, true);
  assert.equal(loginBody(loginForm(kept), kept, 3), null);                     // nothing changed: nothing to save
  assert.deepEqual(loginBody({ ...loginForm(kept), user: "ops" }, kept, 3), { node: 3, user: "ops", no_password: true });
  assert.match(loginError({ ...loginForm(kept), noPassword: false }), /password is required/);
});

test("a device entered by `enable` keeps its secret, and its login is optional (audit 12-13, D2-03)", () => {
  const info = { enable_asked: true, has_password: false, user: "", factory_user: null };
  const form = loginForm(info);
  assert.equal(form.needsPassword, false);
  assert.equal(loginError(form), "");                                  // no login at its console: nothing required
  assert.equal(loginBody(form, info, 4), null);                       // nothing typed: nothing to save
  assert.deepEqual(loginBody({ ...form, enable: "S3cret" }, info, 4), { node: 4, enable: "S3cret" });
  assert.match(loginError({ ...form, password: "x" }), /user name is required/);
  assert.deepEqual(loginBody({ ...form, licence: "KEY-1" }, { licence_asked: true }, 2), { node: 2, licence: "KEY-1" });
  assert.deepEqual(loginBody({ ...loginForm({ user: "root", has_password: true }), password: "n" }, { user: "root" }, 1),
                   { node: 1, user: "root", password: "n" });
});

test("an empty enable secret is kept as one, and a saved secret or licence can go again (round 3, D2-04)", () => {
  const info = { enable_asked: true, licence_asked: true, has_enable: true, has_licence: true, no_enable: false, user: "", factory_user: null };
  const form = loginForm(info);
  assert.equal(loginBody(form, info, 4), null);
  assert.deepEqual(loginBody({ ...form, noEnable: true }, info, 4), { node: 4, enable: "" });
  assert.deepEqual(loginBody({ ...form, dropEnable: true, dropLicence: true }, info, 4), { node: 4, enable: null, licence: null });
  const empty = { ...info, has_enable: false, no_enable: true };
  assert.equal(loginForm(empty).noEnable, true);
  assert.equal(loginBody(loginForm(empty), empty, 4), null);                                          // kept: nothing to save
  assert.deepEqual(loginBody({ ...loginForm(empty), noEnable: false }, empty, 4), { node: 4, enable: null });         // unticked: not set
  assert.deepEqual(loginBody({ ...loginForm(empty), noEnable: false, enable: "S" }, empty, 4), { node: 4, enable: "S" });
});
