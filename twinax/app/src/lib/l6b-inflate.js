// Inflate (RFC 1951, inside zlib's RFC 1950 wrapper) for a stream that never ends: a screen's ZRLE rectangles are pieces
// of ONE compressed stream that lasts as long as the connection, each piece flushed at the rectangle's end. So this keeps
// the last 32 KiB it gave out (later pieces point back into it) and takes the stream piece by piece. A piece that stops
// in the middle of a block is kept and finished with the next one: nothing of a half-read block is ever given out.
const WINDOW = 32768, FAST = 9;
const LEN_BASE = [3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31, 35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195, 227, 258];
const LEN_EXTRA = [0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0];
const DIST_BASE = [1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193, 257, 385, 513, 769, 1025, 1537, 2049, 3073, 4097, 6145, 8193, 12289, 16385, 24577];
const DIST_EXTRA = [0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13];
const ORDER = [16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15];
const MORE = { more: true };          // thrown when a piece ends inside a block: not an error, the rest comes with the next piece

// A Huffman code from its code lengths: a table answering the first FAST bits at once, and the counts for longer codes.
function code(lengths) {
  const count = new Uint16Array(16), offs = new Uint16Array(16), symbols = new Uint16Array(lengths.length);
  for (const l of lengths) count[l]++;
  count[0] = 0;
  let left = 1;
  for (let l = 1; l < 16; l++) { left = (left << 1) - count[l]; if (left < 0) throw new Error("the compressed screen data is damaged (a code table has too many codes)"); }
  for (let l = 1; l < 15; l++) offs[l + 1] = offs[l] + count[l];
  for (let s = 0; s < lengths.length; s++) if (lengths[s]) symbols[offs[lengths[s]]++] = s;
  const fast = new Uint16Array(1 << FAST);
  let first = 0, index = 0;
  for (let l = 1; l <= FAST; l++) {
    for (let i = 0; i < count[l]; i++) {
      let c = first + i, rev = 0;
      for (let b = 0; b < l; b++) { rev = (rev << 1) | (c & 1); c >>= 1; }       // the stream gives a code's first bit first
      for (let k = rev; k < 1 << FAST; k += 1 << l) fast[k] = (l << 12) | symbols[index + i];
    }
    index += count[l]; first = (first + count[l]) << 1;
  }
  return { count, symbols, fast };
}

let FIXED = null;
function fixed() {
  if (!FIXED) {
    const l = new Uint8Array(288);
    l.fill(8, 0, 144); l.fill(9, 144, 256); l.fill(7, 256, 280); l.fill(8, 280, 288);
    FIXED = [code(l), code(new Uint8Array(30).fill(5))];
  }
  return FIXED;
}

export class Inflate {
  constructor() {
    this.window = new Uint8Array(0);     // the end of what was given out so far
    this.rest = null;                    // a piece's tail that stopped inside a block
    this.restBit = 0;
    this.started = false;                // the two bytes of zlib's own header are behind us
    this.ended = false;
  }

  // One piece of the stream -> the bytes it holds (a view valid until the next push); refused past `max` bytes (a
  // stream that unpacks to more than its picture can hold: audit 12-13, C2-03).
  push(piece, max = Infinity) {
    let input = piece;
    if (this.rest) {
      input = new Uint8Array(this.rest.length + piece.length);
      input.set(this.rest); input.set(piece, this.rest.length);
    }
    this.in = input; this.bit = this.rest ? this.restBit : 0; this.rest = null;
    const hist = this.window.length;
    this.limit = hist + max;
    if (!this.out || this.out.length < hist + Math.max(4096, piece.length * 4)) this.out = new Uint8Array(hist + Math.max(4096, piece.length * 4));
    this.out.set(this.window);
    this.n = hist;
    let mark = this.bit, kept = this.n;
    try {
      if (!this.started) {
        const cmf = this.bits(8), flg = this.bits(8);
        if ((cmf & 15) !== 8 || ((cmf << 8) | flg) % 31 || flg & 32) throw new Error("the compressed screen data does not start as a zlib stream");
        this.started = true;
        mark = this.bit;
      }
      while (!this.ended && this.bit < this.in.length * 8) {
        mark = this.bit; kept = this.n;
        const last = this.bits(1), type = this.bits(2);
        if (type === 0) this.stored();
        else if (type === 1) this.block(...fixed());
        else if (type === 2) this.block(...this.tables());
        else throw new Error("the compressed screen data is damaged (a block of no known kind)");
        if (last) this.ended = true;
      }
      mark = this.bit; kept = this.n;
    } catch (e) {
      if (e !== MORE) throw e;
      this.n = kept;
    }
    if (mark < this.in.length * 8) { this.rest = this.in.slice(mark >> 3); this.restBit = mark & 7; }
    const got = this.out.subarray(hist, this.n);
    this.window = this.out.slice(Math.max(0, this.n - WINDOW), this.n);
    this.in = null;
    return got;
  }

  bits(n) {
    if (this.bit + n > this.in.length * 8) throw MORE;
    const p = this.bit >> 3, a = this.in;
    const v = ((a[p] | (a[p + 1] << 8) | (a[p + 2] << 16)) >>> (this.bit & 7)) & ((1 << n) - 1);
    this.bit += n;
    return v;
  }

  symbol(c) {
    const p = this.bit >> 3, a = this.in;
    const e = c.fast[((a[p] | (a[p + 1] << 8) | (a[p + 2] << 16)) >>> (this.bit & 7)) & ((1 << FAST) - 1)];
    if (e) {
      if (this.bit + (e >> 12) > a.length * 8) throw MORE;
      this.bit += e >> 12;
      return e & 0xfff;
    }
    let v = 0, first = 0, index = 0;                    // a code longer than the table answers (or one cut by the piece's end)
    for (let l = 1; l < 16; l++) {
      v |= this.bits(1);
      const n = c.count[l];
      if (v - n < first) return c.symbols[index + (v - first)];
      index += n; first = (first + n) << 1; v <<= 1;
    }
    throw new Error("the compressed screen data is damaged (a code that is in no table)");
  }

  room(n) {
    if (this.n + n > this.limit) throw new Error("the compressed screen data unpacks to more than its picture");
    if (this.n + n <= this.out.length) return;
    const bigger = new Uint8Array(Math.max(this.out.length * 2, this.n + n));
    bigger.set(this.out.subarray(0, this.n));
    this.out = bigger;
  }

  stored() {
    this.bit = (this.bit + 7) & ~7;
    const len = this.bits(16), not = this.bits(16);
    if ((len ^ 0xffff) !== not) throw new Error("the compressed screen data is damaged (a stored block's length)");
    const p = this.bit >> 3;
    if (p + len > this.in.length) throw MORE;
    this.room(len);
    this.out.set(this.in.subarray(p, p + len), this.n);
    this.n += len; this.bit += len * 8;
  }

  tables() {
    const nlen = this.bits(5) + 257, ndist = this.bits(5) + 1, ncode = this.bits(4) + 4;
    const cl = new Uint8Array(19);
    for (let i = 0; i < ncode; i++) cl[ORDER[i]] = this.bits(3);
    const lens = new Uint8Array(nlen + ndist), cc = code(cl);
    for (let i = 0; i < nlen + ndist;) {
      const s = this.symbol(cc);
      if (s < 16) { lens[i++] = s; continue; }
      const prev = s === 16 ? lens[i - 1] : 0, rep = s === 16 ? 3 + this.bits(2) : s === 17 ? 3 + this.bits(3) : 11 + this.bits(7);
      if ((s === 16 && !i) || i + rep > nlen + ndist) throw new Error("the compressed screen data is damaged (a code table's lengths)");
      lens.fill(prev, i, i + rep); i += rep;
    }
    return [code(lens.subarray(0, nlen)), code(lens.subarray(nlen))];
  }

  block(lit, dist) {
    for (;;) {
      const s = this.symbol(lit);
      if (s < 256) { if (this.n === this.out.length) this.room(1); this.out[this.n++] = s; continue; }
      if (s === 256) return;
      if (s > 285) throw new Error("the compressed screen data is damaged (a length that does not exist)");
      const len = LEN_BASE[s - 257] + this.bits(LEN_EXTRA[s - 257]);
      const d = this.symbol(dist);
      if (d > 29) throw new Error("the compressed screen data is damaged (a distance that does not exist)");
      const back = DIST_BASE[d] + this.bits(DIST_EXTRA[d]);
      if (back > this.n) throw new Error("the compressed screen data is damaged (it points before its own start)");
      this.room(len);
      const o = this.out;
      let from = this.n - back, to = this.n;
      if (back >= len) o.copyWithin(to, from, from + len);
      else for (let i = 0; i < len; i++) o[to + i] = o[from + i];      // overlapping: the copy feeds itself, byte by byte
      this.n += len;
    }
  }
}
