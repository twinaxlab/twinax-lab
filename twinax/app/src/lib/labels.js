// Port labels on the cables (curved cables, 12-02): each sits a fixed distance from its device along the cable itself, at
// the first spot that covers no device and no other label of the same device. Planned from the STORED positions (a drop
// or a change), never per drag frame; while dragging each label keeps its planned distance along its moving cable.
// Planned again only where something changed (the drop frame, 12-02 bench): the cables whose geometry or port names
// changed, every other cable of their devices (their labels avoid each other), and every cable with a label under a
// device that moved or appeared (Fable round 2, item 5c); the rest keep their plan.
import { pointAt, lengthOf } from "./geometry.js";
import { paragraphs, wrapped } from "./texts.js";
import { NODE_W, NET, NET_ART, NAME_PX, SMALL_PX, LINE } from "./sizes.js";

// A device's or network's name far out (under 50 %): drawn 11 px high on screen, so its baseline goes down as the zoom goes out,
// its top never on the drawing (`base` = the drawing's bottom).
export const nameY = (base, k) => base + Math.max(18, 12 / k);
// the zoom at which 11 px on screen is the size a name has (NAME_PX) from there on: the placing below works for both
export const NAMED = 11 / NAME_PX;
let pen = null;
// how wide a text is at 11 px in the interface's letters (semi-bold); outside a browser about 6.5 px a character
export function textWidth(s) {
  if (typeof document === "undefined") return s.length * 6.5;
  if (!pen) { pen = document.createElement("canvas").getContext("2d"); pen.font = `600 11px ${getComputedStyle(document.documentElement).getPropertyValue("--font-ui") || "sans-serif"}`; }
  return pen.measureText(s).width;
}
// a device's and a network's place for its name (the drawing and the exported picture): box = the edges of what is drawn for it
// a name dragged by hand (owner 12-24): the device's name_at "x,y", where the middle of its name's line stands from the
// middle under the device (cx, base); it stays there at every zoom and side, never placed again. null: placed for it
export const movedName = (s) => { const m = /^(-?\d{1,4}),(-?\d{1,4})$/.exec(s || ""); return m ? { x: +m[1], y: +m[2] } : null; };
export const deviceItem = (n, box, left = n.left, top = n.top) => ({ key: `n:${n.id}`, cx: left + NODE_W / 2, base: top + box.y1, name: n.name, moved: movedName(n.name_at), tile: { x0: left + box.x0, x1: left + box.x1, y0: top + box.y0, y1: top + box.y1 } });
// full: a picture that fills the network's square, not the drawing's own low symbol
export const netItem = (w, left = w.left, top = w.top, full = false) => {
  const x = left + NET / 2, y = top + NET / 2, h = NET_ART / 2, y0 = y - (full ? h : h * 0.78), y1 = y + (full ? h : h * 0.58);
  return { key: `w:${w.id}`, cx: x, base: y1, name: w.name, moved: movedName(w.name_at), tile: { x0: x - h, x1: x + h, y0, y1 } };
};
// the plate behind a text of `size` px at a spot (nameSpot): in the drawing's colour, 4 px of room at its sides and 3 over and under
export function plate(text, spot, size) {
  const w = (textWidth(text || "") * size) / 11;
  return { x: spot.x - (spot.a === "middle" ? w / 2 : spot.a === "end" ? w : 0) - 4, y: spot.y - size * 0.8 - 3, width: w + 8, height: size * 1.05 + 6 };
}
// how far over the drawing a name stands: clear of the marks on its upper corners (console news, state: 7 px), which lay on it (12-21)
const over = (k) => 8 + 3 / k;
// the box a name takes at a side of its item
export function nameBox(it, at, k) {
  const w = (textWidth(it.name || "") + 6) / k, t = it.tile, g = 5 / k;
  if (it.moved) { const x = it.cx + it.moved.x, y = it.base + it.moved.y; return { x0: x - w / 2, x1: x + w / 2, y0: y - 10 / k, y1: y + 3 / k }; }
  if (at === "right" || at === "left") { const y = (t.y0 + t.y1) / 2 + 4 / k, x0 = at === "right" ? t.x1 + g : t.x0 - g - w; return { x0, x1: x0 + w, y0: y - 10 / k, y1: y + 3 / k }; }
  const y = at === "above" ? t.y0 - over(k) : nameY(it.base, k);
  return { x0: it.cx - w / 2, x1: it.cx + w / 2, y0: y - 10 / k, y1: y + 3 / k };
}
// the same with the line of words a failed or starting device has (LINE lower; a name over its device goes up for it)
// words: what stands there now, SMALL_PX high and often wider than the name
export function wordsBox(it, at, k, words = "") {
  const b = nameBox(it, at, k), more = words ? Math.max(0, (textWidth(words) * SMALL_PX) / 11 + 8 - (b.x1 - b.x0)) : 0;
  const x0 = b.x0 - (at === "left" ? more : at === "right" ? 0 : more / 2);
  return { x0, x1: x0 + b.x1 - b.x0 + more, y0: b.y0 - (at === "above" ? LINE : 0), y1: b.y1 + (at === "above" ? 0 : LINE) };
}
// where its text goes: x, y (the baseline), a = text-anchor
export function nameSpot(it, at, k) {
  const t = it.tile, g = 5 / k;
  if (it.moved) return { x: it.cx + it.moved.x, y: it.base + it.moved.y, a: "middle" };
  if (at === "right" || at === "left") return { x: at === "right" ? t.x1 + g : t.x0 - g, y: (t.y0 + t.y1) / 2 + 4 / k, a: at === "right" ? "start" : "end" };
  return { x: it.cx, y: at === "above" ? t.y0 - over(k) : nameY(it.base, k), a: "middle" };
}
// where another person's name stands at an item (owner 12-26: never on the item's own name): over it, else under it, else beside it, at
// the first side clear of the own name (side: where that stands, falsy when it is not drawn; words: the line under it) and of the other
// names (others: boxes); with no side clear, further up or down until it is. -> nameSpot's x, y, a and the text's size
export function whoSpot(it, side, k, text, words = "", others = []) {
  const t = it.tile, g = 12, size = (SMALL_PX * NAMED) / k, mid = (t.y0 + t.y1) / 2 + size * 0.35;
  const spots = [{ x: it.cx, y: t.y0 - g, a: "middle" }, { x: it.cx, y: t.y1 + g + size * 0.8, a: "middle" }, { x: t.x1 + g + 2, y: mid, a: "start" }, { x: t.x0 - g - 2, y: mid, a: "end" }];
  const clear = (s, boxes) => { const p = plate(text, s, size); return !boxes.some((b) => p.x < b.x1 && p.x + p.width > b.x0 && p.y < b.y1 && p.y + p.height > b.y0); };
  const names = side ? [...others, wordsBox(it, it.moved ? "below" : side, k, words)] : others;
  let at = spots.find((s) => clear(s, names));
  // past the last name there is always room, so this ends
  for (let n = 1; !at; n++) at = [{ ...spots[0], y: spots[0].y - n * size }, { ...spots[1], y: spots[1].y + n * size }].find((s) => clear(s, names));
  return { ...at, size };
}
// the box the words of a note take which can be more than its stored one (the exported picture holds all of them) or far less (a port name may stand in the rest)
export function wordsTake({ it, d }) {
  if (it && it.kind !== "text") return null;
  const size = it ? it.size : 14, rows = it ? wrapped(it.text, it.width, size) : wrapped(paragraphs(d.inner).join("\n"), d.width, 14);
  if (!rows.some((l) => l.trim())) return null;
  const w = Math.max(...rows.map((l) => (textWidth(l) * size * 1.12) / 11)) + 8, h = rows.length * (it ? 1.3 * size : 18) + size * 0.3;
  if (!it) return [d.left, d.top, w, h];
  const x = { left: 0, right: it.width - w }[it.align] ?? (it.width - w) / 2, a = ((it.rotation || 0) * Math.PI) / 180, cx = it.width / 2, cy = it.height / 2;
  const at = [[x, 0], [x + w, 0], [x, h], [x + w, h]].map(([px, py]) => [it.left + cx + (px - cx) * Math.cos(a) - (py - cy) * Math.sin(a), it.top + cy + (px - cx) * Math.sin(a) + (py - cy) * Math.cos(a)]);
  const x0 = Math.min(...at.map((p) => p[0])), y0 = Math.min(...at.map((p) => p[1]));
  return [x0, y0, Math.max(...at.map((p) => p[0])) - x0, Math.max(...at.map((p) => p[1])) - y0];
}

// does the segment p-q touch the box
function crosses(b, p, q) {
  let t0 = 0, t1 = 1;
  for (const [o, d, lo, hi] of [[p.x, q.x - p.x, b.x0, b.x1], [p.y, q.y - p.y, b.y0, b.y1]]) {
    if (!d) { if (o < lo || o > hi) return false; continue; }
    const u = (lo - o) / d, v = (hi - o) / d;
    t0 = Math.max(t0, Math.min(u, v)); t1 = Math.min(t1, Math.max(u, v));
    if (t0 > t1) return false;
  }
  return true;
}
// Where each name is written: under its item when there is room, else over it, else beside it, at a side no cable runs through
// (wires: the cables as polylines; owner 12-20); when every side has a cable, where there is room but for it. One with no room anywhere
// is left out (the drawing says how many). notes: the boxes of the lab's written notes, kept readable like a short cable's names. first: keys placed before the rest and always drawn (the pointed-at and selected items and
// their neighbours). items: [{ key, cx, base, name, tile: { x0, x1, y0, y1 } }] in world units; 11 px text is about 6.5 px a
// character. -> Map(key -> "below" | "above" | "right" | "left"), the first ones first.
const SHORT = 150;          // a cable this short between two middles is full of its port names: a name goes there last, over a long one first
export function namesPlaced(items, k, first = [], wires = [], notes = []) {
  const byKey = new Map(items.map((it) => [it.key, it])), must = new Set(first.filter((x) => byKey.has(x))),
    order = [...new Set([...[...must].filter((x) => byKey.get(x).moved), ...must, ...byKey.keys()])];
  const hit = (a, b) => a.x0 < b.x1 && a.x1 > b.x0 && a.y0 < b.y1 && a.y1 > b.y0;
  // a grid of cells about one name wide, so 500 items stay a few thousand checks
  const cell = 120 / k, cells = new Map();
  const put = (b, v) => { for (let x = Math.floor(b.x0 / cell); x <= Math.floor(b.x1 / cell); x++) for (let y = Math.floor(b.y0 / cell); y <= Math.floor(b.y1 / cell); y++) { const c = `${x},${y}`; if (!cells.has(c)) cells.set(c, []); cells.get(c).push(v); } };
  const near = (b) => { const out = new Set(); for (let x = Math.floor(b.x0 / cell); x <= Math.floor(b.x1 / cell); x++) for (let y = Math.floor(b.y0 / cell); y <= Math.floor(b.y1 / cell); y++) for (const v of cells.get(`${x},${y}`) || []) out.add(v); return out; };
  for (const it of items) put(it.tile, { key: it.key, box: it.tile });
  const wide = [];            // a note over thousands of cells is looked at by every name instead of filling them
  for (const b of notes) { const v = { box: b, note: true }; if ((b.x1 - b.x0) * (b.y1 - b.y0) > 2000 * cell * cell) wide.push(v); else put(b, v); }
  for (const w of wires) for (let i = 1; i < w.length; i++) {           // in pieces of one cell, so a long cable is near few names
    const p = w[i - 1], q = w[i], n = Math.max(1, Math.ceil(Math.hypot(q.x - p.x, q.y - p.y) / cell)), on = (t) => ({ x: p.x + (q.x - p.x) * t, y: p.y + (q.y - p.y) * t }), short = Math.hypot(w.at(-1).x - w[0].x, w.at(-1).y - w[0].y) < SHORT;
    for (let j = 0; j < n; j++) { const a = on(j / n), b = on((j + 1) / n); put({ x0: Math.min(a.x, b.x), x1: Math.max(a.x, b.x), y0: Math.min(a.y, b.y), y1: Math.max(a.y, b.y) }, { wire: [a, b], short }); }
  }
  const out = new Map(), SIDES = ["below", "above", "right", "left"];
  for (const key of order) {
    const it = byKey.get(key), box = (at) => (at === "above" && k >= NAMED ? wordsBox(it, at, k) : nameBox(it, at, k)), room = (wire) => (at) => { const b = box(at); return ![...near(b), ...wide].some((v) => (v.note ? wire > 0 && hit(b, v.box) : v.wire ? wire > (v.short ? 0 : 1) && crosses(v.short ? { x0: b.x0 - 18, x1: b.x1 + 18, y0: b.y0 - HH, y1: b.y1 + HH } : b, ...v.wire) : v.key !== key && hit(b, v.box))); };
    // a name put by hand stands where it was put (every side gives its one box), before the placed ones so they keep clear
    const at = it.moved && must.has(key) ? "below" : SIDES.find(room(2)) || SIDES.find(room(1)) || SIDES.find(room(0)) || (must.has(key) ? "below" : null);
    if (!at) continue;
    const b = box(at);
    put(b, { key: "name:" + key, box: b });
    out.set(key, at);
  }
  return out;
}

export const pillW = (name) => Math.max(16, name.length * SMALL_PX * 0.602 + 4);   /* the mono letters: 0.6 of their size each */
export const HH = SMALL_PX * 0.7;                                                                        // half a label's height, with its margin

// cables: [{ id, sig, nodes: { a?: node id, b?: node id } (device ends), names: { a?: text, b?: text }, geo: () => path }]
// boxes: Map(node id -> { x0, x1, y0, y1 }) each device's icon, badge and name; those under a "note:" key are the lab's written notes: kept
// readable while the cable has another spot (owner 12-20: a port name lay on ".10"); memo: the last result's memo (or null).
// -> { plan: Map(`${id}:a|b` -> { r, side, x, y, hw }), memo }
export function planLabels(cables, boxes, memo = null, icon = 64) {
  const prevPlan = memo?.plan || new Map(), prevSig = memo?.sig || new Map(), prevBoxes = memo?.boxes || new Map();
  const same = (p, q) => !!q && p.x0 === q.x0 && p.x1 === q.x1 && p.y0 === q.y0 && p.y1 === q.y1;
  const moved = [...boxes].filter(([id, bx]) => !same(bx, prevBoxes.get(id))).map(([, bx]) => bx);
  const under = (o) => moved.some((f) => o.x + o.hw > f.x0 && o.x - o.hw < f.x1 && o.y + HH > f.y0 && o.y - HH < f.y1);
  const sig = new Map(), dirty = new Set();
  for (const c of cables) { sig.set(c.id, c.sig); if (prevSig.get(c.id) !== c.sig) for (const n of Object.values(c.nodes)) dirty.add(n); }
  const again = new Set(cables.filter((c) => Object.values(c.nodes).some((n) => dirty.has(n))
    || Object.keys(c.names).some((e) => { const p = prevPlan.get(`${c.id}:${e}`); return !p || under(p); })).map((c) => c.id));
  const plan = new Map(), taken = new Map(), notes = [], fps = [];
  for (const [k, bx] of boxes) (String(k).startsWith("note:") ? notes : fps).push(bx);
  // seen from both its ends: on a short cable a name is as near the other device
  const take = (c, o) => { for (const node of new Set([c.nodes.a, c.nodes.b])) { if (!taken.has(node)) taken.set(node, []); taken.get(node).push(o); } };
  for (const c of cables) {                                   // kept labels first: the new ones avoid them
    if (again.has(c.id)) continue;
    for (const e of Object.keys(c.names)) { const p = prevPlan.get(`${c.id}:${e}`); if (p) { plan.set(`${c.id}:${e}`, p); take(c, p); } }
  }
  const pairs = new Map(), pairOf = (c) => `${[c.nodes.a, c.nodes.b].sort()}`;        // how many cables the same two have
  for (const c of cables) pairs.set(pairOf(c), [...(pairs.get(pairOf(c)) || []), c.id]);
  // the short ones first: their names have the least choice
  const todo = cables.filter((c) => again.has(c.id) && Object.keys(c.names).length).map((c) => { const geo = c.geo(); return { c, geo, len: lengthOf(geo) }; });
  for (const { c, geo, len } of [...todo.filter((t) => t.len < SHORT), ...todo.filter((t) => t.len >= SHORT)]) {
    const named = Object.keys(c.names);
    // how far a label reaches along the direction (x, y): its width on a level cable, its height on an upright one
    const reach = (w, x, y) => Math.min(w / (Math.abs(x) || 1e-6), (2 * HH) / (Math.abs(y) || 1e-6)), o = geo.out;
    // too short for its labels end to end: both at its middle, one on each side
    const ends = named.reduce((t, e) => t + reach(pillW(c.names[e]) + 4, o.y, o.x), 0), tight = named.length === 2 && len - icon - 12 < ends;
    // several such cables between the same two: each has its two names one after the other, beside an upright cable, along a level one
    const twins = pairs.get(pairOf(c));
    if (named.length === 2 && twins.length > 1 && len - icon - 12 < ends * twins.length) {
      const mids = [pointAt(geo, "a", len / 2), pointAt(geo, "a", 0), pointAt(geo, "b", 0)], bow = (mids[0].x - (mids[1].x + mids[2].x) / 2) * o.x + (mids[0].y - (mids[1].y + mids[2].y) / 2) * o.y;
      const s = Math.abs(bow) > 1 ? Math.sign(bow) : twins.indexOf(c.id) % 2 ? -1 : 1;
      for (const e of named) {
        const hw = pillW(c.names[e]) / 2 + 2, step = reach(2 * hw, o.x, o.y), r = len / 2 - reach(2 * hw, o.y, o.x) / 2, p = pointAt(geo, e, r);
        let side = Math.abs(o.x) > 0.7 ? s * (step / 2 + 1) : Math.abs(bow) > 1 ? s * Math.max(0, (twins.length % 2 ? step : step / 2) - Math.abs(bow)) : 0;
        const at = () => ({ x: p.x + o.x * side, y: p.y + o.y * side }), over = () => [...(taken.get(c.nodes.a) || []), ...(taken.get(c.nodes.b) || [])].some((m) => Math.abs(m.x - at().x) < hw + m.hw - 4 && Math.abs(m.y - at().y) < 2 * HH - 1);
        for (let i = 0; i < 4 && over(); i++) side += s * (step + 1);
        const l = { r, side, ...at(), hw };
        take(c, l); plan.set(`${c.id}:${e}`, l);
      }
      continue;
    }
    for (const e of named) {
      const hw = pillW(c.names[e]) / 2 + 2, mine = [...(taken.get(c.nodes.a) || []), ...(taken.get(c.nodes.b) || [])];
      let r = null, side = 0;
      if (tight) { r = len / 2; side = (e === "a" ? 1 : -1) * (reach(2 * hw, o.x, o.y) / 2 - 1); }
      else {
        const free = (x, y, list) => !list.some((f) => x + hw > f.x0 && x - hw < f.x1 && y + HH > f.y0 && y - HH < f.y1)
          && !mine.some((m) => Math.abs(m.x - x) < hw + m.hw && Math.abs(m.y - y) < 2 * HH);
        const first = icon / 2 + 6, off = reach(2 * hw, o.x, o.y) / 2 + 2, all = [...fps, ...notes];
        const on = (list, most) => { for (let t = first; t <= most; t += 3) { const p = pointAt(geo, e, t); if (free(p.x, p.y, list)) return t; } return null; };
        r = on(fps, len - first);
        // a written note is there: further along its own half of the cable, else beside it; with no room there either the note is written over
        if (r !== null && notes.length && !free(pointAt(geo, e, r).x, pointAt(geo, e, r).y, all)) {
          const over = r;
          r = on(all, len / 2);
          for (let t = first; r === null && t <= len / 2; t += 3) for (const s of [-off, off]) { const p = pointAt(geo, e, t); if (r === null && free(p.x + o.x * s, p.y + o.y * s, all)) { r = t; side = s; } }
          r ??= over;
        }
        // a cable too short for its label: at its middle, the a end's label on one side and the b end's on the other
        if (r === null) { side = (e === "a" ? 1 : -1) * (reach(2 * hw, o.x, o.y) / 2 + 1); r = len / 2; }
      }
      const p = pointAt(geo, e, r);
      // beside its cable: further out while another name is there
      for (let i = 0; i < 3 && side && mine.some((m) => Math.abs(m.x - p.x - o.x * side) < hw + m.hw - 4 && Math.abs(m.y - p.y - o.y * side) < 2 * HH - 3); i++) side += Math.sign(side) * (reach(2 * hw, o.x, o.y) / 2);
      const l = { r, side, x: p.x + o.x * side, y: p.y + o.y * side, hw };
      take(c, l); plan.set(`${c.id}:${e}`, l);
    }
  }
  return { plan, memo: { plan, sig, boxes } };
}
