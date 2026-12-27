// The keyboard of a screen: for each key the browser reports, its place on a PC keyboard (the scancode a guest's own
// layout turns into a letter) and what it means (an X11 keysym, for a screen that only takes meanings).

// KeyboardEvent.code -> PC scancode (set 1); 0xe0xx are the extended keys.
export const XT = {
  Escape: 0x01, Digit1: 0x02, Digit2: 0x03, Digit3: 0x04, Digit4: 0x05, Digit5: 0x06, Digit6: 0x07, Digit7: 0x08, Digit8: 0x09, Digit9: 0x0a,
  Digit0: 0x0b, Minus: 0x0c, Equal: 0x0d, Backspace: 0x0e, Tab: 0x0f, KeyQ: 0x10, KeyW: 0x11, KeyE: 0x12, KeyR: 0x13, KeyT: 0x14, KeyY: 0x15,
  KeyU: 0x16, KeyI: 0x17, KeyO: 0x18, KeyP: 0x19, BracketLeft: 0x1a, BracketRight: 0x1b, Enter: 0x1c, ControlLeft: 0x1d, KeyA: 0x1e, KeyS: 0x1f,
  KeyD: 0x20, KeyF: 0x21, KeyG: 0x22, KeyH: 0x23, KeyJ: 0x24, KeyK: 0x25, KeyL: 0x26, Semicolon: 0x27, Quote: 0x28, Backquote: 0x29,
  ShiftLeft: 0x2a, Backslash: 0x2b, KeyZ: 0x2c, KeyX: 0x2d, KeyC: 0x2e, KeyV: 0x2f, KeyB: 0x30, KeyN: 0x31, KeyM: 0x32, Comma: 0x33,
  Period: 0x34, Slash: 0x35, ShiftRight: 0x36, NumpadMultiply: 0x37, AltLeft: 0x38, Space: 0x39, CapsLock: 0x3a, F1: 0x3b, F2: 0x3c, F3: 0x3d,
  F4: 0x3e, F5: 0x3f, F6: 0x40, F7: 0x41, F8: 0x42, F9: 0x43, F10: 0x44, NumLock: 0x45, ScrollLock: 0x46, Numpad7: 0x47, Numpad8: 0x48,
  Numpad9: 0x49, NumpadSubtract: 0x4a, Numpad4: 0x4b, Numpad5: 0x4c, Numpad6: 0x4d, NumpadAdd: 0x4e, Numpad1: 0x4f, Numpad2: 0x50,
  Numpad3: 0x51, Numpad0: 0x52, NumpadDecimal: 0x53, IntlBackslash: 0x56, F11: 0x57, F12: 0x58, KanaMode: 0x70, IntlRo: 0x73, Convert: 0x79,
  NonConvert: 0x7b, IntlYen: 0x7d, NumpadEnter: 0xe01c, ControlRight: 0xe01d, NumpadDivide: 0xe035, PrintScreen: 0xe037, AltRight: 0xe038,
  Pause: 0xe046, Home: 0xe047, ArrowUp: 0xe048, PageUp: 0xe049, ArrowLeft: 0xe04b, ArrowRight: 0xe04d, End: 0xe04f, ArrowDown: 0xe050,
  PageDown: 0xe051, Insert: 0xe052, Delete: 0xe053, MetaLeft: 0xe05b, MetaRight: 0xe05c, ContextMenu: 0xe05d,
};

// KeyboardEvent.key -> keysym, for the keys that are not a character.
const NAMED = {
  Backspace: 0xff08, Tab: 0xff09, Enter: 0xff0d, Pause: 0xff13, ScrollLock: 0xff14, Escape: 0xff1b, Home: 0xff50, ArrowLeft: 0xff51,
  ArrowUp: 0xff52, ArrowRight: 0xff53, ArrowDown: 0xff54, PageUp: 0xff55, PageDown: 0xff56, End: 0xff57, PrintScreen: 0xff61, Insert: 0xff63,
  ContextMenu: 0xff67, NumLock: 0xff7f, F1: 0xffbe, F2: 0xffbf, F3: 0xffc0, F4: 0xffc1, F5: 0xffc2, F6: 0xffc3, F7: 0xffc4, F8: 0xffc5,
  F9: 0xffc6, F10: 0xffc7, F11: 0xffc8, F12: 0xffc9, CapsLock: 0xffe5, Delete: 0xffff, AltGraph: 0xfe03,
};
// the keys that have a left and a right one: KeyboardEvent.code -> keysym
const SIDED = { ShiftLeft: 0xffe1, ShiftRight: 0xffe2, ControlLeft: 0xffe3, ControlRight: 0xffe4, AltLeft: 0xffe9, AltRight: 0xffea,
  MetaLeft: 0xffeb, MetaRight: 0xffec };

// What a key event means -> keysym, or 0 when it has none (a dead key, a key this table does not know).
export function keysym(e) {
  if (SIDED[e.code] && e.key !== "AltGraph") return SIDED[e.code];
  if (NAMED[e.key]) return NAMED[e.key];
  const chars = [...String(e.key || "")];
  if (chars.length !== 1) return 0;
  const cp = chars[0].codePointAt(0);
  if (cp < 0x20) return 0;
  return cp < 0x100 ? cp : 0x01000000 + cp;              // Latin-1 as it is; every other character by its Unicode number
}

// the signs a US keyboard gives with Shift held, and how long a machine's screen plays one key event (QEMU: 10 ms each, and
// it drops what comes past 1024 waiting): typed text stays behind that
const SHIFTED = new Set('ABCDEFGHIJKLMNOPQRSTUVWXYZ~!@#$%^&*()_+{}|:"<>?');
const SHIFT = 0xffe1, EVENT_MS = 15;

// The wheel as a screen takes it: one notch (bit 8 up, 16 down) once 50 pixels are scrolled, never one per event: a
// touchpad sends dozens of a few pixels each, and a sideways swipe none that counts (Duet C-506). -> bit, or 0
export function wheel() {
  let at = 0;
  return ({ deltaY, deltaMode = 0 }) => {
    at += deltaMode ? deltaY * 19 : deltaY;                 // counted in lines (Firefox) or pages: a line is about 19 pixels
    if (Math.abs(at) < 50) return 0;
    const bit = at < 0 ? 8 : 16;
    at = 0;
    return bit;
  };
}

// Which keys are down, so each one is let go with what it was pressed as, and all of them when the pane loses the keyboard.
export class Keys {
  constructor(sendKey, mac = /^Mac/.test(globalThis.navigator?.platform || "")) {
    this.sendKey = sendKey;
    this.mac = mac;
    this.down = new Map();                               // code (or key, for a keyboard that reports no code) -> [keysym, scancode]
  }

  press(e) {
    const id = e.code || `key:${e.key}`, sym = keysym(e), xt = XT[e.code] || 0;
    if (!sym && !xt) return false;
    // Windows reports AltGr as a left Ctrl and a right Alt at the same moment: that Ctrl is let go, or the guest gets
    // Ctrl+AltGr and no character (audit 12-13, C2-05; noVNC's rule). A Ctrl the user holds came earlier.
    if (e.key === "AltGraph" && this.ctrlAt !== undefined && Math.abs((e.timeStamp ?? 0) - this.ctrlAt) < 50) this.release({ code: "ControlLeft" });
    this.ctrlAt = e.code === "ControlLeft" ? (e.timeStamp ?? 0) : undefined;
    this.sendKey(true, sym, xt);
    // macOS tells no release of a key let go while Cmd is held, and Caps Lock as down when it goes on, up when it goes off:
    // each is one whole press here, or the guest keeps it down (Duet C-505); Shift, Ctrl and Alt do tell theirs (V-37)
    if (this.mac && (e.code === "CapsLock" || (e.metaKey && !/^(Meta|Shift|Control|Alt)/.test(e.code)))) this.sendKey(false, sym, xt);
    else this.down.set(id, [sym, xt]);
    return true;
  }

  release(e) {
    if (this.mac && e.code === "CapsLock") return this.press(e);
    const id = e.code || `key:${e.key}`, was = this.down.get(id);
    if (!was) return false;
    this.down.delete(id);
    this.sendKey(false, was[0], was[1]);
    return true;
  }

  releaseAll() {
    for (const [sym, xt] of this.down.values()) this.sendKey(false, sym, xt);
    this.down.clear();
  }

  // Text typed as keys (the screen's "Type clipboard"; a browser hands no paste to a screen): each character by its
  // meaning alone; a new line is Enter, a tab is Tab (audit C2-17). A machine's screen finds the key but never holds Shift
  // for it, so Shift is pressed around the signs that need it, one character at a time at the pace it plays them (C2-N2).
  // `go` says whether to go on; true once all of it was typed.
  async type(text, go = () => true, wait = (ms) => new Promise((r) => setTimeout(r, ms))) {
    this.releaseAll();                                   // a key still held would change every character
    for (const ch of String(text || "").replace(/\r\n?/g, "\n")) {
      if (!go()) return false;
      const sym = keysym({ key: ch === "\n" ? "Enter" : ch === "\t" ? "Tab" : ch });
      if (!sym) continue;
      const shift = SHIFTED.has(ch);
      if (shift) this.sendKey(true, SHIFT, 0);
      this.sendKey(true, sym, 0); this.sendKey(false, sym, 0);
      if (shift) this.sendKey(false, SHIFT, 0);
      await wait((shift ? 4 : 2) * EVENT_MS);
    }
    return true;
  }

  // Ctrl+Alt+Delete, which a browser never hands to a page: pressed and let go in order.
  ctrlAltDel() {
    const combo = [[0xffe3, XT.ControlLeft], [0xffe9, XT.AltLeft], [0xffff, XT.Delete]];
    for (const [sym, xt] of combo) this.sendKey(true, sym, xt);
    for (const [sym, xt] of combo.reverse()) this.sendKey(false, sym, xt);
  }
}

// A pointer event's buttons (the browser's bit order: left, right, middle) -> the screen's (left, middle, right).
export function buttonMask(buttons) {
  return (buttons & 1) | ((buttons & 4) >> 1) | ((buttons & 2) << 1);
}
