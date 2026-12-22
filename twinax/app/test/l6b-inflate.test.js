// The screen's own inflate (src/lib/l6b-inflate.js) against zlib itself: one endless stream taken piece by piece, at
// every compression level and strategy, cut where the sender flushed and cut anywhere at all.
import { test } from "node:test";
import assert from "node:assert/strict";
import zlib from "node:zlib";
import { Inflate } from "../src/lib/l6b-inflate.js";

// A deflate stream that stays open: write(buf) -> the bytes zlib gives after a sync flush (a rectangle's piece).
function sender(options = {}) {
  const d = zlib.createDeflate(options), chunks = [];
  d.on("data", (c) => chunks.push(c));
  return async (buf) => {
    chunks.length = 0;
    d.write(buf);
    await new Promise((ok) => d.flush(zlib.constants.Z_SYNC_FLUSH, ok));
    return new Uint8Array(Buffer.concat(chunks));
  };
}

// Screen-like data: runs, repeats of earlier rows, and noise.
function data(n, seed) {
  const out = Buffer.alloc(n);
  let s = seed;
  const rnd = () => (s = (s * 1103515245 + 12345) >>> 0) / 4294967296;
  for (let i = 0; i < n;) {
    const kind = rnd(), len = Math.min(n - i, 1 + Math.floor(rnd() * 300));
    if (kind < 0.4) out.fill(Math.floor(rnd() * 256), i, i + len);
    else if (kind < 0.7 && i > 400) out.copy(out, i, i - 400, i - 400 + len);
    else for (let k = 0; k < len; k++) out[i + k] = Math.floor(rnd() * 256);
    i += len;
  }
  return out;
}

const same = (a, b, why) => assert.ok(Buffer.from(a).equals(Buffer.from(b)), why);

test("pieces of one stream come out as they went in, at every level and strategy", async () => {
  const kinds = [{ level: 0 }, { level: 1 }, { level: 6 }, { level: 9 }, { strategy: zlib.constants.Z_FIXED }, { strategy: zlib.constants.Z_HUFFMAN_ONLY },
    { strategy: zlib.constants.Z_RLE }, { level: 9, memLevel: 9, windowBits: 15 }];
  for (const [k, options] of kinds.entries()) {
    const write = sender(options), inflate = new Inflate();
    for (let i = 0; i < 12; i++) {
      const plain = data(i === 3 ? 0 : 500 + i * 9000, 7 * k + i);
      same(inflate.push(await write(plain)), plain, `${JSON.stringify(options)} piece ${i}`);
    }
  }
});

test("a later piece may point back into an earlier one (the 32 KiB kept between pieces)", async () => {
  const write = sender({ level: 9 }), inflate = new Inflate();
  const first = data(60000, 5);
  same(inflate.push(await write(first)), first);
  const again = await write(first.subarray(30000));             // the same bytes: zlib answers with pointers into the past
  assert.ok(again.length < 2000, `expected pointers, got ${again.length} bytes`);
  same(inflate.push(again), first.subarray(30000));
});

test("a stream cut anywhere gives the same bytes, and never a byte of a block it has not all of", async () => {
  for (const options of [{ level: 6 }, { level: 0 }, { strategy: zlib.constants.Z_FIXED }]) {
    const write = sender(options), plain = [data(4000, 1), data(800, 2), data(7000, 3)];
    const stream = Buffer.concat([await write(plain[0]), await write(plain[1]), await write(plain[2])]);
    const whole = Buffer.concat(plain);
    for (const step of [1, 2, 3, 5, 17, 251, 4096]) {
      const inflate = new Inflate(), got = [];
      for (let i = 0; i < stream.length; i += step) got.push(Buffer.from(inflate.push(new Uint8Array(stream.subarray(i, i + step)))));
      const out = Buffer.concat(got);
      same(out, whole, `${JSON.stringify(options)} cut every ${step}`);
    }
  }
});

test("what is not a zlib stream, or a damaged one, is said and never read as a picture", async () => {
  assert.throws(() => new Inflate().push(new Uint8Array([0x1f, 0x8b, 8, 0])), /does not start as a zlib stream/);
  const piece = await sender({ level: 6 })(data(5000, 9));
  const bad = piece.slice(); bad[2] |= 6;                        // a block of the kind that does not exist
  assert.throws(() => new Inflate().push(bad), /damaged/);
  const stored = await sender({ level: 0 })(data(100, 4));
  const cut = stored.slice(); cut[5] ^= 0xff;                    // a stored block whose two lengths disagree
  assert.throws(() => new Inflate().push(cut), /damaged/);
});
