import { test } from "node:test";
import assert from "node:assert/strict";
import { linkLook } from "../src/lib/symbols.js";

// 12-03: "Stop traffic" leaves the ports up; the cable must still read as suspended (live ui_test found it)
test("a stopped or pulled cable looks suspended although its ports are up", () => {
  const fx = { quality: true, capture: true };
  assert.equal(linkLook({ up: true, link: { state: "stopped" } }, 0, fx).state, "suspended");
  assert.equal(linkLook({ up: true, link: { state: "disconnected" } }, 0, fx).state, "suspended");
  assert.equal(linkLook({ up: false }, 0, fx).state, "suspended");
  assert.equal(linkLook({ up: true, link: { state: "up" } }, 0, fx).state, "ok");
  assert.equal(linkLook({ up: true }, 0, fx).state, "ok");
});
