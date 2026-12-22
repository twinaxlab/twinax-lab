// twinax's own RFB client (src/lib/l6b-rfb.js) against a screen written here: the handshake, every picture form it asks
// for (each ZRLE and Hextile tile kind, built by an encoder of this file and compressed by zlib itself), cut anywhere,
// and what a key and the pointer become on the wire.
import { test } from "node:test";
import assert from "node:assert/strict";
import zlib from "node:zlib";
import { Rfb } from "../src/lib/l6b-rfb.js";
import { Keys, XT, keysym, buttonMask } from "../src/lib/l6b-keys.js";

class Surface {
  resize(w, h) { this.w = w; this.h = h; this.px = new Uint8ClampedArray(w * h * 4); this.sizes = [...(this.sizes || []), [w, h]]; }
  blit(x, y, w, h, rgba) { for (let r = 0; r < h; r++) this.px.set(rgba.subarray(r * w * 4, (r + 1) * w * 4), ((y + r) * this.w + x) * 4); }
  copy(sx, sy, x, y, w, h) {
    const from = new Uint8ClampedArray(w * h * 4);
    for (let r = 0; r < h; r++) from.set(this.px.subarray(((sy + r) * this.w + sx) * 4, ((sy + r) * this.w + sx + w) * 4), r * w * 4);
    this.blit(x, y, w, h, from);
  }
  cursor(rgba, w, h, hx, hy) { this.pointer = { rgba, w, h, hx, hy }; }
  at(x, y) { return [...this.px.subarray((y * this.w + x) * 4, (y * this.w + x) * 4 + 4)]; }
}

const u16 = (v) => [v >> 8, v & 255], u32 = (v) => [(v >>> 24) & 255, (v >>> 16) & 255, (v >>> 8) & 255, v & 255];
const bytes = (...parts) => Uint8Array.from(parts.flat(Infinity));
const serverInit = (w, h, name = "QEMU (Win)") => bytes(u16(w), u16(h), 32, 24, 0, 1, u16(255), u16(255), u16(255), 16, 8, 0, 0, 0, 0, u32(name.length), [...Buffer.from(name)]);
const update = (...rects) => bytes(0, 0, u16(rects.length), rects);
const rect = (x, y, w, h, enc, body = []) => [u16(x), u16(y), u16(w), u16(h), u32(enc >>> 0), [...body]];

function client() {
  const sent = [], surface = new Surface(), states = [], ends = [];
  const rfb = new Rfb({ send: (b) => sent.push(Buffer.from(b)), surface, onState: (s) => states.push(s), onEnd: (why) => ends.push(why) });
  return { rfb, sent, surface, states, ends };
}

function connected(w = 100, h = 70) {
  const c = client();
  c.rfb.feed(bytes([...Buffer.from("RFB 003.008\n")], 1, 1, u32(0), [...serverInit(w, h)]));
  c.sent.length = 0;
  return c;
}

// A picture to send: every pixel its own colour, so a pixel in the wrong place is seen.
const colour = (x, y) => [(x * 7 + y * 3) & 255, (x * 5 + y * 11 + 40) & 255, (x * 13 + y) & 255];
const wire = ([r, g, b]) => [b, g, r, 0];                      // 32 bits a pixel, little-endian, red at 16
const cpixel = ([r, g, b]) => [b, g, r];

function sender() {
  const d = zlib.createDeflate(), chunks = [];
  d.on("data", (c) => chunks.push(c));
  return async (buf) => {
    chunks.length = 0;
    d.write(Buffer.from(buf));
    await new Promise((ok) => d.flush(zlib.constants.Z_SYNC_FLUSH, ok));
    return [...Buffer.concat(chunks)];
  };
}

test("the handshake: version, no password, shared, then the colour order and the picture forms it takes", () => {
  const c = client();
  c.rfb.feed(Buffer.from("RFB 003.008\n"));
  assert.equal(c.sent.pop().toString(), "RFB 003.008\n");
  c.rfb.feed(bytes(2, 2, 1));                                   // offered: a password, or none
  assert.deepEqual([...c.sent.pop()], [1]);
  c.rfb.feed(bytes(u32(0)));
  assert.deepEqual([...c.sent.pop()], [1]);                     // shared
  c.rfb.feed(serverInit(1024, 768));
  assert.deepEqual([c.surface.w, c.surface.h, c.rfb.name], [1024, 768, "QEMU (Win)"]);
  assert.deepEqual(c.states, [{ width: 1024, height: 768, name: "QEMU (Win)" }]);
  assert.deepEqual([...c.sent[0]], [0, 0, 0, 0, 32, 24, 0, 1, 0, 255, 0, 255, 0, 255, 16, 8, 0, 0, 0, 0]);
  const enc = c.sent[1], list = [];
  for (let i = 4; i < enc.length; i += 4) list.push(enc.readInt32BE(i));
  assert.deepEqual([enc[0], enc.readUInt16BE(2)], [2, list.length]);
  assert.deepEqual(list, [16, 5, 1, 0, -223, -239, -258, -257]);
  assert.deepEqual([...c.sent[2]], [3, 0, 0, 0, 0, 0, ...u16(1024), ...u16(768)]);      // the whole picture, once
});

test("an older screen's handshakes, a password asked, a refusal with its reason", () => {
  let c = client();
  c.rfb.feed(Buffer.from("RFB 003.003\n"));
  assert.equal(c.sent.pop().toString(), "RFB 003.003\n");
  c.rfb.feed(bytes(u32(1), [...serverInit(640, 480)]));
  assert.equal(c.surface.w, 640);
  c = client();
  c.rfb.feed(Buffer.from("RFB 003.007\n"));
  c.rfb.feed(bytes(1, 1, [...serverInit(800, 600)]));           // 3.7: no result after "none"
  assert.equal(c.surface.h, 600);
  c = client();
  c.rfb.feed(bytes([...Buffer.from("RFB 003.008\n")], 1, 2));
  assert.match(c.ends[0], /asks for a password of its own/);
  c = client();
  c.rfb.feed(bytes([...Buffer.from("RFB 003.008\n")], 0, u32(8), [...Buffer.from("too many")]));
  assert.equal(c.ends[0], "the screen refused the connection: too many");
  c = client();
  c.rfb.feed(Buffer.from("SSH-2.0-dropb"));
  assert.match(c.ends[0], /not a screen/);
});

test("raw and copied rectangles land where they say, and each update asks for the next", () => {
  const c = connected(40, 30);
  const body = [];
  for (let y = 0; y < 6; y++) for (let x = 0; x < 9; x++) body.push(wire(colour(x, y)));
  c.rfb.feed(update(rect(5, 4, 9, 6, 0, body.flat())));
  assert.deepEqual(c.surface.at(5, 4), [...colour(0, 0), 255]);
  assert.deepEqual(c.surface.at(13, 9), [...colour(8, 5), 255]);
  assert.deepEqual(c.surface.at(14, 9), [0, 0, 0, 0]);
  assert.deepEqual([...c.sent.pop()], [3, 1, 0, 0, 0, 0, ...u16(40), ...u16(30)]);       // only what changes from now on
  c.rfb.feed(update(rect(20, 20, 9, 6, 1, [u16(5), u16(4)].flat())));
  assert.deepEqual(c.surface.at(28, 25), [...colour(8, 5), 255]);
  assert.equal(c.rfb.frames, 2);
  assert.throws(() => { const d = connected(10, 10); d.rfb.feed(update(rect(5, 5, 9, 6, 0, body.flat()))); assert.match(d.ends[0], /larger than itself/); throw new Error("said"); }, /said/);
});

// ---- Hextile, built here: each tile raw, or a background with boxes
function hextile(w, h, kinds) {
  const out = [], want = new Map();
  let k = 0, bg = null, fg = null;
  for (let ty = 0; ty < h; ty += 16) for (let tx = 0; tx < w; tx += 16) {
    const tw = Math.min(16, w - tx), th = Math.min(16, h - ty), kind = kinds[k++ % kinds.length];
    const set = (x, y, c) => want.set(`${tx + x},${ty + y}`, c);
    if (kind === "raw") {
      out.push(1);
      for (let y = 0; y < th; y++) for (let x = 0; x < tw; x++) { out.push(wire(colour(tx + x, ty + y))); set(x, y, colour(tx + x, ty + y)); }
      continue;
    }
    const nbg = kind === "same" && bg ? bg : colour(tx, ty), nfg = [255 - nbg[0], nbg[1], 9];
    let sub = 0; const body = [];
    if (nbg !== bg) { sub |= 2; body.push(wire(nbg)); bg = nbg; }
    for (let y = 0; y < th; y++) for (let x = 0; x < tw; x++) set(x, y, nbg);
    if (kind === "boxes" || kind === "coloured") {
      const boxes = [[0, 0, Math.min(3, tw), 1], [tw - 1, th - 1, 1, 1], [Math.min(2, tw - 1), Math.min(1, th - 1), 1, Math.min(4, th - Math.min(1, th - 1))]];
      sub |= 8;
      if (kind === "coloured") sub |= 16; else { sub |= 4; body.push(wire(nfg)); fg = nfg; }
      body.push(boxes.length);
      boxes.forEach(([bx, by, bw, bh], i) => {
        const c = kind === "coloured" ? [i * 50, 200, 100 + i] : nfg;
        if (kind === "coloured") body.push(wire(c));
        body.push((bx << 4) | by, ((bw - 1) << 4) | (bh - 1));
        for (let y = by; y < by + bh; y++) for (let x = bx; x < bx + bw; x++) set(x, y, c);
      });
    }
    out.push(sub, body);
  }
  return { body: out.flat(Infinity), want };
}

test("Hextile: raw tiles, a background kept from the tile before, boxes in one colour and in their own", () => {
  const { body, want } = hextile(53, 37, ["bg", "same", "boxes", "raw", "coloured", "same", "boxes"]);
  const c = connected(80, 60);
  c.rfb.feed(update(rect(11, 7, 53, 37, 5, body)));
  for (const [key, col] of want) { const [x, y] = key.split(",").map(Number); assert.deepEqual(c.surface.at(11 + x, 7 + y), [...col, 255], key); }
  assert.equal(c.rfb.frames, 1);
  assert.deepEqual(c.ends, []);
});

// ---- ZRLE, built here: each 64x64 tile in the form named, the whole rectangle one piece of zlib's stream
function zrle(w, h, forms, shade = 0) {
  const out = [], want = new Map();
  let k = 0;
  for (let ty = 0; ty < h; ty += 64) for (let tx = 0; tx < w; tx += 64) {
    const tw = Math.min(64, w - tx), th = Math.min(64, h - ty), form = forms[k++ % forms.length];
    const px = [];
    const pal = (n) => Array.from({ length: n }, (_, i) => [(i * 37 + shade) & 255, (200 - i * 9) & 255, (i * 91 + tx) & 255]);
    if (form === "raw") { for (let y = 0; y < th; y++) for (let x = 0; x < tw; x++) px.push(colour(tx + x + shade, ty + y)); out.push(0, px.map(cpixel)); }
    else if (form === "solid") { const c = colour(tx + shade, ty + 1); for (let i = 0; i < tw * th; i++) px.push(c); out.push(1, cpixel(c)); }
    else if (form.startsWith("packed")) {
      const n = Number(form.slice(6)), p = pal(n), bits = n === 2 ? 1 : n <= 4 ? 2 : 4;
      out.push(n, p.map(cpixel));
      for (let y = 0; y < th; y++) {
        let byte = 0, used = 0;
        for (let x = 0; x < tw; x++) {
          const i = (x * 3 + y * 5 + (x >> 3)) % n;
          px.push(p[i]); byte = (byte << bits) | i; used += bits;
          if (used === 8) { out.push(byte); byte = 0; used = 0; }
        }
        if (used) out.push(byte << (8 - used));
      }
    } else {                                                    // "rle" (full colours) or "prleN" (a palette of N)
      const n = form === "rle" ? 0 : Number(form.slice(4)), p = n ? pal(n) : null;
      out.push(128 + n, n ? p.map(cpixel) : []);
      for (let at = 0, i = 0; at < tw * th; i++) {
        const run = Math.min(tw * th - at, [1, 2, 255, 256, 700, 1, 40][i % 7]);
        const c = n ? p[i % n] : colour(i + shade, at & 63);
        for (let j = 0; j < run; j++) px.push(c);
        if (n) out.push(run === 1 ? i % n : [(i % n) | 128]); else out.push(cpixel(c));
        if (!n || run > 1) { let left = run - 1; while (left >= 255) { out.push(255); left -= 255; } out.push(left); }
        at += run;
      }
    }
    px.forEach((c, i) => want.set(`${tx + (i % tw)},${ty + ((i / tw) | 0)}`, c));
  }
  return { plain: out.flat(Infinity), want };
}

test("ZRLE: every tile form, sizes that are no multiple of 64, and a second rectangle on the same compressed stream", async () => {
  const pack = sender(), c = connected(300, 200);
  const forms = ["raw", "solid", "packed2", "packed3", "packed4", "packed7", "packed16", "rle", "prle2", "prle127", "prle5"];
  const a = zrle(201, 150, forms), b = zrle(201, 150, forms.slice().reverse(), 3), again = zrle(201, 150, forms);
  const za = await pack(a.plain), zb = await pack(b.plain), zc = await pack(again.plain);
  assert.ok(zc.length < za.length / 4, "the third piece should point back into the first (one stream, not three)");
  c.rfb.feed(update(rect(9, 3, 201, 150, 16, [u32(za.length), za])));
  for (const [key, col] of a.want) { const [x, y] = key.split(",").map(Number); assert.deepEqual(c.surface.at(9 + x, 3 + y), [...col, 255], `first ${key}`); }
  c.rfb.feed(update(rect(50, 40, 201, 150, 16, [u32(zb.length), zb]), rect(0, 0, 201, 150, 16, [u32(zc.length), zc])));
  for (const [key, col] of again.want) { const [x, y] = key.split(",").map(Number); assert.deepEqual(c.surface.at(x, y), [...col, 255], `third ${key}`); }
  assert.deepEqual(c.surface.at(250, 189), [...b.want.get("200,149"), 255]);
  assert.deepEqual(c.ends, []);
  assert.equal(c.rfb.frames, 2);
});

test("a stream cut anywhere draws the same picture", async () => {
  const pack = sender(), z = zrle(130, 70, ["packed4", "rle", "raw", "prle5", "solid", "packed2"]), h = hextile(40, 33, ["bg", "boxes", "raw", "coloured", "same"]);
  const zz = await pack(z.plain);
  const raw = []; for (let y = 0; y < 3; y++) for (let x = 0; x < 4; x++) raw.push(wire(colour(x, y)));
  const head = bytes([...Buffer.from("RFB 003.008\n")], 1, 1, u32(0), [...serverInit(200, 120)],
    [...update(rect(0, 0, 130, 70, 16, [u32(zz.length), zz]), rect(140, 5, 40, 33, 5, h.body), rect(0, 0, 0, 0, -258), rect(150, 100, 4, 3, 0, raw.flat()))]);
  const stream = bytes([...head], 2, [...update(rect(100, 80, 4, 3, 1, [u16(150), u16(100)].flat()), rect(0, 0, 160, 110, -223))], 3, 0, 0, 0, u32(3), 97, 98, 99);
  const whole = client();
  whole.rfb.feed(stream);
  assert.deepEqual(whole.ends, []);
  assert.deepEqual([whole.surface.w, whole.surface.h, whole.rfb.qemuKeys, whole.rfb.frames], [160, 110, true, 2]);
  for (const step of [1, 2, 7, 64, 1000]) {
    const c = client();
    for (let i = 0; i < stream.length; i += step) c.rfb.feed(stream.subarray(i, i + step));
    assert.deepEqual(c.ends, [], `cut every ${step}`);
    assert.deepEqual(c.surface.sizes, whole.surface.sizes);
    assert.deepEqual(c.sent.map((b) => b.toString("hex")), whole.sent.map((b) => b.toString("hex")), `cut every ${step}`);
  }
  const first = client();
  first.rfb.feed(head);                                          // before the resize: the pictures are all on the screen
  for (const [key, col] of z.want) { const [x, y] = key.split(",").map(Number); assert.deepEqual(first.surface.at(x, y), [...col, 255], key); }
  for (const [key, col] of h.want) { const [x, y] = key.split(",").map(Number); assert.deepEqual(first.surface.at(140 + x, 5 + y), [...col, 255], key); }
  assert.deepEqual(first.surface.at(153, 102), [...colour(3, 2), 255]);
});

test("the guest's pointer picture: its pixels where its mask says, see-through elsewhere", () => {
  const c = connected();
  const px = []; for (let i = 0; i < 6; i++) px.push(wire([10 * i, 20, 30]));
  c.rfb.feed(update(rect(1, 2, 3, 2, -239, [px.flat(), 0b10100000, 0b01000000])));
  const p = c.surface.pointer;
  assert.deepEqual([p.w, p.h, p.hx, p.hy], [3, 2, 1, 2]);
  assert.deepEqual([...p.rgba], [0, 20, 30, 255, 10, 20, 30, 0, 20, 20, 30, 255, 30, 20, 30, 0, 40, 20, 30, 255, 50, 20, 30, 0]);
});

test("what breaks the stream ends the screen with a sentence, and nothing is drawn or sent after", () => {
  for (const [bad, words] of [[bytes(9), /does not know \(9\)/], [update(rect(0, 0, 4, 4, 7)), /did not ask for \(7\)/],
    [update(rect(0, 0, 8, 8, 16, [u32(4), 1, 2, 3, 4])), /zlib stream/], [update(rect(0, 0, 4, 4, 1, [u16(99), u16(0)].flat())), /copied from outside/]]) {
    const c = connected();
    c.rfb.feed(bad);
    assert.match(c.ends[0], words);
    const sent = c.sent.length;
    c.rfb.feed(update(rect(0, 0, 1, 1, 0, [1, 2, 3, 0])));
    c.rfb.key(true, 0x61, 0x1e); c.rfb.pointer(1, 1, 1);
    assert.equal(c.sent.length, sent);
    assert.equal(c.ends.length, 1);
  }
});

test("a key is its place on the keyboard for QEMU and its meaning for any other screen; the pointer stays on the screen", () => {
  const c = connected(100, 70);
  c.rfb.key(true, 0x61, XT.KeyA);
  assert.deepEqual([...c.sent.pop()], [4, 1, 0, 0, ...u32(0x61)]);                       // not QEMU (yet): the meaning
  c.rfb.feed(update(rect(0, 0, 0, 0, -258)));
  c.sent.length = 0;
  c.rfb.key(true, 0x61, XT.KeyA); c.rfb.key(false, 0x61, XT.KeyA);
  assert.deepEqual([...c.sent[0]], [255, 0, 0, 1, ...u32(0x61), ...u32(0x1e)]);
  assert.deepEqual([...c.sent[1]], [255, 0, 0, 0, ...u32(0x61), ...u32(0x1e)]);
  c.rfb.key(true, 0xff51, XT.ArrowLeft);
  assert.deepEqual([...c.sent[2]].slice(8), u32(0xcb));                                  // an extended key: its code with the top bit
  c.rfb.key(true, 0, 0);                                                                 // a key with neither: nothing to say
  assert.equal(c.sent.length, 3);
  c.rfb.pointer(-5, 300.4, 0b101);
  assert.deepEqual([...c.sent[3]], [5, 5, ...u16(0), ...u16(69)]);
  const fresh = client();
  fresh.rfb.key(true, 0x61, XT.KeyA); fresh.rfb.pointer(1, 1, 0);                        // before the screen is there: nothing
  assert.equal(fresh.sent.length, 0);
});

test("the keyboard: what each key means, its place, and every key let go as it was pressed", () => {
  const ev = (code, key) => ({ code, key });
  assert.equal(keysym(ev("KeyA", "a")), 0x61);
  assert.equal(keysym(ev("KeyA", "A")), 0x41);
  assert.equal(keysym(ev("KeyE", "é")), 0xe9);
  assert.equal(keysym(ev("KeyE", "€")), 0x010020ac);
  assert.equal(keysym(ev("Digit1", "😀")), 0x0101f600);
  assert.deepEqual([keysym(ev("ShiftLeft", "Shift")), keysym(ev("ShiftRight", "Shift")), keysym(ev("ControlRight", "Control"))], [0xffe1, 0xffe2, 0xffe4]);
  assert.deepEqual([keysym(ev("AltRight", "Alt")), keysym(ev("AltRight", "AltGraph")), keysym(ev("MetaLeft", "Meta"))], [0xffea, 0xfe03, 0xffeb]);
  assert.deepEqual([keysym(ev("Enter", "Enter")), keysym(ev("F12", "F12")), keysym(ev("Delete", "Delete")), keysym(ev("Escape", "Escape"))], [0xff0d, 0xffc9, 0xffff, 0xff1b]);
  assert.deepEqual([keysym(ev("Quote", "Dead")), keysym(ev("", "Unidentified"))], [0, 0]);
  assert.deepEqual([XT.KeyQ, XT.Space, XT.F1, XT.Delete, XT.ArrowUp, XT.MetaLeft, XT.NumpadEnter], [0x10, 0x39, 0x3b, 0xe053, 0xe048, 0xe05b, 0xe01c]);
  assert.equal(new Set(Object.values(XT)).size, Object.values(XT).length);             // no two keys in one place
  const sent = [], keys = new Keys((down, sym, xt) => sent.push([down, sym, xt]));
  assert.equal(keys.press(ev("ShiftLeft", "Shift")), true);
  keys.press(ev("KeyA", "A"));
  keys.release(ev("ShiftLeft", "Shift"));
  keys.release(ev("KeyA", "a"));                               // let go after Shift: still the A it was pressed as
  assert.deepEqual(sent, [[true, 0xffe1, 0x2a], [true, 0x41, 0x1e], [false, 0xffe1, 0x2a], [false, 0x41, 0x1e]]);
  assert.equal(keys.release(ev("KeyB", "b")), false);          // never pressed here
  assert.equal(keys.press(ev("", "Unidentified")), false);
  sent.length = 0;
  keys.press(ev("ControlLeft", "Control")); keys.press(ev("KeyC", "c"));
  keys.releaseAll();
  assert.deepEqual(sent.slice(2), [[false, 0xffe3, 0x1d], [false, 0x63, 0x2e]]);
  keys.releaseAll();
  assert.equal(sent.length, 4);
  sent.length = 0;
  keys.ctrlAltDel();
  assert.deepEqual(sent, [[true, 0xffe3, 0x1d], [true, 0xffe9, 0x38], [true, 0xffff, 0xe053], [false, 0xffff, 0xe053], [false, 0xffe9, 0x38], [false, 0xffe3, 0x1d]]);
  assert.deepEqual([buttonMask(1), buttonMask(2), buttonMask(4), buttonMask(7)], [1, 4, 2, 7]);
});

test("a screen too large, a rectangle outside the screen and a compressed picture past its size end the screen before any wait (audit 12-13, C2-03)", () => {
  const big = client();
  big.rfb.feed(bytes([...Buffer.from("RFB 003.008\n")], 1, 1, u32(0), [...serverInit(60000, 60000)]));
  assert.match(big.ends[0], /larger than any screen/);
  for (const [bad, words] of [[update(rect(0, 0, 65535, 65535, 0)), /larger than itself/],          // raw: refused before its 17 GB
    [update(rect(0, 0, 9000, 10, -223)), /larger than any screen/],
    [update(rect(0, 0, 4000, 4000, -239)), /pointer picture too large/],
    [update(rect(0, 0, 8, 8, 16, [u32(1 << 30)])), /compressed picture larger/]]) {
    const c = connected();
    c.rfb.feed(bad);
    assert.match(c.ends[0] || "", words);
  }
  // a stream that unpacks to more than its 8x8 picture can hold (a zlib bomb)
  const c = connected();
  const z = zlib.deflateSync(Buffer.alloc(1 << 20), { flush: zlib.constants.Z_SYNC_FLUSH });
  c.rfb.feed(update(rect(0, 0, 8, 8, 16, [u32(z.length), [...z]])));
  assert.match(c.ends[0] || "", /more than its picture/);
});

test("a guest whose mouse moves by steps gets the steps, 0x7FFF meaning none (audit 12-13, C2-04)", () => {
  const c = connected();
  c.rfb.feed(update(rect(0, 0, 0, 0, -257)));                    // QEMU: the pointer is relative now
  c.sent.length = 0;
  c.rfb.pointer(10, 10, 0); c.rfb.pointer(15, 7, 1); c.rfb.pointer(15, 7, 0);
  const at = (m) => [m[1], (m[2] << 8) | m[3], (m[4] << 8) | m[5]];
  const moves = c.sent.filter((m) => m[0] === 5).map(at);
  assert.deepEqual(moves, [[0, 0x7fff, 0x7fff], [1, 0x7fff + 5, 0x7fff - 3], [0, 0x7fff, 0x7fff]]);
  c.rfb.feed(update(rect(1, 0, 0, 0, -257)));                    // absolute again: places
  c.sent.length = 0;
  c.rfb.pointer(20, 30, 0);
  assert.deepEqual(at(c.sent.find((m) => m[0] === 5)), [0, 20, 30]);
});

test("Windows' AltGr (a left Ctrl at the same moment) reaches the guest as AltGr alone (audit 12-13, C2-05)", () => {
  const sent = [], keys = new Keys((down, sym, xt) => sent.push([down, sym, xt]));
  keys.press({ code: "ControlLeft", key: "Control", timeStamp: 1000 });
  keys.press({ code: "AltRight", key: "AltGraph", timeStamp: 1000 });
  keys.press({ code: "KeyE", key: "€", timeStamp: 1100 });
  assert.deepEqual(sent.map(([d, s]) => [d, s]), [[true, 0xffe3], [false, 0xffe3], [true, 0xfe03], [true, 0x10020ac]]);
  assert.equal(keys.release({ code: "ControlLeft", key: "Control" }), false);        // its own let-go: already done
  sent.length = 0;                                                                   // a Ctrl the user holds stays
  const held = new Keys((down, sym, xt) => sent.push([down, sym, xt]));
  held.press({ code: "ControlLeft", key: "Control", timeStamp: 1000 });
  held.press({ code: "AltRight", key: "AltGraph", timeStamp: 1900 });
  assert.deepEqual(sent.map(([d, s]) => [d, s]), [[true, 0xffe3], [true, 0xfe03]]);
});

// A machine's screen as QEMU runs it (ui/vnc.c, ui/input.c): a sign is turned into a key of a US keyboard, Shift is only
// what the viewer holds, one event is played every 10 ms, and what comes past 1024 waiting is dropped
function usGuest() {
  const PLAIN = "`1234567890-=[]\\;',./", SHIFT = '~!@#$%^&*()_+{}|:"<>?';
  const g = { now: 0, free: 0, waiting: [], lost: 0, held: false, text: "" };
  g.play = () => { while (g.waiting.length && g.waiting[0][0] <= g.now) {
    const [, down, sym] = g.waiting.shift();
    if (sym === 0xffe1) { g.held = down; continue; }
    if (!down) continue;
    if (sym === 0xff0d) { g.text += "\n"; continue; }
    const ch = String.fromCodePoint(sym), at = PLAIN.indexOf(ch) >= 0 ? PLAIN.indexOf(ch) : SHIFT.indexOf(ch);
    g.text += /[a-z]/i.test(ch) ? (g.held ? ch.toUpperCase() : ch.toLowerCase()) : at >= 0 ? (g.held ? SHIFT : PLAIN)[at] : ch;
  } };
  g.key = (down, sym) => { g.play(); if (g.waiting.length * 2 >= 1024) { g.lost += 1; return; } g.free = Math.max(g.free, g.now) + 10; g.waiting.push([g.free, down, sym]); };
  return g;
}

test("typed text arrives as it was copied on a machine's screen, however long, and stops when told (round 3, C2-N2)", async () => {
  const g = usGuest(), keys = new Keys((down, sym) => g.key(down, sym));
  keys.press({ code: "ShiftLeft", key: "Shift" });                         // held as the button is clicked: let go first
  const text = "Abc!23#\nset pass \"x_Y~|\\\"; {a:<b>}?\n" + "interface Gi0/1 ".repeat(200);
  const wait = async (ms) => { g.now += ms; g.play(); };
  const all = await keys.type(text, () => true, wait);
  g.now += 1e6; g.play();
  assert.equal(g.lost, 0);
  assert.equal(g.text, text);
  assert.deepEqual([g.held, all], [false, true]);
  let n = 0;
  const sent = [], part = new Keys((down, sym) => sent.push(sym));
  assert.equal(await part.type("abcdef", () => ++n <= 2, async () => {}), false);
  assert.deepEqual(sent, [0x61, 0x61, 0x62, 0x62]);
});

test("a name, a refusal or copied text of any length is never gathered (round 3, C2-03)", () => {
  const start = [...Buffer.from("RFB 003.008\n")], huge = 0xf0000000, lots = new Uint8Array(1 << 20).fill(65);
  const fed = (c) => { for (let i = 0; i < 20; i++) c.rfb.feed(lots); return c.rfb.buf.length; };
  const refuse = client();
  refuse.rfb.feed(bytes(start, 0, u32(huge)));
  fed(refuse);
  assert.match(refuse.ends[0] || "", /^the screen refused the connection: A{100}/);
  assert.ok(refuse.ends[0].length < 1100);
  const name = client(), init = [...serverInit(40, 30, "")].slice(0, 20);
  name.rfb.feed(bytes(start, 1, 1, u32(0), init, u32(huge)));
  assert.ok(fed(name) < 8 << 20);
  assert.equal(name.rfb.name.length, 1000);
  const copied = connected();
  copied.rfb.feed(bytes(3, 0, 0, 0, u32(huge)));
  assert.ok(fed(copied) < 8 << 20);
  // and what follows a long one is read where it starts, however it was cut
  for (const cut of [1, 7, 1000, 5000]) {
    const c = client(), all = bytes(start, 1, 1, u32(0), [...serverInit(8, 8, "N".repeat(3000))], 3, 0, 0, 0, u32(2500), Array(2500).fill(9), 3, 0, 0, 0, u32(0),
      [...update(rect(1, 2, 1, 1, 0, [30, 20, 10, 0]))]);
    for (let i = 0; i < all.length; i += cut) c.rfb.feed(all.subarray(i, i + cut));
    assert.deepEqual([c.ends, c.surface.at(1, 2), c.rfb.name], [[], [10, 20, 30, 255], "N".repeat(1000)], `cut ${cut}`);
  }
});
