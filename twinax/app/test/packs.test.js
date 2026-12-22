import { test } from "node:test";
import assert from "node:assert/strict";
import { batches } from "../src/lib/packs.js";

test("a big icon pack goes in batches under the size and count limits; nothing is lost or repeated", () => {
  const files = Array.from({ length: 95 }, (_, i) => ({ name: `i${i}.png`, size: 300 * 1024 }));
  const b = batches(files);
  assert.ok(b.length > 1);
  assert.equal(b.flat().length, 95);
  assert.deepEqual(b.flat().map((f) => f.name), files.map((f) => f.name));
  for (const part of b) {
    assert.ok(part.length <= 40);
    assert.ok(part.reduce((a, f) => a + Math.ceil(f.size / 3) * 4, 0) <= 8 * 1024 * 1024);
  }
  assert.deepEqual(batches([]), []);
  assert.equal(batches([{ size: 20 * 1024 * 1024 }]).length, 1);          // one oversize file still goes alone (the server refuses it)
});
