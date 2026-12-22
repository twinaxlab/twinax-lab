// A capture is named by what it records, never by its id (row 13).
import { test } from "node:test";
import assert from "node:assert/strict";
import { captureName } from "../src/lib/captures.js";

const lab = { id: "L1", nodes: { 2: { name: "PC2", interfaces: { 0: { name: "eth0" } } } } };
test("a label a person reads is kept; the server's own stand-ins give the device and its port", () => {
  assert.equal(captureName({ id: "1789-2-0", label: "PC2 eth0 to LAN" }, lab), "PC2 eth0 to LAN");
  for (const label of ["", "node 2 port 0", "l2-0 end a", "1789-2-0"]) assert.equal(captureName({ id: "1789-2-0", label }, lab), "PC2 eth0", label);
  assert.equal(captureName({ id: "1789-2-0", label: "", lab: "OTHER" }, lab), "A cable not in this lab");   // the same numbers in another lab
  assert.equal(captureName({ id: "1789-9-0" }, lab), "A cable not in this lab");
});
