// A device's screen over RFB (the VNC protocol, RFC 6143), twinax's own client: bytes in, pictures out. No page, no
// socket: `send(bytes)` is how it talks, `feed(bytes)` is what it hears, and a `surface` is what it draws on
// ({ resize(w, h), blit(x, y, w, h, rgba), copy(sx, sy, x, y, w, h), cursor(rgba, w, h, hotX, hotY) }), so the same code
// runs in the pane (a canvas) and in the tests (an array).
// It asks for 32-bit colour in the canvas's own order and takes ZRLE, Hextile, CopyRect and Raw rectangles, a new screen
// size, the guest's pointer picture, and QEMU's key events (the key's place on the keyboard, so the guest's own layout
// decides the letter, as on a real keyboard).
import { Inflate } from "./l6b-inflate.js";

const ENC = { raw: 0, copy: 1, hextile: 5, zrle: 16, size: -223, cursor: -239, pointerMode: -257, qemuKeys: -258 };
const WANT = [ENC.zrle, ENC.hextile, ENC.copy, ENC.raw, ENC.size, ENC.cursor, ENC.qemuKeys, ENC.pointerMode];
const text = (bytes) => String.fromCharCode(...bytes);
// the largest screen and pointer picture taken: a wrong or hostile screen never makes the page wait for, or unpack,
// gigabytes (audit 12-13, C2-03; 8192 holds an 8K screen)
const MAX_SIDE = 8192, MAX_CURSOR = 512, MAX_WORDS = 1000;        // the last: of its name, or of why it refused
const PIXELS = new Set([ENC.raw, ENC.copy, ENC.hextile, ENC.zrle]);

export class Rfb {
  constructor({ send, surface, onState = () => {}, onEnd = () => {} }) {
    this.send = send; this.surface = surface; this.onState = onState; this.onEnd = onEnd;
    this.buf = new Uint8Array(1 << 16); this.r = 0; this.w = 0;
    this.step = this.version;
    this.width = 0; this.height = 0; this.name = "";
    this.qemuKeys = false; this.absolute = true; this.ready = false; this.dead = false;
    this.inflate = new Inflate();
    this.rects = 0; this.rect = null; this.skip = 0;
    this.frames = 0; this.bytes = 0;
  }

  // ---- bytes in
  feed(data) {
    if (this.dead) return;
    this.bytes += data.length;
    if (this.w + data.length > this.buf.length) {       // no room at the end: what is unread moves to the front, or to a larger buffer
      const have = this.w - this.r;
      if (have + data.length <= this.buf.length) this.buf.copyWithin(0, this.r, this.w);
      else {
        const next = new Uint8Array(Math.max(this.buf.length * 2, (have + data.length) * 2));
        next.set(this.buf.subarray(this.r, this.w));
        this.buf = next;
      }
      this.r = 0; this.w = have;
    }
    this.buf.set(data, this.w); this.w += data.length;
    try {
      while (!this.dead && this.step.call(this)) { /* one whole piece taken: the next */ }
    } catch (e) {
      this.fail(e.message || String(e));
    }
    if (this.r === this.w) this.r = this.w = 0;
  }

  fail(why) {
    if (this.dead) return;
    this.dead = true;
    this.onEnd(why);
  }

  have(n) { return this.w - this.r >= n; }
  u8(at = 0) { return this.buf[this.r + at]; }
  u16(at = 0) { return (this.buf[this.r + at] << 8) | this.buf[this.r + at + 1]; }
  u32(at = 0) { return ((this.buf[this.r + at] << 24) | (this.buf[this.r + at + 1] << 16) | (this.buf[this.r + at + 2] << 8) | this.buf[this.r + at + 3]) >>> 0; }
  s32(at = 0) { return this.u32(at) | 0; }
  take(n) { const b = this.buf.subarray(this.r, this.r + n); this.r += n; return b; }

  // ---- the handshake
  version() {
    if (!this.have(12)) return false;
    const m = /^RFB (\d{3})\.(\d{3})\n$/.exec(text(this.take(12)));
    if (!m) throw new Error("what answered is not a screen (no RFB greeting)");
    const v = Number(m[1]) * 1000 + Number(m[2]);
    this.minor = v >= 3008 ? 8 : v >= 3007 ? 7 : 3;
    this.send(new TextEncoder().encode(`RFB 003.00${this.minor}\n`));
    this.step = this.minor === 3 ? this.security33 : this.security;
    return true;
  }

  security() {
    if (!this.have(1)) return false;
    const n = this.u8();
    if (n === 0) { this.r += 1; this.step = this.reason; return true; }
    if (!this.have(1 + n)) return false;
    const types = [...this.take(1 + n).subarray(1)];
    if (!types.includes(1)) throw new Error("this screen asks for a password of its own, which twinax lab does not send");
    this.send(new Uint8Array([1]));
    if (this.minor === 8) this.step = this.result;
    else this.hello();
    return true;
  }

  security33() {
    if (!this.have(4)) return false;
    const type = this.u32(); this.r += 4;
    if (type === 0) { this.step = this.reason; return true; }
    if (type !== 1) throw new Error("this screen asks for a password of its own, which twinax lab does not send");
    this.hello();
    return true;
  }

  result() {
    if (!this.have(4)) return false;
    const bad = this.u32(); this.r += 4;
    if (bad) { this.step = this.reason; return true; }
    this.hello();
    return true;
  }

  reason() {
    if (!this.have(4) || !this.have(4 + Math.min(this.u32(), MAX_WORDS))) return false;
    const n = Math.min(this.u32(), MAX_WORDS); this.r += 4;
    throw new Error(`the screen refused the connection: ${text(this.take(n))}`);
  }

  hello() {
    this.send(new Uint8Array([1]));                      // shared: the owner, a viewer and a desktop client see it together
    this.step = this.init;
  }

  init() {
    if (!this.have(24) || !this.have(24 + Math.min(this.u32(20), MAX_WORDS))) return false;
    this.width = this.u16(0); this.height = this.u16(2);
    this.sizeOk(this.width, this.height);
    const n = this.u32(20), shown = Math.min(n, MAX_WORDS);
    this.r += 24;
    this.name = new TextDecoder().decode(this.take(shown));
    this.surface.resize(this.width, this.height);
    // 32 bits a pixel, 24 of colour, little-endian, red at 16, green at 8, blue at 0: every encoding below reads that
    this.send(new Uint8Array([0, 0, 0, 0, 32, 24, 0, 1, 0, 255, 0, 255, 0, 255, 16, 8, 0, 0, 0, 0]));
    const enc = new Uint8Array(4 + 4 * WANT.length), v = new DataView(enc.buffer);
    enc[0] = 2; v.setUint16(2, WANT.length);
    WANT.forEach((e, i) => v.setInt32(4 + 4 * i, e));
    this.send(enc);
    this.ready = true;
    this.onState({ width: this.width, height: this.height, name: this.name });
    this.ask(false);
    this.step = this.message;
    if (n > shown) this.pass(n - shown);
    return true;
  }

  // Bytes nobody reads (text the guest copied, the rest of a long name): let go as they come, never gathered (C2-03)
  pass(n) { this.skip = n; this.step = this.passing; }
  passing() {
    const n = Math.min(this.skip, this.w - this.r);
    this.r += n; this.skip -= n;
    if (this.skip) return false;
    this.step = this.message;
    return true;
  }

  ask(incremental) {
    const m = new Uint8Array(10), v = new DataView(m.buffer);
    m[0] = 3; m[1] = incremental ? 1 : 0; v.setUint16(6, this.width); v.setUint16(8, this.height);
    this.send(m);
  }

  // ---- what the screen says
  message() {
    if (!this.have(1)) return false;
    const type = this.u8();
    if (type === 0) {                                    // a picture update: its rectangles follow
      if (!this.have(4)) return false;
      this.rects = this.u16(2); this.r += 4;
      this.step = this.rectangle;
      if (!this.rects) this.updated();
      return true;
    }
    if (type === 1) {                                    // a colour map: never used with true colour, skipped
      if (!this.have(6) || !this.have(6 + 6 * this.u16(4))) return false;
      this.r += 6 + 6 * this.u16(4);
      return true;
    }
    if (type === 2) { this.r += 1; return true; }        // a bell
    if (type === 3) {                                    // text the guest copied
      if (!this.have(8)) return false;
      const n = this.u32(4);
      this.r += 8;
      this.pass(n);
      return true;
    }
    throw new Error(`the screen sent a message this page does not know (${type})`);
  }

  updated() {
    this.frames += 1;
    this.step = this.message;
    this.ask(true);
  }

  rectangle() {
    if (!this.rect) {
      if (!this.have(12)) return false;
      this.rect = { x: this.u16(0), y: this.u16(2), w: this.u16(4), h: this.u16(6), enc: this.s32(8) };
      this.r += 12;
      if (PIXELS.has(this.rect.enc)) this.inside(this.rect);   // before its bytes are waited for
      if (this.rect.enc === ENC.cursor && (this.rect.w > MAX_CURSOR || this.rect.h > MAX_CURSOR)) throw new Error("the screen sent a pointer picture too large to be one");
    }
    const t = this.rect;
    let done;
    if (t.enc === ENC.raw) done = this.raw(t);
    else if (t.enc === ENC.copy) done = this.copyRect(t);
    else if (t.enc === ENC.hextile) done = this.hextile(t);
    else if (t.enc === ENC.zrle) done = this.zrle(t);
    else if (t.enc === ENC.size) { this.resize(t.w, t.h); done = true; }
    else if (t.enc === ENC.cursor) done = this.cursor(t);
    else if (t.enc === ENC.qemuKeys) { this.qemuKeys = true; done = true; }
    else if (t.enc === ENC.pointerMode) { this.absolute = t.x !== 0; this.onState({ absolute: this.absolute }); done = true; }
    else throw new Error(`the screen sent a picture in a form this page did not ask for (${t.enc})`);
    if (!done) return false;
    this.rect = null;
    if (--this.rects === 0) this.updated();
    return true;
  }

  sizeOk(w, h) {
    if (w > MAX_SIDE || h > MAX_SIDE) throw new Error(`the screen says it is ${w}x${h}: larger than any screen shown here`);
  }

  resize(w, h) {
    this.sizeOk(w, h);
    this.width = w; this.height = h;
    this.surface.resize(w, h);
    this.onState({ width: w, height: h, name: this.name });
  }

  inside(t) {
    if (t.x + t.w > this.width || t.y + t.h > this.height) throw new Error("the screen sent a picture larger than itself");
  }

  raw(t) {
    const n = t.w * t.h * 4;
    if (!this.have(n)) return false;
    this.inside(t);
    const src = this.take(n), out = new Uint8ClampedArray(n);
    for (let i = 0; i < n; i += 4) { out[i] = src[i + 2]; out[i + 1] = src[i + 1]; out[i + 2] = src[i]; out[i + 3] = 255; }
    if (n) this.surface.blit(t.x, t.y, t.w, t.h, out);
    return true;
  }

  copyRect(t) {
    if (!this.have(4)) return false;
    this.inside(t);
    const sx = this.u16(0), sy = this.u16(2);
    this.r += 4;
    if (sx + t.w > this.width || sy + t.h > this.height) throw new Error("the screen copied from outside itself");
    this.surface.copy(sx, sy, t.x, t.y, t.w, t.h);
    return true;
  }

  // Hextile: 16x16 tiles, each raw, or a background with coloured boxes on it. A tile is taken only when all of it is here.
  hextile(t) {
    if (!t.out) { this.inside(t); t.out = new Uint8ClampedArray(t.w * t.h * 4); t.tx = 0; t.ty = 0; t.bg = [0, 0, 0]; t.fg = [0, 0, 0]; }
    while (t.ty < t.h) {
      const tw = Math.min(16, t.w - t.tx), th = Math.min(16, t.h - t.ty);
      if (!this.have(1)) return false;
      const sub = this.u8();
      let p = 1;
      if (sub & 1) {
        if (!this.have(1 + tw * th * 4)) return false;
        for (let y = 0; y < th; y++) for (let x = 0; x < tw; x++, p += 4) this.dot(t, t.tx + x, t.ty + y, this.buf[this.r + p + 2], this.buf[this.r + p + 1], this.buf[this.r + p]);
      } else {
        const need = 1 + (sub & 2 ? 4 : 0) + (sub & 4 ? 4 : 0) + (sub & 8 ? 1 : 0);
        if (!this.have(need)) return false;
        const pixel = () => { const c = [this.buf[this.r + p + 2], this.buf[this.r + p + 1], this.buf[this.r + p]]; p += 4; return c; };
        const bg = sub & 2 ? pixel() : t.bg, fg = sub & 4 ? pixel() : t.fg;
        const boxes = sub & 8 ? this.buf[this.r + p++] : 0, each = sub & 16 ? 6 : 2;
        if (!this.have(p + boxes * each)) return false;
        t.bg = bg; t.fg = fg;
        this.box(t, t.tx, t.ty, tw, th, bg);
        for (let i = 0; i < boxes; i++) {
          const c = sub & 16 ? pixel() : fg, xy = this.buf[this.r + p++], wh = this.buf[this.r + p++];
          const bx = xy >> 4, by = xy & 15, bw = (wh >> 4) + 1, bh = (wh & 15) + 1;
          if (bx + bw > tw || by + bh > th) throw new Error("the screen sent a box outside its tile");
          this.box(t, t.tx + bx, t.ty + by, bw, bh, c);
        }
      }
      this.r += p;
      t.tx += 16;
      if (t.tx >= t.w) { t.tx = 0; t.ty += 16; }
    }
    if (t.w && t.h) this.surface.blit(t.x, t.y, t.w, t.h, t.out);
    return true;
  }

  dot(t, x, y, r, g, b) {
    const i = (y * t.w + x) * 4;
    t.out[i] = r; t.out[i + 1] = g; t.out[i + 2] = b; t.out[i + 3] = 255;
  }

  box(t, x, y, w, h, c) {
    for (let yy = y; yy < y + h; yy++) {
      let i = (yy * t.w + x) * 4;
      for (let xx = 0; xx < w; xx++, i += 4) { t.out[i] = c[0]; t.out[i + 1] = c[1]; t.out[i + 2] = c[2]; t.out[i + 3] = 255; }
    }
  }

  // ZRLE: the rectangle's bytes are one piece of the connection's compressed stream; inside, 64x64 tiles, each raw, one
  // colour, a small palette (packed, or run lengths), or run lengths of full colours. A colour is 3 bytes: blue, green, red.
  zrle(t) {
    if (!this.have(4)) return false;
    if (this.u32() > t.w * t.h * 5 + 65536) throw new Error("the screen sent a compressed picture larger than its rectangle");
    if (!this.have(4 + this.u32())) return false;
    this.inside(t);
    // at most 4 bytes a pixel (a run of one in full colours) and a palette a tile: what one picture can hold
    const most = t.w * t.h * 4 + Math.ceil(t.w / 64) * Math.ceil(t.h / 64) * 400 + 1024;
    const n = this.u32(); this.r += 4;
    const z = this.inflate.push(this.take(n), most);
    const out = new Uint8ClampedArray(t.w * t.h * 4);
    let p = 0;
    const need = (k) => { if (p + k > z.length) throw new Error("the screen's compressed picture ends too early"); };
    for (let ty = 0; ty < t.h; ty += 64) {
      const th = Math.min(64, t.h - ty);
      for (let tx = 0; tx < t.w; tx += 64) {
        const tw = Math.min(64, t.w - tx);
        need(1);
        const sub = z[p++];
        const put = (x, y, o) => { const i = ((ty + y) * t.w + tx + x) * 4; out[i] = z[o + 2]; out[i + 1] = z[o + 1]; out[i + 2] = z[o]; out[i + 3] = 255; };
        if (sub === 0) {
          need(tw * th * 3);
          for (let y = 0; y < th; y++) for (let x = 0; x < tw; x++, p += 3) put(x, y, p);
        } else if (sub === 1) {
          need(3);
          for (let y = 0; y < th; y++) for (let x = 0; x < tw; x++) put(x, y, p);
          p += 3;
        } else if (sub <= 16) {                            // a palette of 2 to 16 colours, its indexes packed in each row
          const pal = p, bits = sub === 2 ? 1 : sub <= 4 ? 2 : 4;
          need(sub * 3 + Math.ceil(tw * bits / 8) * th);
          p += sub * 3;
          for (let y = 0; y < th; y++) {
            for (let x = 0, shift = 8 - bits; x < tw; x++) {
              const index = (z[p] >> shift) & ((1 << bits) - 1);
              if (index >= sub) throw new Error("the screen named a colour that is not in its palette");
              put(x, y, pal + index * 3);
              if ((shift -= bits) < 0) { shift = 8 - bits; p++; }
              else if (x === tw - 1) p++;                  // a row's last byte is left half used
            }
          }
        } else if (sub === 128 || sub >= 130) {            // run lengths: of full colours (128), or of palette colours (130 and up)
          const size = sub === 128 ? 0 : sub - 128, pal = p;
          need(size * 3);
          p += size * 3;
          for (let at = 0; at < tw * th;) {
            let colour, run = 1;
            if (!size) { need(3); colour = p; p += 3; run = 0; }
            else {
              need(1);
              const index = z[p++];
              if ((index & 127) >= size) throw new Error("the screen named a colour that is not in its palette");
              colour = pal + (index & 127) * 3;
              if (index & 128) run = 0;
            }
            if (!run) {                                    // the length follows: 255s add up, the last byte ends it
              run = 1;
              for (;;) { need(1); const b = z[p++]; run += b; if (b !== 255) break; }
            }
            if (at + run > tw * th) throw new Error("the screen sent a run longer than its tile");
            for (let i = 0; i < run; i++, at++) put(at % tw, (at / tw) | 0, colour);
          }
        } else throw new Error(`the screen sent a tile of no known kind (${sub})`);
      }
    }
    if (t.w && t.h) this.surface.blit(t.x, t.y, t.w, t.h, out);
    return true;
  }

  // The guest's pointer picture: its pixels, then one bit per pixel saying where it is not see-through.
  cursor(t) {
    const pixels = t.w * t.h * 4, row = (t.w + 7) >> 3;
    if (!this.have(pixels + row * t.h)) return false;
    const src = this.take(pixels + row * t.h), out = new Uint8ClampedArray(pixels);
    for (let y = 0; y < t.h; y++) for (let x = 0; x < t.w; x++) {
      const i = (y * t.w + x) * 4;
      out[i] = src[i + 2]; out[i + 1] = src[i + 1]; out[i + 2] = src[i];
      out[i + 3] = (src[pixels + y * row + (x >> 3)] >> (7 - (x & 7))) & 1 ? 255 : 0;
    }
    this.surface.cursor?.(out, t.w, t.h, t.x, t.y);
    return true;
  }

  // ---- what the viewer does
  // A key: `keysym` is the letter or key it means, `xt` its place on the keyboard (a PC scancode; 0xe0xx for the
  // extended keys). QEMU takes the place and lets the guest's layout decide; any other screen gets the meaning.
  key(down, keysym, xt) {
    if (!this.ready || this.dead) return;
    if (this.qemuKeys && xt) {
      const m = new Uint8Array(12), v = new DataView(m.buffer);
      m[0] = 255; m[1] = 0; v.setUint16(2, down ? 1 : 0); v.setUint32(4, keysym || 0);
      v.setUint32(8, xt >> 8 === 0xe0 ? (xt & 0x7f) | 0x80 : xt);
      this.send(m);
    } else if (keysym) {
      const m = new Uint8Array(8);
      m[0] = 4; m[1] = down ? 1 : 0; new DataView(m.buffer).setUint32(4, keysym);
      this.send(m);
    }
  }

  // The pointer: where it is on the guest's screen, and which buttons are down (bit 0 left, 1 middle, 2 right, 3 and 4 the wheel).
  // A guest whose mouse moves by steps (QEMU says so with its pointer-mode change) takes the movement, 0x7FFF meaning
  // none (QEMU ui/vnc.c pointer_event); it took a place as a step before (audit 12-13, C2-04).
  pointer(x, y, buttons) {
    if (!this.ready || this.dead) return;
    const m = new Uint8Array(6), v = new DataView(m.buffer);
    m[0] = 5; m[1] = buttons & 0xff;
    const px = Math.max(0, Math.min(this.width - 1, Math.round(x))), py = Math.max(0, Math.min(this.height - 1, Math.round(y)));
    if (this.absolute) { v.setUint16(2, px); v.setUint16(4, py); }
    else {
      const step = (d) => 0x7fff + Math.max(-0x7fff, Math.min(0x8000, d));
      v.setUint16(2, step(this.lastX === undefined ? 0 : px - this.lastX)); v.setUint16(4, step(this.lastY === undefined ? 0 : py - this.lastY));
    }
    this.lastX = px; this.lastY = py;
    this.send(m);
  }
}
