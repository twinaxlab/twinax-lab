import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { consoleUrl, kind, screenEnd, screenKind, telnetUrl, TERM_SCHEMES, THEME_ANSI } from "../src/lib/consoles.js";

// row 2: a console's red and yellow are read on its own background (xterm's defaults are about 3:1 on the dark schemes)
test("every console scheme's red and yellow hold 4.5:1 on its background, the theme's own scheme too", () => {
  const lum = (h) => { const [r, g, b] = [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16) / 255).map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4)); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
  const ratio = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
  const css = fs.readFileSync(new URL("../src/ds/tokens.css", import.meta.url), "utf8");
  const themeBgs = [...css.matchAll(/--term-bg:\s*(#[0-9a-f]{6})/gi)].map((m) => m[1]);
  assert.ok(themeBgs.length >= 2);
  const all = [...Object.entries(TERM_SCHEMES), ...themeBgs.map((bg, i) => [`theme ${i}`, { ...THEME_ANSI, background: bg }])];
  for (const [id, s] of all)
    for (const k of ["red", "yellow", "brightRed", "brightYellow"]) {
      assert.ok(s[k], `${id} has no ${k}`);
      assert.ok(ratio(s[k], s.background) >= 4.5, `${id} ${k} is ${ratio(s[k], s.background).toFixed(2)}:1`);
    }
});

test("a running device's own-app address names its console, older labs' html5_* names included (12-14, LF-7)", () => {
  const at = (console) => consoleUrl({ console }, "lab.example", "10.0.0.1:32899");
  assert.deepEqual(["spice", "html5_spice", "vnc", "html5_vnc", "rdp", "html5_rdp", "telnet", undefined].map(at),
    ["spice://lab.example:32899", "spice://lab.example:32899", "vnc://lab.example:32899", "vnc://lab.example:32899",
     "rdp://lab.example:32899", "rdp://lab.example:32899", "telnet://lab.example:32899", "telnet://lab.example:32899"]);
  assert.equal(consoleUrl({ console: "spice" }, "h", ""), null);
});

test("text consoles open in the browser terminal by default", () => {
  assert.equal(kind({ console: "telnet", type: "qemu" }), "terminal");
  assert.equal(kind({ type: "vpcs" }), "terminal");
  assert.equal(kind({ type: "iol" }), "terminal");
});

test("graphical consoles open as a screen in the page: VNC, SPICE and RDP, and older labs' names for them", () => {
  assert.equal(kind({ console: "vnc", type: "qemu" }), "screen");
  assert.equal(kind({ console: "rdp", type: "qemu" }), "screen");
  assert.equal(kind({ console: "spice", type: "qemu" }), "screen");
  assert.deepEqual(["vnc", "VNC", "spice", "rdp", "html5_vnc", "html5_rdp"].map((c) => screenKind({ console: c })), ["vnc", "vnc", "spice", "rdp", "vnc", "rdp"]);
  assert.deepEqual(["telnet", "", undefined, "html5_telnet"].map((c) => screenKind({ console: c })), [null, null, null, null]);
  assert.equal(screenKind(null), null);
});

test("the own-terminal-app setting turns text consoles into telnet links; a screen still opens in the page", () => {
  assert.equal(kind({ type: "vpcs" }, { ownTerminal: true }), "telnet");
  assert.equal(kind({ console: "vnc" }, { ownTerminal: true }), "screen");
});

test("telnet link uses the server's host and the node's console port", () => {
  assert.equal(telnetUrl("server-1", "telnet://127.0.0.1:32897"), "telnet://server-1:32897");
  assert.equal(telnetUrl("server-1", ""), null);
});

test("a screen that is not there yet is asked again, and its raw error is never shown", () => {
  const early = "the device's screen does not answer: [Errno 2] No such file or directory";
  assert.deepEqual(screenEnd(early), { again: true, text: "Connecting" });
  assert.deepEqual(screenEnd(early, { tries: 20 }), { again: false, text: "The device's screen does not answer." });
  assert.equal(screenEnd(early, { up: false }).again, false);
  assert.deepEqual(screenEnd(""), { again: true, text: "Reconnecting" });
  assert.deepEqual(screenEnd("", { share: true }), { again: false, text: "Share ended" });
  assert.deepEqual(screenEnd("start the device first"), { again: false, text: "start the device first" });
});
