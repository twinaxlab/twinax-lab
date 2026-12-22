// A paste reaches a console line by line, in order, with what is typed meanwhile behind it (row 94).
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { feeder, answered } from "../src/lib/paste.js";

test("a key goes at once; several lines go one by one with a wait between; a key typed meanwhile keeps its place", async () => {
  const sent = [], waits = [];
  let go;
  const feed = feeder((x) => sent.push(x), () => new Promise((r) => { waits.push(1); go = r; }));
  feed("a");
  assert.deepEqual(sent, ["a"]);
  const done = feed("conf t\rhostname R1\rend");
  assert.deepEqual(sent, ["a", "conf t\r"]);
  feed("x");
  while (sent.length < 5) { go(); await new Promise((r) => setImmediate(r)); }
  await done;
  assert.deepEqual(sent, ["a", "conf t\r", "hostname R1\r", "end", "x"]);
  assert.equal(waits.length, 3);
  feed("y");                                                        // the queue is empty again: at once
  assert.equal(sent.at(-1), "y");
});

test("the console paces a paste by the device: the next line waits for its answer, not a fixed gap (live 12-19: 3 of 30 lost)", async () => {
  const src = fs.readFileSync(new URL("../src/Console.svelte", import.meta.url), "utf8");
  assert.match(src, /feeder\(send, paced\)/);
  assert.match(src, /outAt = performance\.now\(\)/);
  // a fake clock: the device answers 180 ms after the send, then is quiet
  let t = 0, heard = 0;
  const timers = [], later = (f, ms) => timers.push([t + ms, f]);
  const run = async (until) => { while (t < until) { t += 5; for (const x of timers.splice(0).filter(([at, f]) => (at <= t ? (f(), false) : true))) timers.push(x); await null; } };
  const wait = answered(() => heard, { now: () => t, later });
  let done = false; wait().then(() => (done = true));
  await run(170); assert.equal(done, false, "no answer yet: still waiting");
  heard = 180; await run(195); assert.equal(done, false, "answered, but not quiet for 20 ms yet");
  await run(215); assert.equal(done, true);
  // no answer at all: goes on after 300 ms; a device that never stops talking: after 1.5 s
  t = 1000; heard = 0; done = false; wait().then(() => (done = true));
  await run(1290); assert.equal(done, false); await run(1310); assert.equal(done, true);
  t = 2000; done = false; wait().then(() => (done = true));
  const chatter = async (until) => { while (t < until) { heard = t; await run(t + 5); } };
  await chatter(3490); assert.equal(done, false); await chatter(3510); assert.equal(done, true);
});

test("a paste the shell brackets, and one line, are sent whole", () => {
  const sent = [], feed = feeder((x) => sent.push(x));
  feed("\x1b[200~a\rb\x1b[201~"); feed("show ip route\r");
  assert.deepEqual(sent, ["\x1b[200~a\rb\x1b[201~", "show ip route\r"]);
});
