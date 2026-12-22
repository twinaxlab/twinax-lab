import { test } from "node:test";
import assert from "node:assert/strict";
import { lastLines, printed } from "../src/lib/printed.js";

test("what a device printed reads as plain lines: no colours, titles, redrawn or erased text, empty ends", () => {
  assert.equal(lastLines("\x1b]0;PC1\x07\r\r\n[\x1b[0;32m  OK  \x1b[0m] Started\r\r\nloading 1%\rloading 99%\r\nabx\x08c\r\n\r\n"), "[  OK  ] Started\nloading 99%\nabc");
  assert.equal(lastLines("a\nb\nc\nd", 2), "c\nd");
  assert.equal(lastLines(null), "");
});

test("a failed device offers its last lines only when it printed some; only the end of a long record is read", async () => {
  const asked = [], ask = (bytes) => async (p) => { asked.push(p); return p.includes("limit=1") ? { boot: 2, info: bytes == null ? [] : [{ n: 1, bytes: 9 }, { n: 2, bytes, started: 7 }] } : { text: "Kernel panic\r\n" }; };
  assert.equal(await printed("L", 3, ask(null)), null);
  assert.equal(await printed("L", 3, ask(0)), null);
  assert.deepEqual(await printed("L", 3, ask(50000)), { text: "Kernel panic", at: 7 });
  assert.equal(asked.at(-1), "/v1/labs/L/nodes/3/console?boot=2&offset=38000");
});
