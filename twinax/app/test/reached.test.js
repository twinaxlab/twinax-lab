// a console in its own window says when the server cannot be reached (look-list row 71)
import { test } from "node:test";
import assert from "node:assert/strict";
import { reached } from "../src/lib/poll.js";

test("a dead line is told from a refusal, and an old question's failure from news", async () => {
  let t = 0;
  const said = [], waiting = [];
  const ask = reached(() => new Promise((ok, no) => waiting.push({ ok, no })), (v) => said.push(v), () => ++t);
  const a = ask("/x").catch(() => 0); waiting[0].no({ code: 0 }); await a;
  const b = ask("/x").catch(() => 0); waiting[1].no({ code: 404 }); await b;
  const old = ask("/x").catch(() => 0), c = ask("/x"); waiting[3].ok(1); await c; waiting[2].no({ code: 0 }); await old;
  assert.deepEqual(said, [false, true, true]);
});
