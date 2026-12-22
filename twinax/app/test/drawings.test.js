// F8: texts and shapes edited the way GNS3 edits them, stored in the format labs already use; an item that cannot be read
// exactly is never rewritten (F5).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readItem, writeItem, newItem, storedType, decode, makeText, makeShape, isText, MIN_SIZE } from "../src/lib/texts.js";
import { resizeBox, lineBox, dragBox } from "../src/lib/geometry.js";

const b64 = (s) => Buffer.from(s, "utf8").toString("base64");
const EVE_TEXT = '<div id="customText1" class="customShape customText context-menu" data-path="1" style="position:absolute;top:150px;left:120px;width:200px;height:40px;z-index:1001"><p align="center" style="color:#000;font-size:14px">Core &amp; edge</p></div>';
const EVE_BOX = '<div id="customShape2" class="customShape context-menu" data-path="2" style="position:absolute;top:10px;left:20px;width:120px;height:90px;z-index:1000"><svg width="120" height="90"><rect x="1" y="1" width="118" height="88" rx="6" stroke="#0891b2" stroke-width="2" fill="#0891b2" fill-opacity="0.08"></rect></svg></div>';
const EVE_CIRCLE = '<div id="customShape3" class="customShape context-menu" style="position:absolute;top:0px;left:0px;width:100px;height:60px;z-index:1000"><svg width="100" height="60"><ellipse cx="50" cy="30" rx="48" ry="28" stroke="#e11d48" stroke-width="3" fill="none"/></svg></div>';

test("stored text and shapes read into plain values", () => {
  const t = readItem(b64(EVE_TEXT));
  assert.equal(t.kind, "text"); assert.equal(t.text, "Core & edge"); assert.equal(t.color, "#000000"); assert.equal(t.size, 14);
  assert.deepEqual([t.left, t.top, t.width, t.height, t.z, t.rotation], [120, 150, 200, 40, 1001, 0]);
  const r = readItem(b64(EVE_BOX));
  assert.equal(r.kind, "rect"); assert.equal(r.stroke, "#0891b2"); assert.equal(r.fill, "#0891b2"); assert.equal(r.fillOpacity, 0.08); assert.equal(r.radius, 6);
  const e = readItem(b64(EVE_CIRCLE));
  assert.equal(e.kind, "ellipse"); assert.equal(e.fill, ""); assert.equal(e.strokeWidth, 3);
  for (const k of ["square", "circle", "line"]) assert.ok(readItem(makeShape(5, k, "#0891b2", 3, 4)), k);
  assert.equal(readItem(makeShape(5, "line", "#0891b2", 3, 4)).kind, "line");
  assert.equal(readItem(makeText(6, "a", 0, 0)).text, "a");
});

test("read then written back gives the same item, and a box stays a box after every edit", () => {
  for (const src of [b64(EVE_TEXT), b64(EVE_BOX), b64(EVE_CIRCLE), makeShape(4, "line", "#123456", 1, 2)]) {
    const a = readItem(src), again = readItem(writeItem(9, a));
    assert.deepEqual(again, a);
  }
  const box = readItem(b64(EVE_BOX));
  for (const edit of [{ fill: "" }, { stroke: "#ff0000", strokeWidth: 5 }, { dash: "dashed" }, { dash: "none" }, { rotation: 30 }, { radius: 0 }, { z: 2001 }, { width: 300 }]) {
    const out = writeItem(2, { ...box, ...edit });
    assert.equal(isText(out), false, JSON.stringify(edit));
    assert.equal(readItem(out).kind, "rect", JSON.stringify(edit));
    for (const [k, v] of Object.entries(edit)) assert.deepEqual(readItem(out)[k], v, k);
  }
});

test("text keeps its line breaks, style and a theme colour when none was chosen", () => {
  const t = { ...newItem("text", { left: 5, top: 6, width: 180, height: 40 }), text: "Site A\n10.0.0.0/24 <core>", bold: true, italic: true, font: "mono", size: 18, align: "right" };
  const back = readItem(writeItem(3, t));
  assert.deepEqual(back, t);
  assert.equal(back.color, "", "the default follows the theme");
  assert.ok(!/#1e293b/.test(decode(writeItem(3, t)).html), "no fixed dark grey");
});

test("an item that cannot be read exactly is never rewritten", () => {
  assert.equal(readItem(b64('<div style="left:1px;top:2px"><p>one <b>bold</b> word</p></div>')), null);
  assert.equal(readItem(b64('<div style="left:1px;top:2px"><svg><rect/><rect/></svg></div>')), null);
  assert.equal(readItem(b64('<div style="left:1px;top:2px"><svg><path d="M0 0"/></svg></div>')), null);
  assert.equal(readItem("%%%not base64"), null);
});

test("rotation and the layer are kept in the stored style", () => {
  const r = readItem(writeItem(1, { ...readItem(b64(EVE_BOX)), rotation: -45.5, z: 2003 }));
  assert.equal(r.rotation, -45.5); assert.equal(r.z, 2003);
  assert.match(decode(writeItem(1, r)).style, /transform:rotate\(-45.5deg\)/);
});

test("stored types are text, circle and square", () => {
  assert.deepEqual(["text", "rect", "ellipse", "line"].map(storedType), ["text", "square", "circle", "square"]);
});

test("a click gives a default size, a drag gives its own size; never size zero", () => {
  assert.deepEqual(dragBox({ x: 10, y: 10 }, { x: 12, y: 11 }), { left: 10, top: 10, width: 160, height: 90, clicked: true });
  assert.deepEqual(dragBox({ x: 100, y: 80 }, { x: 20, y: 10 }), { left: 20, top: 10, width: 80, height: 70, clicked: false });
  const n = newItem("rect", { left: 0, top: 0, width: 1, height: 0 });
  assert.ok(n.width >= MIN_SIZE && n.height >= MIN_SIZE);
});

test("resizing keeps the opposite edge in place, with or without rotation, and never under the minimum", () => {
  const b = { left: 100, top: 100, width: 100, height: 50 };
  assert.deepEqual(resizeBox(b, 0, 1, 1, 20, 10), { left: 100, top: 100, width: 120, height: 60 });
  assert.deepEqual(resizeBox(b, 0, -1, 0, 30, 999), { left: 130, top: 100, width: 70, height: 50 });
  assert.equal(resizeBox(b, 0, 1, 1, -500, -500).width, 12);
  // rotated 90 degrees: the box's own x axis points down on screen; dragging the right handle down grows the width
  const r = resizeBox(b, 90, 1, 0, 0, 40);
  assert.equal(Math.round(r.width), 140);
  // the left edge (its top on screen) stays put: the centre moved 20 px down
  assert.equal(Math.round(r.top + r.height / 2), 145);
});

test("a line's box contains both ends with room for the stroke", () => {
  const l = lineBox({ x: 50, y: 80 }, { x: 10, y: 20 });
  assert.deepEqual(l, { left: 4, top: 14, width: 52, height: 72, ax: 46, ay: 66, bx: 6, by: 6 });
});

test("a device added without a drop point never lands on another one (F21)", async () => {
  const { freeSpot } = await import("../src/lib/geometry.js");
  const taken = [];
  for (let i = 0; i < 5; i++) {
    const p = freeSpot(taken, { left: 400, top: 300 });
    assert.ok(!taken.some((b) => Math.abs(b.left - p.left) < 120 && Math.abs(b.top - p.top) < 110), `add ${i} overlaps`);
    assert.equal(p.left % 20, 0); assert.equal(p.top % 20, 0);
    taken.push(p);
  }
  assert.deepEqual(freeSpot([], { left: 401, top: 299 }), { left: 400, top: 300 });
});

test("a legacy ellipse keeps its own geometry: drawn and saved as stored, scaled only by a resize (review 2026-12-02)", async () => {
  const { shapeGeom } = await import("../src/lib/texts.js");
  const LEG = '<div id="customShape9" class="customShape context-menu" style="position:absolute;top:0px;left:0px;width:100px;height:60px;z-index:1000"><svg width="100" height="60"><ellipse cx="20" cy="15" rx="10" ry="8" stroke="#e11d48" stroke-width="2" fill="none"></ellipse></svg></div>';
  const it = readItem(b64(LEG));
  assert.deepEqual(shapeGeom(it), { cx: 20, cy: 15, rx: 10, ry: 8 });
  for (const edit of [{}, { stroke: "#123456" }, { strokeWidth: 4 }, { rotation: 10 }, { fill: "#00ff00" }]) {
    const html = decode(writeItem(9, { ...it, ...edit })).html;
    assert.match(html, /cx="20" cy="15" rx="10" ry="8"/, JSON.stringify(edit));
  }
  const big = readItem(writeItem(9, { ...it, width: 200, height: 120 }));
  assert.deepEqual(shapeGeom(big), { cx: 40, cy: 30, rx: 20, ry: 16 });
  const rect = readItem(b64('<div class="customShape" style="position:absolute;top:0px;left:0px;width:100px;height:60px;z-index:1000"><svg width="100" height="60"><rect x="10" y="5" width="30" height="20" stroke="#000000" stroke-width="1" fill="none"></rect></svg></div>'));
  assert.match(decode(writeItem(1, { ...rect, stroke: "#ff0000" })).html, /x="10" y="5" width="30" height="20"/);
  const canvas = (await import("node:fs")).readFileSync(new URL("../src/Canvas.svelte", import.meta.url), "utf8");
  assert.ok(/shapeGeom\(it\)/.test(canvas), "the canvas still draws a shape to fill its box");
});
