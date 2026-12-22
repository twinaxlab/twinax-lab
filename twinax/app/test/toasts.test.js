// Row 14: a fault stays until it is closed, anything else goes after 6 s of not being read; the same words are one message.
import { test } from "node:test";
import assert from "node:assert/strict";
import { toasts, LIFE, MOST } from "../src/lib/toasts.js";

test("a fault outlives every sweep; a notice goes after its time, and waits while it is read", () => {
  let t = 1000; const q = toasts(() => t);
  q.add("Saved"); const bad = q.add("PC1 did not start", { bad: true });
  t += LIFE - 1; assert.equal(q.sweep().length, 2);
  q.hold(true); t += 60000; assert.equal(q.sweep().length, 2, "nobody loses a message they are reading");
  q.hold(false); assert.equal(q.sweep().length, 2, "its clock goes on from where it stood");
  t += 2; assert.deepEqual(q.sweep().map((x) => x.text), ["PC1 did not start"]);
  t += 3600000; assert.equal(q.sweep().length, 1);
  q.close(bad); assert.equal(q.list.length, 0);
});
test("the same words twice are one message; a full list drops a passing one before a fault", () => {
  const q = toasts(() => 0);
  q.add("A"); q.add("A"); assert.equal(q.list.length, 1);
  for (let i = 0; i < MOST; i++) q.add(`fault ${i}`, { bad: true });
  assert.ok(!q.list.some((x) => x.text === "A")); assert.equal(q.list.length, MOST);
  q.hold(false); assert.equal(q.list.length, MOST);
});
