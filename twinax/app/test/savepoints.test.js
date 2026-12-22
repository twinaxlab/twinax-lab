import test from "node:test";
import assert from "node:assert/strict";
import { pointsLose } from "../src/lib/savepoints.js";

const pts = [{ id: "a", nodes: { 1: {}, 3: {} } }, { id: "b", nodes: { 3: {} } }, { id: "c", nodes: { 2: {} } }];

test("deleting a device that save points hold says they lose it (final review 12-09, Opus 1)", () => {
  assert.equal(pointsLose(pts, [3]), "2 save points hold this device: they will not bring it back.");
  assert.equal(pointsLose(pts, [2]), "1 save point holds this device: it will not bring it back.");
  assert.equal(pointsLose(pts, new Set([1, 2])), "2 save points hold these devices: they will not bring them back.");
});

test("no save point holding it, or none read: nothing said", () => {
  assert.equal(pointsLose(pts, [9]), "");
  assert.equal(pointsLose(null, [3]), "");
});
