// Review (Copilot #2): Escape never cancels a running upload or import; the sheets' own popup guard decides.
import { test } from "node:test";
import assert from "node:assert/strict";
import { escapeLayer } from "../src/panels/kit.js";

test("Escape in the image store leaves the upload and import sheets to their popup (and its guard)", () => {
  assert.equal(escapeLayer({ uploadOpen: true }), null);
  assert.equal(escapeLayer({ toolOpen: "template" }), null);
  assert.equal(escapeLayer({ asking: true, addOpen: true }), null);
  assert.equal(escapeLayer({ addOpen: true, open: {} }), "add");
  assert.equal(escapeLayer({ open: {} }), "product");
  assert.equal(escapeLayer({}), null);
});
