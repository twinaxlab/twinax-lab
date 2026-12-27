import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { staleFocus, since, backupWhy, backupWords, jobWords, logName, leaseRows, peopleSift, runningWords, newAccount, ruleOf, dayTime, devicesOn, machineKind, machineNotes, heldByLab, awaySaid, STATE_TONE, noteParts } from "../src/lib/admin.js";

const at = (...a) => dayTime(new Date(...a).getTime() / 1000);

test("27: a restore is said with days, never a file name, and its notes stay readable", () => {
  const A = at(2026, 11, 14, 20, 3, 18), B = at(2026, 11, 14, 20, 5, 1);
  assert.deepEqual(backupWords("restore: restored twinax-backup-20261214-200318.tar.gz; the state before was saved as twinax-backup-20261214-200501-before-restore.tar.gz"),
    { text: `Restored the backup of ${A}. The state before it is kept as the backup of ${B} (before a restore).`, notes: [] });
  const r = backupWords("restore: restored twinax-backup-20261214-200318-daily.tar.gz; the state before was saved as twinax-backup-20261214-200501-before-restore-2.tar.gz; 2 accounts of the backup were added");
  assert.ok(!/tar\.gz|backup-20/.test(r.text), r.text);
  assert.deepEqual(r.notes, ["2 accounts of the backup were added"]);
  assert.equal(backupWords("backup: twinax-backup-20261214-200318.tar.gz").text, `Backed up: ${A}.`);
  assert.equal(backupWords("restore failed: Stop all devices before restoring a backup.").text, "The restore failed: Stop all devices before restoring a backup.");
  assert.deepEqual(backupWords(""), { text: "", notes: [] });
  assert.deepEqual(["", "manual", "daily", "before-restore", "before-update"].map(backupWhy), ["", "", "Daily", "Before a restore", "Before an update"]);
  assert.deepEqual(["backup", "restore", "off-server backup", "deleting what the move set aside", null].map(jobWords), ["Backing up", "Restoring", "Copying", "Deleting what the move set aside", ""]);
});

test("10, 22: Settings opened on another page from a menu moves a stale focus ring to that page's item", () => {
  const body = {}, doc = { body };
  const el = (cur) => ({ hasAttribute: (a) => a === "aria-current" && cur, ownerDocument: doc });
  const old = el(false), now = el(true), outside = el(false);
  body.ownerDocument = doc;
  const list = { contains: (e) => e === old || e === now, querySelector: () => now };
  assert.equal(staleFocus(list, old), now);
  assert.equal(staleFocus(list, body), now);         // the old page's field went with it
  assert.equal(staleFocus(list, null), now);
  assert.equal(staleFocus(list, now), null);          // a click on the item: it has the focus already
  assert.equal(staleFocus(list, outside), null);      // a field of the page keeps its focus (Move labs here)
  assert.equal(staleFocus(null, old), null);
  const s = fs.readFileSync(new URL("../src/Settings.svelte", import.meta.url), "utf8");
  assert.match(s, /\$effect\(\(\) => \{ here;[^}]*if \(here !== "movein"\) staleFocus\(list, document\.activeElement\)/);
});

test("24: a machine gone for 507 hours is gone for days", () => {
  assert.deepEqual([30, 600, 10800, 507 * 3600].map(since), ["a moment ago", "10 min ago", "3 h ago", "21 days ago"]);
});

test("88: a log has a name, an image download says which image", () => {
  assert.equal(logName({ id: "agent", name: "machine agent" }), "Machine software");
  assert.equal(logName({ id: "file:x", name: "pull-1797620695-docker-nginx_alpine.log" }), "Image download: nginx:alpine");
  assert.equal(logName({ id: "file:x", name: "pull-1797620695-qemu-353.log" }), "Image download, Virtual machine");      // never the index number; row 20: no "QEMU" on screen
  assert.equal(logName({ id: "file:x", name: "pull-1797620695-lab-images.log" }), "Images for a lab");
  assert.equal(logName({ id: "file:x", name: "pull-1797620695-docker-docker.io_frrouting_frr_latest.log.gz" }), "Image download: docker.io_frrouting_frr:latest");
  assert.equal(logName({ id: "file:x", name: "4899c5cff15e45b0ba22ebcf5b924ac9.log", at: 1797620695 }), `Image upload, ${dayTime(1797620695)}`);
  assert.equal(logName({ id: "file:update.log", name: "update.log" }), "Last update");
});

test("10: an address of the NAT cloud names the device that holds it", () => {
  const leases = [{ ip: "172.29.129.193", mac: "50:00:00:01:00:00", host: "*" }, { ip: "172.29.129.194", mac: "50:00:00:09:00:00", host: "web" }, { ip: "172.29.129.195", mac: "aa", host: "*" }];
  assert.deepEqual(leaseRows(leases, { 1: { 0: { mac: "50:00:00:01:00:00" } } }, { 1: { name: "R1" } }).map((r) => r.name), ["R1", "web", "A device in another lab"]);
  assert.deepEqual(leaseRows(null, null, null), []);
});

test("23: people are found by name or role, and a new account sends only what was typed", () => {
  const list = [{ user: "ali", name: "Ali B", rule: { role: "user" } }, { user: "root", name: "", rule: { role: "admin" } }];
  assert.deepEqual(peopleSift(list, "ali b").map((u) => u.user), ["ali"]);
  assert.deepEqual(peopleSift(list, "admin").map((u) => u.user), ["root"]);
  assert.equal(peopleSift(list, " ").length, 2);
  assert.deepEqual(newAccount({ username: " sam ", name: "", email: "", password: "x", role: "user" }), { username: "sam", name: "", password: "x", role: "user" });
  assert.equal(newAccount({ username: "sam", name: "", email: "a@b.c", password: "x", role: "user" }).email, "a@b.c");
  assert.deepEqual([{ running_nodes: 0 }, { running_nodes: 1, running_mb: 512 }].map(runningWords), ["–", "1 device, 512 MB"]);
});

test("23: an action on several accounts changes that one thing and keeps each one's limits", () => {
  const u = { user: "ali", rule: { role: "user", folder_lock: true, home: "/ali", ram_mb: 4096, cpus: 2, valid_from: 5 } };
  assert.deepEqual(ruleOf(u, { valid_to: 99 }), { user: "ali", role: "user", folder_lock: true, home: "/ali", ram_mb: 4096, cpus: 2, valid_from: 5, valid_to: 99 });
});

test("24: this server counts the devices its own machine software runs; a machine that is gone has no stale notes", () => {
  const all = [{ id: "master", running: [] }, { id: "a", host_agent: true, running: [{ state: "running" }, { state: "stopped" }] }, { id: "b", running: [{ state: "running" }] }];
  assert.deepEqual([all[0], all[2]].map((m) => devicesOn(m, all)), [1, 1]);
  assert.equal(devicesOn({ id: "master" }, []), 0);
  assert.equal(machineKind({ id: "x", seq: 0, state: "unreachable" }), "connecting");
  assert.deepEqual(machineNotes({ id: "x", state: "offline", caps: { kvm: false }, res: { notes: ["old"] } }), []);
  assert.equal(machineNotes({ id: "x", state: "degraded", latency_ms: 120.4, loss_pct: 2, skew_flag: true, skew_s: -7, no_path: ["y"], res: { notes: ["n"] } }).length, 4);
  assert.match(machineNotes({ id: "x", state: "healthy", other_qemu: { has: "6.2.0", want: "10.2.4" } }).join(), /QEMU 6\.2\.0, not the cluster's 10\.2\.4/);
  assert.deepEqual(machineNotes({ id: "x", state: "healthy", other_qemu: null }), []);
  assert.match(machineNotes({ id: "x", state: "healthy", caps: { kvm: false } }).join(), /cannot run virtual machines.*BIOS or VM settings/);   // placement refuses them: never "slowly"
});

test("24: what a gone machine held is listed by lab, and the start elsewhere says what did not go", () => {
  assert.deepEqual(heldByLab([{ path: "/c/a.yaml", name: "R1" }, { path: "/c/a.yaml", name: "R2" }, { path: "", name: "X" }]), [["c/a", ["R1", "R2"]], ["A deleted lab", ["X"]]]);
  assert.deepEqual(heldByLab(undefined), []);
  assert.deepEqual(awaySaid({ started: 2, fresh: ["R2"], failed: [] }, "twinax"), { tone: "ok", text: "2 devices are being started on another machine. One that cannot start says why in its lab. R2 starts from the image: the disk stayed on twinax." });
  assert.equal(awaySaid({ started: 0, fresh: [], failed: [{ name: "R1", why: "no room" }] }, "twinax").tone, "warn");
});

test("91: an editor or a student on Images meets no Device types tab, and its address shows Images", () => {
  const src = fs.readFileSync(new URL("../src/Pages.svelte", import.meta.url), "utf8");
  assert.match(src, /const types = \$derived\(tab === "templates" && admin\)/);
  assert.match(src, /\{#if page === "images" && admin\}<Tabs/);
  assert.match(src, /\{:else if page === "images"\}\{#if types\}/);
});

test("5: an editor or a student on Images meets no button the server refuses them (add, install, remove, image tools)", () => {
  assert.match(fs.readFileSync(new URL("../src/Pages.svelte", import.meta.url), "utf8"), /<Store \{confirm\} \{admin\} say=\{\(t, bad\) => act\("say", t, bad\)\} onstart=/);
  const src = fs.readFileSync(new URL("../src/panels/Store.svelte", import.meta.url), "utf8");
  assert.match(src, /\{#if admin\}<Button variant="primary" data-store-upload/);
  assert.match(src, /\{#if cat === "Containers" && admin\}/);
  assert.match(src, /<td class="num">\{#if admin && one/);
  assert.match(src, /\{:else if !admin\}\s*\{:else if v\.installed/);              // no Install, Remove, Shrink in the detail
  assert.match(src, /if \(files\.length && admin\)/);
});

test("26: Move labs here opened again draws from the last answer it read; an answer of a start or stop is never kept", () => {
  const src = fs.readFileSync(new URL("../src/admin/MoveIn.svelte", import.meta.url), "utf8");
  assert.match(src, /kept = peek\(null, MV\)/);
  assert.match(src, /loaded = \$state\(!!kept\)/);
  assert.match(src, /run = await lget\(null, MV\)/);
  assert.equal((src.match(/run = sent\(await post\(/g) || []).length, 2);
  assert.doesNotMatch(src, /run = await post\(/);
});

test("25, 89: Updates shows a machine's state as Machines does, and keeps the command to type behind a disclosure", () => {
  const [say, how] = noteParts("Its software (0.3.2) cannot update itself: on that machine, once, as root: apt install ./a.deb (the file is in release 1.2 on this server, /x/a.deb)");
  assert.equal(say, "Its software (0.3.2) cannot update itself.");
  assert.match(how, /^On that machine, once, as root: apt install/);
  const passed = "Passed over for version 1.2: it did not run it within 15 min (its own page says why); it is offered again once the other machines had their turn";
  assert.deepEqual(noteParts(passed), [`${passed}.`, ""]);
  assert.deepEqual(noteParts(""), ["", ""]);
  const src = fs.readFileSync(new URL("../src/admin/L6gUpdate.svelte", import.meta.url), "utf8");
  assert.match(src, /class="ds-state \{STATE_TONE\[m\.state\][^>]*>\{machineState\(m\.state\)\}/);
  assert.doesNotMatch(src, /\{m\.note\}/);
  assert.equal(STATE_TONE.healthy, "run");
  for (const f of fs.readdirSync(new URL("../src/admin/", import.meta.url)))
    assert.doesNotMatch(fs.readFileSync(new URL(`../src/admin/${f}`, import.meta.url), "utf8"), /\{[\w.]+\.state\}/, f);
});

test("a product's versions: one line for one name, the installed first, the rest in the server's order", async () => {
  const { oneEach } = await import("../src/lib/admin.js");
  const v = (id, name, installed = false) => ({ id, name, installed });
  assert.deepEqual(oneEach([v(1, "c8"), v(2, "c8"), v(9, "u20"), v(3, "deb"), v(null, "deb", true), v(4, "deb")]).map((x) => [x.name, x.id]), [["deb", null], ["c8", 2], ["u20", 9]]);
  assert.deepEqual(oneEach(undefined), []);
});

test("a machine says its swap, what shared memory saves and how fresh its devices' copies are; nothing where there is nothing", async () => {
  const { memoryWords, copyWords } = await import("../src/lib/admin.js");
  assert.deepEqual(memoryWords({ res: { swap_used_mb: 5072, ksm_shared_mb: 628 } }), ["5.0 GB in swap", "Sharing saves 628 MB"]);
  assert.deepEqual(memoryWords({ res: { swap_used_mb: 0, ksm_shared_mb: 0 } }), []);
  assert.deepEqual(memoryWords({}), []);
  assert.equal(copyWords({ copied: { at: 1000, missing: 0 } }, 1300), "Copied 5 min ago");
  assert.equal(copyWords({ copied: { at: 1000, missing: 2 } }, 900), "Copied a moment ago, 2 not yet");
  assert.equal(copyWords({ copied: { at: null, missing: 1 } }), "Not copied yet");
  assert.equal(copyWords({ copied: null }), "");
  assert.equal(copyWords({}), "");
});

test("About is in the account menu (help.about) and stays in Settings for everyone (row 17, owner 2026-12-19)", () => {
  const rail = fs.readFileSync(new URL("../src/Rail.svelte", import.meta.url), "utf8"), settings = fs.readFileSync(new URL("../src/Settings.svelte", import.meta.url), "utf8");
  assert.ok(rail.includes("help.about"));
  assert.match(settings, /id === "about" \? onAbout\(\)/);
  assert.match(fs.readFileSync(new URL("../src/Pages.svelte", import.meta.url), "utf8"), /onAbout=\{\(\) => open\("about"\)\}/);
});
