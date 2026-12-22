// A network's picture says whether it leads out of the lab (owner, 12-20: "its clearly not a cloud node so is it a bridge?").
import { test } from "node:test";
import assert from "node:assert/strict";
import { netGlyph, isOutside, netWord } from "../src/lib/glyphs.js";

test("what leads out of the lab is a cloud, whatever way it goes; the lab's own is a switch unless its maker gave it a cloud", () => {
  for (const type of ["pnet0", "pnet9", "nat", "tap:tap-cloud", "udp:10.0.0.1:5000", "card:eno1"]) assert.deepEqual([isOutside({ type }), netGlyph({ type, icon: "lan.png" })], [true, "cloud"], type);
  for (const type of ["bridge", "ovs", "", undefined]) assert.deepEqual([isOutside({ type }), netGlyph({ type, icon: "lan.png" })], [false, "lan"], String(type));
  assert.equal(netGlyph({ type: "bridge", icon: "cloud.png" }), "cloud");
  assert.equal(netGlyph({ type: "ovs", icon: "cloud.png" }), "lan", "the compatible API's default for it, chosen by nobody");
  assert.deepEqual([netWord({ type: "bridge" }), netWord({ type: "ovs" }), netWord({ type: "pnet0" }), netWord({ type: "bridge", icon: "cloud.png" })], ["switch", "switch", "cloud", "cloud"]);
  assert.equal(isOutside({ type: "bridge", icon: "cloud.png" }), false, "its picture changes nothing about where it leads");
});
