// Screen faults of the migration audit (12-08) whose fix is a rule in a component: checked in its source, as the other
// component rules are (the components themselves run in the browser tests).
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { signinSentence } from "../src/lib/api.js";

const src = (name) => fs.readFileSync(new URL(`../src/${name}`, import.meta.url), "utf8");

test("M86: a failed read keeps the sign-in and part-console panels and offers Retry", () => {
  for (const name of ["DecCLogin.svelte", "DecCParts.svelte"]) {
    const s = src(name);
    assert.match(s, /failed = true/, name);
    assert.match(s, /onclick=\{load\}>Retry</, name);
    assert.doesNotMatch(s, /catch \(e\) \{ info = null; \}/, name);          // a failure is not "no login here"
    assert.doesNotMatch(s, /catch \(e\) \{ if \(id === node\.id\) parts = \[\]; \}/, name);
  }
  assert.match(src("DecCLogin.svelte"), /catch \(e\) \{\s*if \(id !== node\.id\) return;/);   // a late answer of another device
});

test("M87: the Save as image dialog stops looking at its job once it is closed (the job itself is followed in lib/l6e.js, C2-11)", () => {
  const s = src("L6eSaveImage.svelte");
  assert.match(s, /onDestroy\(\(\) => \{ stop\(\);/);
  assert.doesNotMatch(s, /setTimeout\(poll/);
});

test("M89, M90: a log read belongs to the choice it was asked for, and a failed list offers Retry", () => {
  const s = src("admin/L6gLogs.svelte");
  assert.match(s, /const mine = \+\+asked;/);
  assert.match(s, /if \(mine !== asked\) return;/);
  assert.match(s, /\|\| tailing\) return;/);
  assert.match(s, /\{#if !nodes && failed\}.*Retry/);
});

test("second pass P-32: the inspector's Copy of a screen's address asks the server, which opens its door", () => {
  const s = src("Inspector.svelte");
  assert.match(s, /async function copyAddr\(n, addr, el\)/);
  assert.match(s, /await get\(`\/console\/screen\?node=\$\{n\.id\}`\)/);
  assert.match(s, /onclick=\{\(e\) => copyAddr\(node, addr/);
  assert.match(s, /Connect within one minute/);
});

test("Codex part 3 C12, C14, C17: another device's form or parts are never used for this one; a left shrink stops looking", () => {
  const login = src("DecCLogin.svelte");
  assert.match(login, /if \(of !== id\) \{ info = null; form = loginForm\(null\); of = null; \}/);
  assert.match(login, /if \(err \|\| !body \|\| of !== node\.id\) return;/);
  assert.match(src("DecCParts.svelte"), /if \(shownFor !== id\) \{ parts = \[\]; shownFor = id; \}/);
  const tools = src("L6eImageTools.svelte");
  assert.match(tools, /onDestroy\(\(\) => stop\(\)\);/);                         // C2-11: the job is followed in lib/l6e.js
  assert.doesNotMatch(tools, /setTimeout\(poll|\bsay\(/);                         // its end goes to the app's status line only
});

test("Codex part 3 C10: New file never replaces a file, and Add a file asks before it does", () => {
  const s = src("L6eDiskFiles.svelte");
  assert.match(s, /ask\(\{ op: "write", fs, path, data: "", new: true \}\)/);
  assert.match(s, /entries\.some\(\(e\) => e\.name === f\.name\)\) confirm\(`Replace/);
});

test("Codex part 3 C13: another router's module choices are never applied to this one", () => {
  const s = src("DecCSlots.svelte");
  assert.match(s, /if \(of !== id\) \{ bays = \[\]; picks = \{\}; of = null; \}/);
  assert.match(s, /if \(!change \|\| of !== node\.id\) return;/);
  // second pass P-36: Apply never marks the picks as set; the router's own change reads its bays again
  assert.doesNotMatch(s.slice(s.indexOf("function apply()"), s.indexOf("function undo()")), /bays =/);
});

test("Codex part 3 C16: Edit spots copies a picture's spots as plain arrays", () => {
  const s = src("L6fPictures.svelte");
  assert.doesNotMatch(s, /structuredClone\(cur\.areas/);
  assert.match(s, /\$state\.snapshot\(cur\.areas\)/);
});

test("Codex part 3 C11: every way away from a file with unsaved changes asks first", () => {
  const s = src("L6eDiskFiles.svelte");
  assert.match(s, /onclick=\{\(\) => leave\(\(\) => list\(c\.path\)\)\}/);
  assert.match(s, /leave\(\(\) => pickDisk\(v\)/);
  assert.match(s, /leave\(\(\) => pickFs\(v\)/);
});

test("Codex part 3 C15: a screen whose pane closed while its ticket was asked opens nothing and arms no retry", () => {
  const s = src("L6bScreen.svelte");
  assert.match(s, /if \(mine !== gen \|\| ended\) return;\s*const sock = new WebSocket/);
  assert.match(s, /if \(end\.again && !ended && mine === gen\)/);      // 20 tries at most: lib/consoles.js screenEnd
  assert.match(s, /return \(\) => \{ ended = true; gen\+\+;/);
});

test("Codex part 3 C20: Lab details sends only what this user changed from what the form opened with", () => {
  const s = src("L6fLabDetails.svelte");
  assert.match(s, /detailsChanged\(form, opened\)/);
  assert.doesNotMatch(s, /detailsChanged\(form, meta\)/);
});


test("second pass P-37: a wrong password is said in twinax's words, never with the old platform's default account", () => {
  assert.match(src("Login.svelte"), /err = signinSentence\(j\.message\);/);       // the rule itself: lib/api.js (C1-09)
  const msg = 'Authentication failed: invalid username/password. Default username is "admin" with password "unl" (90014).';
  assert.equal(signinSentence(msg), "Wrong user name or password.");
});

test("second pass P-33: the upload popup takes the disks the server converts", () => {
  const s = src("panels/Store.svelte");
  for (const x of [".vdi", ".vhd", ".vhdx", ".ova"]) assert.match(s.match(/accept="([^"]+)"/)[1], new RegExp(`\\${x}(,|$)`), x);
  assert.match(s, /converts = \(f\) => \/\\\.\(img\|vmdk\|raw\|vdi\|vhd\|vhdx\|ova\)\$\//);
});

test("audit M28: \"Lab locked\" is said once the server took the lock, never at the click", () => {
  const s = src("App.svelte");
  const line = s.split("\n").find((l) => l.includes('case "locklab"'));
  assert.doesNotMatch(line, /\bsay\(/);
  assert.match(line, /sayOnAck\.set\(cid,/);
  assert.match(line, /send\(\{ op: "set_meta", attrs: \{ lock: [^}]+\} \}, false\)/);   // never in the undo history (C1-04)
  assert.match(s, /function onAck\(m\) \{\n\s+const said = sayOnAck\.get\(m\.cid\);/);
  assert.match(s, /onError: \(m\) => \{ sayOnAck\.delete\(m\.cid\);/);
});

test("audit M35: Share and Record are not offered on the console of a device's second VM", () => {
  const s = src("Console.svelte");
  assert.match(s, /sharing=\{!share && !part\} recording=\{!share && !part\}/);
});

test("audit M39: a password can be changed in the app: the own one from the account menu, any one by an admin", () => {
  const app = src("App.svelte"), fp = src("FirstPassword.svelte"), users = src("admin/Users.svelte");
  assert.match(app, /case "password": pwOwn = me\?\.username \|\| null;/);
  assert.match(app, /<FirstPassword user=\{pwOwn\} forced=\{false\}/);
  assert.match(fp, /canClose=\{\(\) => !forced\}/);
  assert.match(fp, /if \(forced && \(await get\("\/firstrun"\)\)\.default\)/);
  assert.match(users, /bind:value=\{ed\.pw\}/);
  assert.match(users, /method: "PUT", body: JSON\.stringify\(\{ password: ed\.pw \}\)/);
  assert.match(users, /newAccount\(\{ \.\.\.ed\.fresh, password: ed\.pw, role: f\.role \}\)/);      // created with its role (C1-02)
  assert.doesNotMatch(users, /role: "admin", expiration/);
  assert.match(src("panels/Status.svelte"), /post\("\/manage\/stop", \{ tenant: r\.tenant, node: r\.node, lab_id: r\.lab_id \}\)/);   // C1-13
});
