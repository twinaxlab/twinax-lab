// Canvas coordinates. view = {x, y, k}: a world point w is drawn at screen point w * k + (x, y).
export const MIN_ZOOM = 0.2, MAX_ZOOM = 4;

export const clampZoom = (k) => Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, k));
export const screenToWorld = (v, p) => ({ x: (p.x - v.x) / v.k, y: (p.y - v.y) / v.k });
export const worldToScreen = (v, w) => ({ x: w.x * v.k + v.x, y: w.y * v.k + v.y });
export const snap = (n, grid = 20) => Math.round(n / grid) * grid + 0;

export function zoomAt(v, factor, p) {
  const k = clampZoom(v.k * factor);
  return { k, x: p.x - (p.x - v.x) * (k / v.k), y: p.y - (p.y - v.y) * (k / v.k) };
}

// One wheel event -> what it does to the view. A pinch arrives as Ctrl + small steps and follows the fingers; a mouse wheel
// zooms by how far it is turned, about 8 % a notch (a fifth jumped 96, 115, 138: the first outside user, 12-20); two fingers on a trackpad pan. `mouse`: this burst of events began with a notch (a trackpad begins small).
export const isNotch = (e) => e.deltaMode === 1 || (!e.deltaX && Math.abs(e.deltaY) >= 50);
export function wheelView(v, e, p, mouse) {
  if (mouse && !e.shiftKey) return zoomAt(v, Math.exp(-Math.max(-240, Math.min(240, e.deltaMode === 1 ? e.deltaY * 40 : e.deltaY)) / 1500), p);
  if (e.ctrlKey || e.metaKey) return zoomAt(v, Math.exp(-Math.max(-50, Math.min(50, e.deltaY)) / 100), p);
  return { ...v, x: v.x - (e.shiftKey && !e.deltaX ? e.deltaY : e.deltaX), y: v.y - (e.shiftKey ? 0 : e.deltaY) };
}

export function fit(boxes, size, pad = 60) {
  if (!boxes.length) return { x: 0, y: 0, k: 1 };
  const x0 = Math.min(...boxes.map((b) => b.x)), y0 = Math.min(...boxes.map((b) => b.y));
  const x1 = Math.max(...boxes.map((b) => b.x + b.w)), y1 = Math.max(...boxes.map((b) => b.y + b.h));
  const k = clampZoom(Math.min((size.w - 2 * pad) / Math.max(1, x1 - x0), (size.h - 2 * pad) / Math.max(1, y1 - y0), 1.2));
  return { k, x: (size.w - (x1 - x0) * k) / 2 - x0 * k, y: (size.h - (y1 - y0) * k) / 2 - y0 * k };
}

// The room for the drawing changed (the side opened, closed or was dragged, the window was resized). The zoom is the user's: it never
// changes for it (owner 12-20: a small lab beside a big panel). A lab that was in sight whole slides into the empty room beside it, with
// the drawings (`extra`) that were in sight too; a drawing somebody had moved in close keeps its place. Either way `keep` (the box of the
// device picked) is brought back when the new edge covers it.
const inside = (b, v, s) => b.x * v.k + v.x >= 0 && b.y * v.k + v.y >= 0 && (b.x + b.w) * v.k + v.x <= s.w && (b.y + b.h) * v.k + v.y <= s.h;
const touches = (b, v, s) => (b.x + b.w) * v.k + v.x > 0 && (b.y + b.h) * v.k + v.y > 0 && b.x * v.k + v.x < s.w && b.y * v.k + v.y < s.h;
const whole = (boxes, v, s) => boxes.length > 0 && boxes.every((b) => inside(b, v, s));
export function reframe(boxes, view, was, size, keep = null, extra = []) {
  if (!whole(boxes, view, was)) return keep && touches(keep, view, was) ? bring(keep, view, size) : view;
  const all = [...boxes, ...extra.filter((b) => inside(b, view, was))];
  if (whole(all, view, size)) return view;
  const x = Math.min(...all.map((b) => b.x)), y = Math.min(...all.map((b) => b.y));
  const slid = bring({ x, y, w: Math.max(...all.map((b) => b.x + b.w)) - x, h: Math.max(...all.map((b) => b.y + b.h)) - y }, view, size);
  return keep ? bring(keep, slid, size) : slid;
}
// a box moved whole into sight, as little as it takes
export function bring(b, view, size, m = 24) {
  if (inside(b, view, size)) return view;
  const by = (lo, len, room) => (lo < m ? m - lo : lo + len > room - m ? Math.max(m - lo, room - m - lo - len) : 0);
  return { ...view, x: view.x + by(b.x * view.k + view.x, b.w * view.k, size.w), y: view.y + by(b.y * view.k + view.y, b.h * view.k, size.h) };
}
// What it starts from: the view and the room before the first change (`home`). While nobody has moved the drawing since, every further
// change starts there, so closing the side gives the drawing back as it was. It starts anew once the lab has outgrown that view (a
// device put in the room the smaller drawing left).
export function roomKeeper() {
  let room = null, home = null;
  const same = (a, b) => !!a && !!b && a.x === b.x && a.y === b.y && a.k === b.k, as = (a, b) => a.w === b.w && a.h === b.h;
  return {
    change(now, view, boxes, keep = null, extra = []) {
      const was = room; room = { ...now };
      if (!was || as(was, now)) return view;
      if (!home || !same(home.left, view) || (whole(boxes, view, was) && !whole(boxes, home.view, home.room))) home = { view: { ...view }, room: was };
      home.left = as(now, home.room) ? { ...home.view } : { ...reframe(boxes, home.view, home.room, now, keep, extra) };
      if (keep && !as(now, home.room) && touches(keep, view, was)) home.left = { ...bring(keep, home.left, now) };      // picked after the app slid it: maybe nowhere in `home`
      return same(home.left, view) ? view : { ...home.left };
    },
    moved(from, to) { if (home && same(home.left, from)) home.left = { ...to }; },      // the app moved it, not the user: still ours to give back
  };
}

// ---------------------------------------------------------------- drawings (F8)
// Resize a box rotated by `deg` around its centre, by one of its 8 handles (hx, hy in -1, 0, 1), with the pointer moved
// by (dx, dy) in world units. The edge opposite the handle stays where it is on screen; no side gets under `min`.
export function resizeBox(box, deg, hx, hy, dx, dy, min = 12) {
  const t = (deg * Math.PI) / 180, c = Math.cos(t), s = Math.sin(t);
  const lx = dx * c + dy * s, ly = -dx * s + dy * c;                       // the move in the box's own axes
  const w = hx ? Math.max(min, box.width + hx * lx) : box.width, h = hy ? Math.max(min, box.height + hy * ly) : box.height;
  const sx = (hx * (w - box.width)) / 2, sy = (hy * (h - box.height)) / 2;   // the centre moves half the growth, toward the handle
  const cx = box.left + box.width / 2 + sx * c - sy * s, cy = box.top + box.height / 2 + sx * s + sy * c;
  return { left: cx - w / 2, top: cy - h / 2, width: w, height: h };
}

// A line given by its two world points -> its box (padded so a thick stroke is not cut) and the points inside it.
export function lineBox(a, b, pad = 6) {
  const left = Math.min(a.x, b.x) - pad, top = Math.min(a.y, b.y) - pad;
  return { left, top, width: Math.abs(b.x - a.x) + 2 * pad, height: Math.abs(b.y - a.y) + 2 * pad, ax: a.x - left, ay: a.y - top, bx: b.x - left, by: b.y - top };
}

// A box from two corners of a drag; a plain click (under `click` px either way) gives the default size at that point.
export function dragBox(p, q, def = { width: 160, height: 90 }, click = 6) {
  if (Math.abs(q.x - p.x) < click && Math.abs(q.y - p.y) < click) return { left: p.x, top: p.y, ...def, clicked: true };
  return { left: Math.min(p.x, q.x), top: Math.min(p.y, q.y), width: Math.abs(q.x - p.x), height: Math.abs(q.y - p.y), clicked: false };
}

// ---------------------------------------------------------------- cables (F10)
// ---------------------------------------------------------------- cables: curved like PNETLab and CML (owner 12-02)
// docs/briefs/curved-links-PLAN.md; the model is the survey's section 7 (docs/research/2026-12-02-curved-links-survey.md).
// Own maths (the quadratic apex identity, centred offsets); nothing copied from GNS3 (GPL) or NeXt (EPL).
// Stored per cable, as before: shape ("" = the lab's default, "straight", "curved", "orthogonal") and bend (a curved
// cable's control-point offset in px along the normal of its stored a -> b direction; 0 = automatic). The lab's default
// is the style kept under the key "lab" ({shape}). Computed, never stored: cableLayout(), on a topology or position
// change (a drop), never while dragging.

export const BOW = { k: 0.2, min: 12, max: 120 };   // automatic bow: 0.2 x length of control offset, clamped
export const STEP = 40;                             // parallel curved cables of one pair: 40 px apart (control offset)
export const LANE = 12;                             // parallel straight or right-angle cables: 12 px lanes
export const FAN_DEG = 18;                          // cables leaving one device closer than this bow to opposite sides
export const ROUND = 0.35;                          // a cable this much across its group (sin of its angle) bows outward
export const CLEAR = 42;                            // a straight cable passes no nearer to the middle of another device
export const autoBow = (len) => Math.max(BOW.min, Math.min(BOW.max, BOW.k * len));

const keyOf = (e) => (e.node !== undefined ? `n:${e.node}` : `w:${e.network}`);
const rank = (e) => (e.node !== undefined ? Number(e.node) : 1e9 + Number(e.network));   // canonical: lower id first
const byId = (p, q) => String(p.l.id).localeCompare(String(q.l.id), undefined, { numeric: true });

// The shape a cable is drawn with: its own, else the lab's default ("straight" stored = straight even in a curved lab).
export function shapeOf(ls, labShape = "curved") {
  const s = ls?.shape || "";
  if (s === "straight") return "";
  return s || (labShape === "auto" ? "curved" : labShape === "curved" || labShape === "orthogonal" ? labShape : "");
}

// Can this cable carry a bend of its own: drawn curved, or one that is straight only while nobody bends it ("auto")?
export const bendable = (shape, labShape = "auto") => shape === "curved" || (!shape && (labShape === "auto" || labShape === "curved"));

// the distance from p to the segment a-b
function away(p, a, b) {
  const dx = b.x - a.x, dy = b.y - a.y, t = Math.max(0, Math.min(1, ((p.x - a.x) * dx + (p.y - a.y) * dy) / (dx * dx + dy * dy || 1)));
  return Math.hypot(p.x - a.x - t * dx, p.y - a.y - t * dy);
}

// links: the lab's cables; endOf(end) -> {x, y} at the STORED positions; styleOf(l) -> its style. A pure function of
// them (Fable round 2, item 5a): every screen, a reload and the export draw each cable on the same side; equal angles at
// a device are ordered by cable id.
// labShape "auto": a cable alone between its two ends, with no shape or bend of its own, is straight (flat); one whose straight line
// would run through a third device bows round it.
// -> Map(link id -> { f, s, m, j, lane, flat }): f = +1 when the stored a end is the canonical lower end, else -1; s = the
// automatic bow's side in the canonical frame (+1 / -1); m = its share of the automatic bow (1, less in a fan); j = its index among the pair's automatic curved cables
// (centred: ..., -1, 0, +1 or -0.5, +0.5); lane = the same for straight and right-angle cables.
// others: [{ k: "n:<id>" | "w:<id>", x, y }], every device and network on the drawing: one without a cable is bowed round too.
export function cableLayout(links = [], endOf, styleOf = () => ({}), labShape = "curved", others = null) {
  const items = [], pairs = new Map(), deg = new Map(), parent = new Map();
  const find = (k) => { while (parent.get(k) !== k) { parent.set(k, parent.get(parent.get(k))); k = parent.get(k); } return k; };
  const join = (p, q) => { for (const k of [p, q]) if (!parent.has(k)) parent.set(k, k); parent.set(find(p), find(q)); };
  for (const l of links) {
    const a = endOf(l.a), b = endOf(l.b);
    if (!a || !b) continue;
    const ls = styleOf(l) || {}, shape = shapeOf(ls, labShape), f = rank(l.a) <= rank(l.b) ? 1 : -1;
    const ka = keyOf(l.a), kb = keyOf(l.b);
    const it = { l, shape, f, lo: f > 0 ? a : b, hi: f > 0 ? b : a, loKey: f > 0 ? ka : kb, hiKey: f > 0 ? kb : ka,
                 user: shape === "curved" && !!ls.bend, auto: labShape === "auto" && !ls.shape && !ls.bend, flat: false, s: 1, m: 1, j: 0, lane: 0, pair: 1 };
    items.push(it);
    const pk = `${it.loKey}|${it.hiKey}`;
    if (!pairs.has(pk)) pairs.set(pk, []);
    pairs.get(pk).push(it);
    deg.set(ka, (deg.get(ka) || 0) + 1); deg.set(kb, (deg.get(kb) || 0) + 1);
    join(ka, kb);
  }
  // each connected group's centroid: an automatic bow bulges away from it (a ring of 4 reads as a circle)
  const sum = new Map(), seen = new Map();
  for (const it of items) for (const [k, p] of [[it.loKey, it.lo], [it.hiKey, it.hi]]) {
    if (seen.has(k)) continue;
    seen.set(k, p);
    const r = find(k), s = sum.get(r) || { x: 0, y: 0, n: 0 };
    s.x += p.x; s.y += p.y; s.n++; sum.set(r, s);
  }
  // 1. parallel cables of one pair, by shape, in cable-id order (stable across reloads)
  for (const g of pairs.values()) {
    g.sort(byId);
    for (const shape of ["curved", "", "orthogonal"]) {
      const m = g.filter((it) => it.shape === shape && !it.user);
      m.forEach((it, i) => { const j = i - (m.length - 1) / 2; it.pair = m.length; if (shape === "curved") it.j = j; else it.lane = j; });
    }
    // several between the same two, whatever their shapes: none lies on another. Curved ones evenly on both sides of the straight line;
    // beside a straight or right-angle one, which has the middle, they start one step out
    const free = g.filter((it) => !it.user), bows = free.filter((it) => it.shape === "curved"), mid = free.filter((it) => it.shape !== "curved");
    if (free.length < 2) continue;                           // one set of lanes in every lab, the rest is for the default one
    const { lo, hi } = free[0];                              // a right angle between two in line is drawn straight: one set of lanes
    if (Math.abs(hi.x - lo.x) < 6 || Math.abs(hi.y - lo.y) < 6) mid.forEach((it, i) => (it.lane = i - (mid.length - 1) / 2));
    if (labShape !== "auto") continue;
    bows.forEach((it, i) => { it.pair = free.length; it.m = 0; it.j = mid.length ? (i % 2 ? -1 : 1) * (1 + Math.floor(i / 2)) : i - (bows.length - 1) / 2; });
  }
  const spots = Array.isArray(others) ? others : [...seen].map(([k, p]) => ({ k, x: p.x, y: p.y }));
  for (const it of items) {
    if (!it.auto || it.pair > 1) continue;
    const x0 = Math.min(it.lo.x, it.hi.x) - CLEAR, x1 = Math.max(it.lo.x, it.hi.x) + CLEAR, y0 = Math.min(it.lo.y, it.hi.y) - CLEAR, y1 = Math.max(it.lo.y, it.hi.y) + CLEAR;
    it.flat = !spots.some((p) => p.x > x0 && p.x < x1 && p.y > y0 && p.y < y1 && p.k !== it.loKey && p.k !== it.hiKey && away(p, it.lo, it.hi) < CLEAR);
  }
  // 2. the automatic bow's side. A cable that runs across its group (a ring's side) bulges away from the group's
  //    centroid, so a ring reads as a circle. A cable that runs toward the centroid (a spoke) turns the way every spoke
  //    of its busier end turns, so a star reads as a pinwheel and its spokes never cross. Exactly on the chord's middle:
  //    +1.
  for (const it of items) {
    if (it.shape !== "curved") continue;
    const dx = it.hi.x - it.lo.x, dy = it.hi.y - it.lo.y, len = Math.hypot(dx, dy) || 1;
    const c = sum.get(find(it.loKey)), mx = (it.lo.x + it.hi.x) / 2 - c.x / c.n, my = (it.lo.y + it.hi.y) / 2 - c.y / c.n;
    const side = (-dy / len) * mx + (dx / len) * my, across = Math.abs(side) / (Math.hypot(mx, my) || 1);
    const spoke = (deg.get(it.hiKey) || 0) > (deg.get(it.loKey) || 0) ? -1 : 1;
    it.s = across > ROUND ? Math.sign(side) || 1 : spoke;
    if (it.auto && it.pair === 1) it.m = Math.max(1, (3 * CLEAR) / autoBow(len));     // round the device in its way
  }
  // 3. fan-out at a busy device: a run of single automatic curved cables leaving it within FAN_DEG of each other is
  //    spread like a parallel group: bows from -1 to +1 of the automatic bow in angle order (toward lower angles for
  //    the first, higher for the last), so they part from the device on and never cross. A cable already set at its
  //    other end keeps that.
  const at = new Map();
  for (const it of items) {
    if (it.shape !== "curved" || it.user || it.pair > 1 || it.auto) continue;
    for (const [k, p, q, side] of [[it.loKey, it.lo, it.hi, 1], [it.hiKey, it.hi, it.lo, -1]]) {
      if (!at.has(k)) at.set(k, []);
      at.get(k).push({ it, ang: Math.atan2(q.y - p.y, q.x - p.x), side });
    }
  }
  const set = new Set(), close = (p, q) => { let g = Math.abs(q.ang - p.ang); if (g > Math.PI) g = 2 * Math.PI - g; return (g * 180) / Math.PI < FAN_DEG; };
  for (const list of at.values()) {
    if (list.length < 2) continue;
    list.sort((p, q) => p.ang - q.ang || String(p.it.l.id).localeCompare(String(q.it.l.id), undefined, { numeric: true }));
    let start = 0, widest = -1;                              // start the walk after the widest gap: runs never wrap
    for (let i = 0; i < list.length; i++) {
      const g = (list[(i + 1) % list.length].ang - list[i].ang + 2 * Math.PI) % (2 * Math.PI);
      if (g > widest) { widest = g; start = (i + 1) % list.length; }
    }
    const order = list.map((_, i) => list[(start + i) % list.length]);
    for (let i = 0; i < order.length;) {
      let j = i;
      while (j + 1 < order.length && close(order[j], order[j + 1])) j++;
      const run = order.slice(i, j + 1), n = run.length;
      if (n > 1) run.forEach((e, r) => {
        if (set.has(e.it)) return;
        const v = -1 + (2 * r) / (n - 1);                   // local side: -1 toward lower angles, +1 toward higher
        e.it.s = (v < 0 ? -1 : 1) * e.side; e.it.m = Math.abs(v);
        set.add(e.it);
      });
      i = j + 1;
    }
  }
  return new Map(items.map((it) => [it.l.id, { f: it.f, s: it.s, m: it.m, j: it.j, lane: it.lane, flat: it.flat }]));
}

// A cable's path. shape: the drawn shape (shapeOf); bend: the user's control offset (0 = automatic); lay: its
// cableLayout entry (null: the old rule, 0.2 x length, so a caller without a layout draws as before).
// -> { d, mid (the apex for a curve: where the middle label and the bend handle go), out (unit normal toward the convex
//      side), toA, toB (the directions the ends leave in), pts (a polyline along the cable, for labels at a distance) }
export function cablePath(a, b, shape = "", bend = 0, lay = null) {
  const dx = b.x - a.x, dy = b.y - a.y, len = Math.hypot(dx, dy) || 1, nx = -dy / len, ny = dx / len;
  if (shape === "curved" && (bend || !lay?.flat)) {
    const k = bend || (lay ? lay.f * (lay.s * (lay.m ?? 1) * autoBow(len) + lay.j * STEP) : len * 0.2);
    const c = { x: (a.x + b.x) / 2 + nx * k, y: (a.y + b.y) / 2 + ny * k }, sg = k < 0 ? -1 : 1;
    return { d: `M${a.x},${a.y} Q${c.x},${c.y} ${b.x},${b.y}`, mid: { x: (a.x + 2 * c.x + b.x) / 4, y: (a.y + 2 * c.y + b.y) / 4 },
             out: { x: nx * sg, y: ny * sg }, toA: c, toB: c, q: [a, c, b] };
  }
  const sh = lay?.lane ? lay.f * lay.lane * LANE : 0;
  if (shape === "orthogonal" && Math.abs(dx) >= 6 && Math.abs(dy) >= 6) {   // within 6 px of aligned: drawn straight
    const sh = (lay?.lane || 0) * LANE;                     // along the page, not along the cable: two stored in opposite directions lay on each other
    if (Math.abs(dx) >= Math.abs(dy)) {
      const mx = (a.x + b.x) / 2 + sh;
      return { d: `M${a.x},${a.y} H${mx} V${b.y} H${b.x}`, mid: { x: mx, y: (a.y + b.y) / 2 }, out: { x: 1, y: 0 },
               toA: { x: mx, y: a.y }, toB: { x: mx, y: b.y }, pts: [a, { x: mx, y: a.y }, { x: mx, y: b.y }, b] };
    }
    const my = (a.y + b.y) / 2 + sh;
    return { d: `M${a.x},${a.y} V${my} H${b.x} V${b.y}`, mid: { x: (a.x + b.x) / 2, y: my }, out: { x: 0, y: -1 },
             toA: { x: a.x, y: my }, toB: { x: b.x, y: my }, pts: [a, { x: a.x, y: my }, { x: b.x, y: my }, b] };
  }
  const p = { x: a.x + nx * sh, y: a.y + ny * sh }, q = { x: b.x + nx * sh, y: b.y + ny * sh };
  return { d: `M${p.x},${p.y} L${q.x},${q.y}`, mid: { x: (p.x + q.x) / 2, y: (p.y + q.y) / 2 }, out: { x: ny > 0 ? -nx : nx, y: ny > 0 ? -ny : ny },
           toA: q, toB: p, pts: [p, q] };
}

// The point at arc length r from one end ("a" or "b") of a cable, and the length of the whole cable: port labels sit a
// fixed distance from their device along the curve itself, not at a fraction of the length.
const SAMPLES = 24;
export function polyOf(geo) {
  if (geo.pts) return geo.pts;
  const [a, c, b] = geo.q, out = [];
  for (let i = 0; i <= SAMPLES; i++) {
    const t = i / SAMPLES, u = 1 - t;
    out.push({ x: u * u * a.x + 2 * u * t * c.x + t * t * b.x, y: u * u * a.y + 2 * u * t * c.y + t * t * b.y });
  }
  return (geo.pts = out);
}
export function lengthOf(geo) {
  if (geo.len !== undefined) return geo.len;
  const p = polyOf(geo); let s = 0;
  for (let i = 1; i < p.length; i++) s += Math.hypot(p[i].x - p[i - 1].x, p[i].y - p[i - 1].y);
  return (geo.len = s);
}
export function pointAt(geo, end, r) {
  const p = polyOf(geo), n = p.length;
  let left = Math.max(0, r);
  for (let i = 1; i < n; i++) {
    const u = end === "a" ? p[i - 1] : p[n - i], v = end === "a" ? p[i] : p[n - 1 - i];
    const d = Math.hypot(v.x - u.x, v.y - u.y);
    if (d >= left && d > 0) return { x: u.x + ((v.x - u.x) * left) / d, y: u.y + ((v.y - u.y) * left) / d };
    left -= d;
  }
  return end === "a" ? p[n - 1] : p[0];
}

// A bend handle's drag (Fable round 2, item 3): nothing before the pointer has moved MOVE_PX on screen (a click is not
// a bend), and the apex follows the pointer by the distance moved, from where it was grabbed (it never jumps to the
// pointer). down/now: screen points; grabW/nowW: the same in world units; apex0: the apex at the press.
export const MOVE_PX = 3;
export function bendDrag(a, b, apex0, down, now, grabW, nowW, moved = false) {
  if (!moved && Math.hypot(now.x - down.x, now.y - down.y) < MOVE_PX) return null;   // once moving, every move counts
  return bendFromApex(a, b, { x: apex0.x + nowW.x - grabW.x, y: apex0.y + nowW.y - grabW.y });
}

// The bend a dragged apex handle asks for: the control point C = 2M - (A+B)/2 for an apex at M, as the signed offset
// along the stored a -> b normal; within SNAP px of the chord it is 0 (automatic again), and it stays in the range the
// server stores (-300..300).
export const SNAP = 6;
export function bendFromApex(a, b, m) {
  const dx = b.x - a.x, dy = b.y - a.y, len = Math.hypot(dx, dy) || 1, nx = -dy / len, ny = dx / len;
  const off = (m.x - (a.x + b.x) / 2) * nx + (m.y - (a.y + b.y) / 2) * ny;   // the apex's distance from the chord
  if (Math.abs(off) < SNAP) return 0;
  return Math.max(-300, Math.min(300, Math.round(2 * off)));                    // the control point is twice as far
}

// ---------------------------------------------------------------- keyboard on the canvas (D3)
// Items in reading order: top to bottom, then left to right (rows of `row` px). items: [{key, x, y}] -> keys
export function readingOrder(items, row = 40) {
  return [...items].sort((p, q) => Math.floor(p.y / row) - Math.floor(q.y / row) || p.x - q.x || (p.key < q.key ? -1 : 1)).map((i) => i.key);
}
// The next key in a cycle for a navigation key, or null for a key that is not one.
export function stepKey(order, cur, key) {
  if (!order.length) return null;
  const i = order.indexOf(cur), n = order.length;
  if (key === "Home") return order[0];
  if (key === "End") return order[n - 1];
  if (key === "ArrowRight" || key === "ArrowDown") return order[i < 0 ? 0 : (i + 1) % n];
  if (key === "ArrowLeft" || key === "ArrowUp") return order[i < 0 ? n - 1 : (i - 1 + n) % n];
  return null;
}

// ---------------------------------------------------------------- placing a new device (F8, F21)
// The first free spot for a new device near `at`, searched ring by ring on the snap grid: an added device never lands on
// top of another one (three adds in a row once stacked on one point). boxes: [{left, top}] of devices already there or
// just asked for; w, h: the room one device takes. inside(left, top): where it should be seen (a stack laid out in view, row 11:
// PC1 went under the tool bar); a free spot there first, else the nearest free one.
export function freeSpot(boxes, at, w = 120, h = 110, rings = 12, inside = null) {
  const free = (x, y) => !boxes.some((b) => Math.abs(b.left - x) < w && Math.abs(b.top - y) < h);
  const x0 = snap(at.left), y0 = snap(at.top);
  for (const clear of inside ? [(x, y) => free(x, y) && inside(x, y), free] : [free]) {
    if (clear(x0, y0)) return { left: x0, top: y0 };
    for (let r = 1; r <= rings; r++)
      for (let j = -r; j <= r; j++)
        for (const [i, k] of [[j, -r], [r, j], [-j, r], [-r, -j]]) {
          const x = snap(x0 + i * w), y = snap(y0 + k * h);
          if (clear(x, y)) return { left: x, top: y };
        }
  }
  return { left: x0, top: y0 };
}

// Devices that cover each other by more than half (row 11): Map(id of the one drawn on top -> every id of its pile, top first).
// nodes: in drawing order, the last on top.
export function stacksOf(nodes, w = 96, h = 64) {
  const out = new Map(), seen = new Set(), cells = new Map(), key = (x, y) => `${Math.floor(x / w)},${Math.floor(y / h)}`;
  const at = nodes.map((n) => ({ id: Number(n.id), x: Number(n.left), y: Number(n.top) }));
  at.forEach((n, i) => { n.i = i; const k = key(n.x, n.y); if (!cells.has(k)) cells.set(k, []); cells.get(k).push(n); });
  const over = (a, b) => (w - Math.abs(a.x - b.x)) * (h - Math.abs(a.y - b.y)) > (w * h) / 2 && Math.abs(a.x - b.x) < w && Math.abs(a.y - b.y) < h;
  for (const n of [...at].reverse()) {
    if (seen.has(n.id)) continue;
    const pile = [];
    for (let dx = -1; dx <= 1; dx++) for (let dy = -1; dy <= 1; dy++)
      for (const m of cells.get(key(n.x + dx * w, n.y + dy * h)) || []) if (m !== n && !seen.has(m.id) && over(n, m)) pile.push(m);
    if (!pile.length) continue;
    const ids = [n, ...pile.sort((a, b) => b.i - a.i)].map((m) => m.id);
    ids.forEach((id) => seen.add(id)); out.set(n.id, ids);
  }
  return out;
}
