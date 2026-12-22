// Lane L6e: Save as image, Disk files, Shrink (the pure parts and the device commands).
import { test } from "node:test";
import assert from "node:assert/strict";
import { joinPath, parentOf, crumbs, nameOk, decodeText, encodeText, bytesToB64, b64ToBytes, fmtBytes, imageName, versionOk, jobLine, rows, fsWord }
  from "../src/lib/l6e.js";
import { build, aimed } from "../src/lib/commands.js";

test("paths inside a disk", () => {
  assert.equal(joinPath("/", "etc"), "/etc");
  assert.equal(joinPath("/etc/", "motd"), "/etc/motd");
  assert.equal(parentOf("/etc/ssh"), "/etc");
  assert.equal(parentOf("/etc"), "/");
  assert.deepEqual(crumbs("/etc/ssh").map((c) => c.path), ["/", "/etc", "/etc/ssh"]);
  assert.deepEqual(rows("/etc", [{ name: "motd", kind: "file", size: 6 }]), [{ name: "motd", kind: "file", size: 6, path: "/etc/motd" }]);
  for (const bad of ["", ".", "..", "a/b", 'a"b', "a\\b", "a\nb"]) assert.equal(nameOk(bad), false, bad);
  assert.equal(nameOk("startup-config.txt"), true);
});

test("text in and out of base64, binary files kept as bytes", () => {
  const t = "hostname R1\nbanner é\n";
  assert.deepEqual(decodeText(encodeText(t)).text, t);
  const bin = decodeText(bytesToB64(new Uint8Array([0x7f, 0x45, 0x4c, 0x46, 0, 1])));
  assert.equal(bin.binary, true);
  assert.equal(bin.size, 6);
  assert.equal(decodeText(bytesToB64(new Uint8Array([0xff, 0xfe, 0x41]))).binary, true);       // not UTF-8
  const big = new Uint8Array(100000).fill(65);
  assert.deepEqual(b64ToBytes(bytesToB64(big)), big);
});

test("names, sizes and the job line", () => {
  assert.equal(imageName("vios", " 15.6-R1 "), "vios-15.6-R1");
  assert.equal(versionOk("15.6-R1"), true);
  for (const bad of ["", "-x", "a b", "a/b", "x".repeat(101)]) assert.equal(versionOk(bad), false, bad);
  assert.equal(fmtBytes(512), "512 B");
  assert.equal(fmtBytes(3 * 1048576), "3.0 MB");
  assert.deepEqual(jobLine({ running: true, step: "saving virtioa.qcow2: 42 %" }), { state: "running", text: "saving virtioa.qcow2: 42 %", pct: 42 });
  assert.deepEqual(jobLine({ running: false, last: { ok: false, message: "stop it first" } }), { state: "failed", text: "stop it first" });
  assert.equal(jobLine({ running: false, last: { ok: true, message: "saved as vios-x" } }).state, "done");
  assert.equal(jobLine(null).state, "idle");
});

function ctx(over = {}) {
  const calls = [];
  return { calls, role: "admin", lab: { nodes: { 1: { id: 1, name: "R1", type: "qemu" }, 2: { id: 2, name: "PC", type: "vpcs" } }, networks: {}, texts: {} },
    selection: [], running: new Set(), layout: { inspector: true }, send: () => {}, open: (d, a) => calls.push(["open", d, a]), act: () => {}, ...over };
}

test("Save as image and Disk files: QEMU devices only, stopped, with a reason otherwise", () => {
  const by = (c) => Object.fromEntries(build(c).map((x) => [x.id, x]));
  const c = ctx(), q = c.lab.nodes[1], v = c.lab.nodes[2];
  const save = by(c)["node.saveimage"], files = by(c)["node.diskfiles"];
  assert.equal(save.visible(c, q), true);
  assert.equal(save.visible(c, v), false);
  assert.equal(save.enabled(c, q), true);
  save.run(c, q);
  files.run(c, q);
  assert.deepEqual(c.calls.map((x) => x[1]), ["saveimage", "diskfiles"]);
  const run = ctx({ running: new Set([1]) });
  assert.equal(save.enabled(run, q), "stop the device first");
  assert.equal(files.enabled(run, q), "stop the device first");
  const editor = ctx({ role: "editor" }), user = ctx({ role: "user" });
  assert.equal(save.enabled(editor, q), "an administrator adds images");
  assert.equal(files.enabled(editor, q), true);
  assert.equal(typeof files.enabled(user, q), "string");
  const sel = ctx({ selection: ["n:2"] });                                  // the search says why for another type
  assert.equal(aimed(by(sel)["node.saveimage"], sel).why, "only a QEMU device is saved as an image");
});

test("Codex part 3 C18: a file's byte-order mark is kept through an edit", () => {
  const withBom = bytesToB64(new Uint8Array([0xef, 0xbb, 0xbf, 0x61, 0x3d, 0x31]));
  const got = decodeText(withBom);
  assert.equal(got.text, "a=1");
  assert.equal(got.bom, true);
  assert.equal(encodeText("a=2", got.bom), bytesToB64(new Uint8Array([0xef, 0xbb, 0xbf, 0x61, 0x3d, 0x32])));
  assert.equal(encodeText("a=2"), bytesToB64(new TextEncoder().encode("a=2")));
});


test("a CR LF file keeps its line endings through the editor (audit 12-13, C2-07)", () => {
  const raw = bytesToB64(new TextEncoder().encode("a=1\r\nb=2\r\n"));
  const got = decodeText(raw);
  assert.equal(got.crlf, true);
  const typed = got.text.replace(/\r\n/g, "\n") + "c=3\n";                       // what a text box gives back: LF only
  assert.equal(encodeText(typed, got.bom, got.crlf), bytesToB64(new TextEncoder().encode("a=1\r\nb=2\r\nc=3\r\n")));
  assert.equal(decodeText(bytesToB64(new TextEncoder().encode("a\nb\r\n"))).crlf, false);    // mixed: saved with LF
  assert.equal(decodeText(bytesToB64(new TextEncoder().encode("a\nb\n"))).crlf, false);
});

test("row 46: a disk's parts are named in words, never by their device file", () => {
  const list = [{ fs: "/dev/sda1", type: "vfat" }, { fs: "/dev/sda2", type: "ext4" }];
  assert.equal(fsWord(list[1], list), "Part 2, Linux files (ext4)");
  assert.equal(fsWord(list[0], list), "Part 1, Startup files (vfat)");
  assert.equal(fsWord({ fs: "/dev/sda3" }, [...list, { fs: "/dev/sda3" }]), "Part 3, Files");
});
