import test from "node:test";
import assert from "node:assert/strict";
import { resetSaid } from "../src/lib/reset.js";

test("a reset with every step done says so", () => {
  assert.equal(resetSaid({ stop: "success", wipe: "success", start: "success" }), "Lab reset");
});

test("starts still queued are said, not hidden behind a success", () => {
  assert.equal(resetSaid({ stop: "success", wipe: "success", start: "queued for node(s) 3, 4" }), "Lab reset; start queued for node(s) 3, 4");
});
