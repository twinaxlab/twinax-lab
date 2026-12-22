import { test } from "node:test";
import assert from "node:assert/strict";
import { leaveGuard, keepDraft, readDraft, dropDraft } from "../src/lib/unsaved.js";

function editor({ dirty = true, answer = "keep", saves = true } = {}) {
  const log = [];
  const g = leaveGuard({
    dirty: () => dirty,
    ask: async () => { log.push("ask"); return answer; },
    save: async () => { log.push("save"); return saves; },
    discard: () => log.push("discard"),
  });
  return { g, log };
}

test("F72: no change closes at once, without a question", async () => {
  const { g, log } = editor({ dirty: false });
  assert.equal(await g(), true);
  assert.deepEqual(log, []);
});

test("F72: Keep editing (and Escape on the question) stays; Discard closes; Save closes only once the server confirmed", async () => {
  for (const [answer, saves, close, log] of [["keep", true, false, ["ask"]], ["discard", true, true, ["ask", "discard"]],
                                               ["save", true, true, ["ask", "save"]], ["save", false, false, ["ask", "save"]]]) {
    const e = editor({ answer, saves });
    assert.equal(await e.g(), close, `${answer} ${saves}`);
    assert.deepEqual(e.log, log);
  }
});

test("F72: Escape, an outside click and the close button at once ask one question", async () => {
  const { g, log } = editor({ answer: "keep" });
  const r = await Promise.all([g(), g(), g()]);
  assert.deepEqual(r, [false, false, false]);
  assert.deepEqual(log, ["ask"]);
  await g();
  assert.deepEqual(log, ["ask", "ask"]);                     // the next way out asks again
});

test("F72: the unsaved diagram is kept for this lab and diagram, and offered back after a new sign-in", () => {
  const m = new Map(), store = { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => m.set(k, v), removeItem: (k) => m.delete(k) };
  keepDraft(store, { lab: "/a.yaml", id: "m1", name: "Plan", areas: [{ x: 1 }], lines: [] });
  assert.equal(readDraft(store, "/b.yaml", ["m1"]), null);
  assert.equal(readDraft(store, "/a.yaml", ["m2"]), null);    // that diagram was deleted meanwhile
  assert.deepEqual(readDraft(store, "/a.yaml", ["m1"]).areas, [{ x: 1 }]);
  dropDraft(store);
  assert.equal(readDraft(store, "/a.yaml", ["m1"]), null);
  const broken = { getItem: () => { throw new Error("blocked"); }, setItem: () => { throw new Error("blocked"); }, removeItem: () => {} };
  keepDraft(broken, { lab: "/a.yaml", id: "m1", areas: [], lines: [] });
  assert.equal(readDraft(broken, "/a.yaml", ["m1"]), null);
});
