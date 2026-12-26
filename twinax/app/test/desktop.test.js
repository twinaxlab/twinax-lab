import { test } from "node:test";
import assert from "node:assert/strict";
import { mover, inDesktop, ownWindow } from "../src/lib/desktop.js";

const at = (head, control = false) => ({ closest: (q) => (q.startsWith("header.top,") ? head : control) || null });
const ev = (x, target = at(true), more = {}) => ({ button: 0, buttons: 1, clientX: x, clientY: 10, target, ...more });

test("the desktop app's header moves the window once the pointer moves, and a double click makes it large (12-26: a press took the pointer, so the second click was never seen)", () => {
  const said = [], m = mover((w) => said.push(w));
  m.down(ev(100)); m.move(ev(102)); m.up(); m.down(ev(102)); m.up(); m.double(ev(102));
  assert.deepEqual(said, ["max"], "a double click with a shaking hand moves nothing");
  m.down(ev(100)); m.move(ev(110)); m.move(ev(120));
  assert.deepEqual(said, ["max", "drag"], "asked once a move");
  m.down(ev(100, at(true, true))); m.move(ev(130)); m.double(ev(100, at(true, true)));
  m.down(ev(100, at(false))); m.move(ev(130)); m.move(ev(140, at(true), { buttons: 0 }));
  assert.equal(said.length, 2, "never from a button or the drawing");
  assert.equal(inDesktop({}), false);
  assert.equal(ownWindow({ __TWINAX_DESKTOP__: "0.5.7" }), false, "an app of before keeps the system's bar: no second set of buttons, which it would not answer");
  assert.equal(ownWindow({ __TWINAX_DESKTOP__: "0.5.8", __TWINAX_WINDOW__: 1 }), true);
  assert.equal(ownWindow({ __TWINAX_DESKTOP__: "0.5.8", __TWINAX_WINDOW__: 1, opener: {} }), false, "a console's own window has the system's bar (seen 12-26: the buttons lay on its Share)");
});
