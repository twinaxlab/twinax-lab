<script>
  import { outside } from "./lib/outside.js";
  import { iconUrl, packIconUrl, iconFallback, modelKind } from "./lib/devicons.js";
  import { count } from "./lib/format.js";
  import { glyphOf, netGlyph, netWord, BOX, CORNER } from "./lib/glyphs.js";
  import { NODE_W, ICON, NET, TILE, ART, NET_ART, PANEL, SMALL_PX, LINE, TILE_EDGES, ART_EDGES, grown } from "./lib/sizes.js";
  // The topology canvas: an SVG world (nodes, networks, links, drawings) with pan, zoom, selection, drag, the cable tool and
  // the drawing tools. It owns no lab data: it draws what it is given and reports what the user does through callbacks.
  import { screenToWorld, worldToScreen, zoomAt, wheelView, isNotch, snap, fit, freeSpot, stacksOf, resizeBox, lineBox, dragBox, readingOrder, stepKey,
           cableLayout, cablePath, shapeOf, polyOf, pointAt, lengthOf, bendDrag, roomKeeper, bring } from "./lib/geometry.js";
  import { get } from "./lib/api.js";
  import { decode, sanitize, readItem, writeItem, noteBoxes, backOf, pageBack, inkOn, shapeGeom, FONTS, DASHES, ABOVE, MIN_SIZE } from "./lib/texts.js";
  import { category, linkLook, flowOf, flowSpeed, streaks, STREAK, STREAK_LEN, PIECES } from "./lib/symbols.js";
  import { HH, wordsTake, planLabels, pillW, namesPlaced, nameBox, wordsBox, nameSpot, whoSpot, plate, deviceItem, netItem, NAMED, textWidth } from "./lib/labels.js";
  import { cablePathOf, bootRing, stillness, upOf, nextPulse, heldStill } from "./lib/effects.js";
  import { symbolsSvg, PANELS } from "./lib/symbolDefs.js";
  import { styleFor } from "./lib/linkstyles.js";
  import { deviceState, whyNot, underName, LABEL } from "./lib/devstate.js";
  import { onMount, untrack, tick } from "svelte";

  let {
    lab, links = [], running = new Set(), busy = new Set(), selection = [],
    linkMode = false, dark = false, drawMode = null, showLabels = true, showGrid = true, snapOn = true, styles = {},
    symbolStyle = "icons", packs = {}, models = null, fx = {}, rtLinks = {}, traffic = {}, boots = {}, ports = {}, mem = {}, news = new Set(), marks = {}, booting = new Set(), failed = new Set(), failWhy = {}, unavailable = {}, states = {}, doing = {},
    remotePos = {}, onSelect = () => {}, onPick = () => {}, onMove = () => {}, onLink = () => {}, onOpen = () => {}, onDrop = () => {}, onMenu = () => {},
    onDraw = () => {}, onTextChange = () => {}, onNameMove = null,   // onNameMove("n" | "w", id, "x,y"): a device's or a network's name dragged by hand
    labShape = "auto", onBend = () => {},   // the lab's default path shape (curved cables, owner 12-02); a bend handle's drop (bend 0 = automatic)
    view = $bindable({ x: 0, y: 0, k: 1 }), stillForm = null,   // stillForm: dev bench only (dev/canvas-fx-bench.py forms), overrides STILL
  } = $props();

  const NO = (NET - NET_ART) / 2;                             // a network's picture, around the middle of its stored square
  const RING_R = ART / 2 + 8, RING = 2 * Math.PI * RING_R;   // effect 3: the start-progress ring around a booting device
  let svg = $state(null);
  let size = $state({ w: 800, h: 600 });
  let drag = null;                       // {kind: "items"|"pan"|"band"|"draw"|"resize"|"lineend"|"linkclick", ...}
  let dragPos = $state({});              // "t:1" -> {left, top} while a drawing is dragged
  // The moving layer (owner 12-04): the devices and networks of a group drag, and the cables between them, are drawn in one
  // layer moved by ONE transform per frame; nothing inside it is computed again while it moves. Only the cables that cross
  // from the group to the rest follow their moving end. The set is fixed when the drag starts (each item changes layer
  // once, at the start and at the drop), the shift is the only thing that changes per frame.
  let mvKeys = $state.raw(null);         // Set of "n:1" / "w:2" in the moving layer, or null
  let mvD = $state({ dx: 0, dy: 0 });
  const keyOf = (end) => (end.node !== undefined ? `n:${end.node}` : `w:${end.network}`);
  const moves = (end) => !!mvKeys && mvKeys.has(keyOf(end));
  let dragging = $state(false);          // items are being moved (a drawing hides its handles meanwhile)
  // Still while moving (owner 12-02): while anything here moves, no effect is drawn, computed or ticking; back 150 ms after
  // the last movement. One state, on the root (data-moving); every effect below is behind !moving.
  let moving = $state(false);
  // How each animated effect is still while moving, measured (lead 12-02; reports/effects-2026-12-02/still-forms.json,
  // 120 devices, 3 interleaved repeats): "remove" = not rendered, "freeze" = kept in place, paused by the root's one rule.
  // Traffic dashes and the up/down pulse: removed (lower p99 in both browsers; many short paths are cheaper gone).
  // Start rings: frozen (Firefox p99 48 vs 76 ms, settle 58 vs 99: adding and removing rings costs a full repaint).
  const STILL = { traffic: "remove", pulse: "remove", boot: "freeze" };
  // Effects 5-7 (port marks, memory arcs, console news) are static: like the path fade, they stay drawn while moving.
  // So does who else is at a device (owner 12-26): it was removed while moving, just when one asks who moves it.
  const gone = (k) => moving && ({ ...STILL, ...(stillForm || {}) })[k] === "remove";
  $effect(() => { if (Object.keys(remotePos || {}).length) untrack(() => stir()); });   // another user's live drag moves things too
  const still = stillness((m) => (moving = m), { held: () => heldStill(drag, remotePos) });
  const stir = () => still.stir();
  let band = $state(null);               // rubber band in screen px
  let draft = $state(null);              // the drawing being drawn: {kind, a, b} in world units
  let reshaped = $state(null);           // {id, it}: a drawing being resized, drawn from here until the drop is stored
  let portMenu = $state(null);           // the one port picker of the cable tool: {x, y, node, nodeName, ports}
  let linkFrom = $state(null);           // the first end: {node, iface, iface_name} or {network}
  let mouse = $state(null);              // world position of the pointer while drawing a cable
  let active = $state(null);             // the keyboard's item on the canvas (D3), by its selection key
  let activeAt = 0;
  let spaceDown = false;
  let fitted = false;
  let defs = $state(null);
  onMount(() => { if (defs) defs.innerHTML = symbolsSvg(); return () => { drag = null; still.stop(); }; });
  // ?diag (owner 12-04, one look in the owner's own Firefox): while a group is dragged, each painted frame records the
  // longest gap between frames and how far any cable's device end drifts from its device in the page itself. Drift 0 with
  // long gaps = the browser's painting is the bottleneck; drift above 0 = a logic bug. Shown after the drop; nothing is sent.
  const diagOn = typeof location !== "undefined" && new URLSearchParams(location.search).has("diag");
  let diag = $state(null);
  onMount(() => {
    if (!diagOn) return;
    let raf = 0, last = 0, acc = null;
    const offsets = () => {
      const out = {};
      for (const g of svg?.querySelectorAll("g.link") || []) {
        const name = ((g.getAttribute("aria-label") || "").match(/^Cable (\S+) to/) || [])[1];
        const n = name && [...svg.querySelectorAll("[data-node]")].find((x) => x.getAttribute("aria-label")?.startsWith(name + ","));
        // in screen space: a device in the moving layer has its shift on the layer, not on its own transform
        const w = g.querySelector("path.wire"), wm = w?.getScreenCTM?.(), nm = n?.getScreenCTM?.();
        if (w && wm && nm) {
          const p = w.getPointAtLength(0);
          out[name] = [wm.a * p.x + wm.c * p.y + wm.e - nm.e, wm.b * p.x + wm.d * p.y + wm.f - nm.f];
        }
      }
      return out;
    };
    const tick = (now) => {
      const on = drag?.kind === "items" && drag.moved;
      if (on) {
        if (!acc) acc = { frames: 0, gap: 0, drift: 0, first: offsets() };
        else {
          acc.gap = Math.max(acc.gap, now - last);
          for (const [k, [x, y]] of Object.entries(offsets())) {
            const f = acc.first[k]; if (f) acc.drift = Math.max(acc.drift, Math.abs(x - f[0]), Math.abs(y - f[1]));
          }
        }
        acc.frames++;
      } else if (acc) {
        diag = { frames: acc.frames, gap: Math.round(acc.gap), drift: Math.round(acc.drift * 10) / 10 };
        acc = null;
      }
      last = now;
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  });
  // the traffic counters as last seen while the canvas was still: a poll answer that lands mid-drag does not make every
  // cable compute again (review 5)
  let trafficSeen = $state.raw({});
  $effect(() => { const t = traffic; if (!moving) trafficSeen = t; });
  // both ends run: the cable can carry; else it is drawn off
  const carries = (l) => [l.a, l.b].every((e) => e.node === undefined || running.has(Number(e.node)));
  function lookOf(l) {
    const rt = rtLinks[`${l.a.node}:${l.a.iface}`] || (l.b.node !== undefined ? rtLinks[`${l.b.node}:${l.b.iface}`] : null);
    const f = flowOf(l, trafficSeen);                 // effect 1: the real counters, the busier way
    return { ...linkLook(rt, f.pps, fx), flow: fx.traffic && !gone("traffic") ? flowSpeed(f.pps) : null, back: f.back };
  }

  const nodes = $derived(Object.values(lab?.nodes || {}).sort((a, b) => (Number(a.z) || 0) - (Number(b.z) || 0)));
  // drawings: read once per change of their data; the ones this code cannot read exactly are drawn as they are (it = null)
  const parsed = new Map();
  const texts = $derived(Object.values(lab?.texts || {}).map((t) => {
    let p = parsed.get(t.data);
    if (!p) { p = { d: decode(t.data), it: readItem(t.data) }; parsed.set(t.data, p); if (parsed.size > 500) parsed.delete(parsed.keys().next().value); }
    return { ...t, ...p };
  }).sort((a, b) => (a.it?.z ?? 1000) - (b.it?.z ?? 1000)));
  const below = $derived(texts.filter((t) => (t.it?.z ?? 0) < ABOVE));
  const above = $derived(texts.filter((t) => (t.it?.z ?? 0) >= ABOVE));
  const sn = (v) => (snapOn ? snap(v) : Math.round(v));
  const styleOf = (l) => styleFor(styles, l);              // by the cable's own identity (lib/linkstyles.js)
  const DASH = { dashed: "8 5", dotted: "2 5", dashdot: "10 4 2 4" };
  const nets = $derived(Object.values(lab?.networks || {}).filter((n) => Number(n.visibility) !== 0));
  const sel = $derived(new Set(selection));
  // effect 4: one selected cable shows its layer-2 path (its network and everything on it); the rest steps back
  const path = $derived(selection.length === 1 && selection[0].startsWith("l:") ? cablePathOf(selection[0].slice(2), links) : null);
  // effect 2: a cable that goes down or comes back up widens once and shows a shape at its middle for 2 s
  let pulses = $state({});                                  // link id -> { up, at }
  const wasDown = new Map();
  $effect(() => {
    if (moving) return;                                       // a change made while moving shows once it is still
    const on = fx.linkstate !== false, seen = new Set();
    for (const l of links) {                                  // the cable's runtime row only (not every traffic poll)
      const rt = rtLinks[`${l.a.node}:${l.a.iface}`] || (l.b.node !== undefined ? rtLinks[`${l.b.node}:${l.b.iface}`] : null);
      seen.add(l.id);
      const { keep, pulse } = nextPulse(wasDown.get(l.id), upOf(rt));   // unknown (device not running) is no change
      if (keep === undefined) wasDown.delete(l.id); else wasDown.set(l.id, keep);
      if (on && pulse) untrack(() => { pulses = { ...pulses, [l.id]: { up: pulse === "up", at: Date.now() } }; });
    }
    for (const k of [...wasDown.keys()]) if (!seen.has(k)) wasDown.delete(k);
  });
  $effect(() => {
    if (!Object.keys(pulses).length) return;
    const t = setTimeout(() => { const now = Date.now(); pulses = Object.fromEntries(Object.entries(pulses).filter(([, p]) => now - p.at < 2000)); }, 2050);
    return () => clearTimeout(t);
  });
  // effect 1: every streak on the document's clock (startTime 0), set once after the flows change: their phase never
  // hops when a poll redraws a cable, (review 3; no per-poll style writes)
  $effect(() => {
    traffic; rtLinks; path; fx.traffic;
    if (moving || !svg) return;
    // the keyframes name is scoped by the compiler (svelte-<hash>-flow)
    tick().then(() => { for (const a of svg?.getAnimations?.({ subtree: true }) || []) if (/(^|-)flow$/.test(a.animationName) && a.startTime !== 0) a.startTime = 0; });
  });
  // effect 3: the ring's clock, once a second, only while a device boots and nothing is being dragged
  let clock = $state(Date.now());
  $effect(() => {
    if (!fx.boot || !booting.size || moving) return;
    clock = Date.now();                                       // the fraction of now, not of before a long pan (review 4)
    const t = setInterval(() => (clock = Date.now()), 1000);
    return () => clearInterval(t);
  });
  // the one drawing whose handles are shown: exactly one selected, and one this code can rewrite
  const handled = $derived(selection.length === 1 && selection[0].startsWith("t:") ? texts.find((t) => `t:${t.id}` === selection[0] && t.it) : null);

  function pos(kind, e) {
    if (kind === "t") { const d = dragPos[`t:${e.id}`]; return d ? d : { left: e.d.left, top: e.d.top }; }
    if (mvKeys?.has(`${kind}:${e.id}`)) return { left: e.left, top: e.top };      // its layer carries the shift
    const d = dragPos[`${kind}:${e.id}`] || remotePos[`${kind}:${e.id}`];     // this user's drag, then another user's
    return d ? d : { left: e.left, top: e.top };
  }
  function center(kind, e) {
    const p = pos(kind, e);
    return kind === "n" ? { x: p.left + NODE_W / 2, y: p.top + ICON / 2 } : { x: p.left + NET / 2, y: p.top + NET / 2 };
  }
  // `inLayer`: drawn inside the moving layer (the layer adds the shift); otherwise an end in the layer is shifted here
  function endPoint(end, inLayer = false) {
    const c = end.node !== undefined ? ((n) => (n ? center("n", n) : null))(lab.nodes[String(end.node)])
                                     : ((w) => (w ? center("w", w) : null))(lab.networks[String(end.network)]);
    if (!c || inLayer || !moves(end)) return c;
    return { x: c.x + mvD.dx, y: c.y + mvD.dy };
  }
  // The one similarity (turn, uniform scale, shift) that carries a cable's resting ends a0, b0 onto a, b: z -> s z + t, with
  // s = (b - a) / (b0 - a0). As an SVG matrix: a moved cable keeps its shape, drawn by a transform alone.
  function rigidMatrix(a0, b0, a, b) {
    const ux = b0.x - a0.x, uy = b0.y - a0.y, vx = b.x - a.x, vy = b.y - a.y, d = ux * ux + uy * uy || 1;
    const sr = (vx * ux + vy * uy) / d, si = (vy * ux - vx * uy) / d;
    return `matrix(${sr} ${si} ${-si} ${sr} ${a.x - (sr * a0.x - si * a0.y)} ${a.y - (si * a0.x + sr * a0.y)})`;
  }
  // what the moving layer holds; everything else is drawn where it is, as before
  const linksIn = $derived(mvKeys ? links.filter((l) => moves(l.a) && moves(l.b)) : []);
  const linksOut = $derived(mvKeys ? links.filter((l) => !(moves(l.a) && moves(l.b))) : links);
  const netsIn = $derived(mvKeys ? nets.filter((w) => mvKeys.has(`w:${w.id}`)) : []);
  const netsOut = $derived(mvKeys ? nets.filter((w) => !mvKeys.has(`w:${w.id}`)) : nets);
  const nodesIn = $derived(mvKeys ? nodes.filter((n) => mvKeys.has(`n:${n.id}`)) : []);
  const nodesOut = $derived(mvKeys ? nodes.filter((n) => !mvKeys.has(`n:${n.id}`)) : nodes);
  function ifName(end) {
    return lab.nodes[String(end.node)]?.interfaces?.[String(end.iface)]?.name ?? "";
  }
  // Curved cables (owner 12-02): the layout (parallel index, bow side, fan-out) from the STORED positions, so it is
  // computed on a change or a drop and never while dragging; a drag only re-draws the moved devices' cables with it.
  const storedEnd = (end) => {
    if (end.node !== undefined) { const n = lab.nodes[String(end.node)]; return n ? { x: n.left + NODE_W / 2, y: n.top + ICON / 2 } : null; }
    const w = lab.networks[String(end.network)]; return w ? { x: w.left + NET / 2, y: w.top + NET / 2 } : null;
  };
  const spots = $derived([...nodes.map((n) => ({ k: `n:${n.id}`, ...storedEnd({ node: n.id }) })), ...nets.map((w) => ({ k: `w:${w.id}`, ...storedEnd({ network: w.id }) }))]);
  const lays = $derived(cableLayout(links, storedEnd, styleOf, labShape, spots));   // a pure function: every screen and the export agree
  let bendLive = $state(null);                              // { id, bend } while the apex handle is dragged
  // dragged back to no bend: shown as it will be without one
  const unbent = $derived(bendLive && !bendLive.bend ? bendLive.id : null);
  const laysFree = $derived(unbent == null ? null : cableLayout(links, storedEnd, (l) => (l.id === unbent ? { ...styleOf(l), bend: 0 } : styleOf(l)), labShape, spots));
  const shapeFor = (l) => shapeOf(styleOf(l), labShape);
  // how it looks: a cable alone between its two ends is drawn straight until it is bent
  const drawnAs = (l) => { const s = shapeFor(l); return (s === "curved" && !styleOf(l).bend && lays.get(l.id)?.flat ? "" : s) || "straight"; };
  function geoOf(l, a, b) {
    const ls = styleOf(l), bend = bendLive?.id === l.id ? bendLive.bend : ls.bend || 0;
    return cablePath(a, b, shapeOf(ls, labShape), bend, (laysFree || lays).get(l.id));
  }
  // Port labels (lib/labels.js): planned from the stored positions, again only where something changed
  let labelMemo = null;
  const pillPlan = $derived.by(() => {
    const boxes = new Map();
    for (const it of items) {
      boxes.set(it.key, it.tile);
      const at = roomy.get(it.key);
      if (at) boxes.set("name:" + it.key, wordsBox(it, at, nk, near && it.key.startsWith("n:") ? underName(stateOf(it.key.slice(2))) : ""));      // with the line under it ("Failed: ..."), there or not: nothing moves when it comes
    }
    for (const n of nodes) {                                  // the state mark: no port name over it
      const [x, y] = cornerOf(edgesOf(n), glyph(n)).split(" ").map(Number);
      boxes.set(`mark:${n.id}`, { x0: n.left + x - 6, x1: n.left + x + 6, y0: n.top + y - 6, y1: n.top + y + 6 });
    }
    texts.forEach((t, i) => { const b = wordsTake(t); if (b) boxes.set(`note:${i}`, { x0: b[0], x1: b[0] + b[2], y0: b[1], y1: b[1] + b[3] }); });      // where its words are, not its whole box
    const cables = [];
    for (const l of links) {
      const a = storedEnd(l.a), b = storedEnd(l.b);
      if (!a || !b) continue;
      const ly = lays.get(l.id) || {}, st = styleOf(l), shape = shapeFor(l), bend = st.bend || 0;
      const nodes = {}, names = {};
      for (const e of ["a", "b"]) if (l[e].node !== undefined) { nodes[e] = Number(l[e].node); const nm = ifName(l[e]); if (nm) names[e] = nm; }
      cables.push({ id: l.id, nodes, names, geo: () => cablePath(a, b, shape, bend, lays.get(l.id)),
        sig: `${a.x},${a.y},${b.x},${b.y},${shape},${bend},${ly.f},${ly.s},${ly.m},${ly.j},${ly.lane},${ly.flat},${names.a ?? ""},${names.b ?? ""}` });
    }
    const r = planLabels(cables, boxes, untrack(() => labelMemo), ART);
    labelMemo = r.memo;
    return r.plan;
  });
  function pill(l, geo, end, name) {
    const pl = pillPlan.get(`${l.id}:${end}`) || { r: ART / 2 + 20, side: 0 }, p = pointAt(geo, end, pl.r);
    return { x: p.x + geo.out.x * pl.side, y: p.y + geo.out.y * pl.side, w: pillW(name), name };
  }
  // the twinax drawing of a device, in the theme's colours; null: a picture (a pack, an uploaded icon, 3D, a front panel)
  // (with front panels: what has none, a cloud or a phone)
  const glyph = (n) => { const g = symbolStyle === "icons" || symbolStyle === "panel" ? glyphOf(n.icon || n.template) : null; return symbolStyle === "panel" && PANELS[g] ? null : g; };
  // the front panel of a device: its drawing's kind, else (a picture of its own) its category's
  const panelOf = (n) => { const g = glyphOf(n.icon || n.template), c = category(n); return PANELS[g] ? g : c === "host" ? "client" : c; };
  // Level of detail (row 17): port names from 70 %, every device's name from 50 %. A name goes where it has room and no cable runs,
  // under, over or beside its device (never under 11 px on screen, lib/labels.js namesPlaced); under 50 % the device pointed at or
  // selected and its neighbours first, and the drawing says how many found none.
  const near = $derived(view.k >= 0.7), named = $derived(view.k >= 0.5);
  let hovered = $state(null);
  const around = $derived.by(() => {
    if (named) return null;
    const of = new Set([hovered, ...selection].filter((k) => k && /^[nw]:/.test(k))), out = new Set(of);
    for (const l of links) { const a = keyOf(l.a), b = keyOf(l.b); if (of.has(a)) out.add(b); if (of.has(b)) out.add(a); }
    return out;
  });
  // the edges of what is drawn for the device, and where its state mark sits: on the drawing's own corner
  const edgesOf = (n) => (symbolStyle === "panel" && !glyph(n) ? grown(PANELS[panelOf(n)]) : glyph(n) ? TILE_EDGES : ART_EDGES);
  const cornerOf = (b, gl) => (gl ? `${b.x0 + (CORNER[gl][0] * TILE) / BOX} ${b.y0 + (CORNER[gl][1] * TILE) / BOX}` : symbolStyle === "panel" || symbolStyle === "affinity" ? `${(b.mark ?? b.x1) - 1} ${b.y0 + 1}` : `${b.x1 - 7} ${b.y0 + 9}`);
  const nk = $derived(Math.min(view.k, NAMED));                          // the names' own zoom: the same from NAMED up, so nothing moves there
  const fullNets = $derived(symbolStyle === "affinity" || (symbolStyle === "real3d" && !!models));
  const items = $derived([...nodes.map((n) => deviceItem(n, edgesOf(n))), ...nets.map((w) => netItem(w, w.left, w.top, fullNets))]);
  const wires = $derived(links.flatMap((l) => { const a = storedEnd(l.a), b = storedEnd(l.b); return a && b ? [polyOf(cablePath(a, b, shapeFor(l), styleOf(l).bend || 0, lays.get(l.id)))] : []; }));
  const roomy = $derived(namesPlaced(items, nk, named ? items.map((i) => i.key) : [...around], wires, noteBoxes(texts)));
  // the names on the drawing, for the marks of the other people to keep clear of; nothing while nobody else does anything
  // where each is drawn now, a drag's shift included
  const drawnAt = (key, p) => (mvKeys?.has(key) ? { left: p.left + mvD.dx, top: p.top + mvD.dy } : p);
  const named4who = $derived(Object.keys(marks).length ? [...nodes.map((n) => ["n", n]), ...nets.map((w) => ["w", w])].flatMap(([kind, e], i) => {
    const it = items[i];
    if (!roomy.get(it.key)) return [];
    const b = wordsBox(it, it.moved ? "below" : roomy.get(it.key), nk), p = drawnAt(it.key, pos(kind, e)), dx = p.left - e.left, dy = p.top - e.top;
    return [{ key: it.key, x0: b.x0 + dx, x1: b.x1 + dx, y0: b.y0 + dy, y1: b.y1 + dy }];
  }) : []);
  const hiddenNames = $derived(nodes.length + nets.length - roomy.size);
  // the selected ring keeps 2.5 px on screen when zoomed out (0.9 px at 36 %: R77 could not be told selected); set on that item
  // alone, so a zoom step restyles nothing else
  const ringW = (key) => (view.k >= 1 ? "" : sel.has(key) ? `stroke-width:${2.5 / view.k}` : hovered === key ? `stroke-width:${1.5 / view.k}` : "");
  // a name is never smaller than 11 px on screen
  const nameSize = $derived(view.k < NAMED ? `font-size:${11 / view.k}px` : "");
  // Devices on one spot (row 11): the one on top says how many there are; a click on the mark lays them out, one step for Ctrl+Z
  const stacks = $derived(mvKeys ? new Map() : stacksOf(nodes));
  function spread(ids) {
    const from = ids.map((id) => lab.nodes[String(id)]), placed = nodes.filter((n) => !ids.slice(1).includes(Number(n.id))).map((n) => ({ left: n.left, top: n.top }));
    // in sight, the whole device inside
    const a = screenToWorld(view, { x: 16, y: 16 }), b = screenToWorld(view, { x: size.w - 16, y: size.h - 16 });
    const inside = (x, y) => x >= a.x && y >= a.y && x + NODE_W <= b.x && y + ICON + 30 <= b.y;
    const to = from.slice(1).map((n) => { const p = freeSpot(placed, n, 120, 110, 12, inside); placed.push(p); return { kind: "node", id: n.id, ...p }; });
    onMove(to, true, from.slice(1).map((n) => ({ kind: "n", id: n.id, left: n.left, top: n.top })));
  }
  const icon = (n) => (symbolStyle.startsWith("pack:") ? packIconUrl(symbolStyle, packs, n.icon || n.template) : iconUrl(n.icon || n.template));
  // one state per device for the badge, the halo and the inspector (lib/devstate.js, F16)
  const stateOf = (id) => deviceState({ states, busy, doing, running, booting, failed, failWhy, unavailable }, id);

  // keep the selection-independent first view: fit the lab once when it first arrives
  $effect(() => {
    if (!fitted && lab && svg) {
      fitted = true;
      const boxes = fitBoxes();
      if (boxes.length) view = fit(boxes, size);
    }
  });
  const boxOf = (n) => ({ x: Number(n.left), y: Number(n.top), w: NODE_W, h: ICON + 30 });
  const boxesOf = () => [...nodes.map(boxOf), ...nets.map((w) => ({ x: w.left, y: w.top, w: NET, h: NET + 24 }))];
  // what Fit shows: the names too, where they stand (one beside its device reaches far past it), and the notes and shapes
  const fitBoxes = () => [...boxesOf(), ...drawn(), ...items.map((it) => { const b = nameBox(it, roomy.get(it.key) || "below", NAMED); return { x: b.x0, y: b.y0, w: b.x1 - b.x0, h: b.y1 - b.y0 }; })];
  // Its room changed: what was in sight stays in sight (lib/geometry.js roomKeeper). Never under a drag: that waits for its end (up).
  const rooms = roomKeeper();
  const drawn = () => texts.map((t) => t.it || t.d).map((it) => ({ x: it.left, y: it.top, w: it.width, h: it.height }));
  function newRoom() {
    if (size.w < 60 || size.h < 60 || drag) return;                          // hidden, or held
    const one = selection.length === 1 && selection[0].startsWith("n:") ? lab?.nodes?.[selection[0].slice(2)] : null;
    const next = rooms.change({ w: size.w, h: size.h }, view, fitted ? boxesOf() : [], one ? boxOf(one) : null, drawn());
    if (next !== view) view = next;
  }
  $effect(() => { size.w; size.h; untrack(newRoom); });

  // remote delete: a dragged item that disappears ends the drag
  $effect(() => {
    if (drag?.kind === "items" && drag.items.some((it) => !({ n: lab.nodes, w: lab.networks, t: lab.texts || {} }[it.kind])[String(it.id)])) {
      drag = null; dragPos = {}; dragging = false; mvKeys = null; mvD = { dx: 0, dy: 0 };
      onMove([], false, []);                              // the others stop drawing it where it was being dragged
    }
  });

  // a device's name dragged by hand (owner 12-24): it follows the pointer, and on release is kept where it was let go (the
  // device's name_at); a press without a move picks the device, as a press on its name always did. A locked device's too:
  // the lock holds the device's place, not its name's
  let nameDrag = $state(null);
  function nameDown(e, it, at) {
    if (e.button !== 0 || linkMode || drawMode || !onNameMove) return;
    // a name of a selected group, or Shift/Ctrl on a name: the item's own press (moves the group, adds or drops it), as before
    if (e.shiftKey || e.ctrlKey || e.metaKey || (sel.has(it.key) && selection.length > 1)) return;
    e.stopPropagation();
    active = it.key;
    const w = textWidth(it.name || "") / nk, mid = at.x + (at.a === "start" ? w / 2 : at.a === "end" ? -w / 2 : 0);
    const from = { x: Math.round(mid - it.cx), y: Math.round(at.y - it.base) };
    nameDrag = { key: it.key, sx: e.clientX, sy: e.clientY, from, now: from, moved: false };
  }
  function nameMove(e) {
    if (!nameDrag) return;
    const dx = e.clientX - nameDrag.sx, dy = e.clientY - nameDrag.sy;
    if (!nameDrag.moved && Math.hypot(dx, dy) < 3) return;
    nameDrag = { ...nameDrag, moved: true, now: { x: Math.round(nameDrag.from.x + dx / view.k), y: Math.round(nameDrag.from.y + dy / view.k) } };
  }
  function nameUp() {
    const d = nameDrag;
    if (!d) return;
    nameDrag = null;
    if (!d.moved) { onSelect([d.key]); if (d.key[0] === "n") onPick(d.key); }   // a click: as on the device (its details)
    else if (Math.abs(d.now.x) <= 9999 && Math.abs(d.now.y) <= 9999) onNameMove(d.key[0], Number(d.key.slice(2)), `${d.now.x},${d.now.y}`);
  }

  function local(e) {
    const r = svg.getBoundingClientRect();
    return { x: e.clientX - r.left, y: e.clientY - r.top };
  }

  function itemDown(e, kind, item) {
    if (e.button !== 0) return;
    e.stopPropagation();
    if (drawMode) { startDraw(e); return; }
    const key = `${kind}:${item.id}`;
    active = key;
    if (linkMode) { drag = { kind: "linkclick", key, kind2: kind, item, start: local(e) }; return; }
    let keys = selection;
    if (e.shiftKey || e.ctrlKey || e.metaKey) keys = sel.has(key) ? selection.filter((k) => k !== key) : [...selection, key];
    else if (!sel.has(key)) keys = [key];
    onSelect(keys);
    const items = keys.filter((k) => k[0] === "n" || k[0] === "w" || k[0] === "t").map((k) => {
      const [kd, id] = k.split(":");
      if (kd === "t") { const t = texts.find((x) => x.id === Number(id)); return t ? { kind: "t", id: Number(id), left: t.d.left, top: t.d.top } : null; }
      const src = kd === "n" ? lab.nodes[id] : lab.networks[id];
      if (!src || (kd === "n" && src.locked === "1")) return null;            // locked devices stay where they are
      return { kind: kd, id: Number(id), left: src.left, top: src.top };
    }).filter(Boolean);
    // the pointer is captured only once the drag really moves (below): captured at the press, the click and double-click
    // went to the canvas and a double-click never opened a console or edited a text (Fable's design audit, 2026-11-30)
    drag = { kind: "items", items, start: local(e), moved: false, frame: 0, pointer: e.pointerId, pick: kind === "n" && !(e.shiftKey || e.ctrlKey || e.metaKey) ? key : null };
  }

  // the apex handle: one selected cable drawn curved
  const bendable = $derived(selection.length === 1 && selection[0].startsWith("l:") && !linkMode && !drawMode
    ? (() => { const l = links.find((x) => `l:${x.id}` === selection[0]); return l && shapeFor(l) === "curved" ? l : null; })() : null);
  function bendDown(e, l) {
    if (e.button !== 0) return;
    e.stopPropagation();
    const a = endPoint(l.a), b = endPoint(l.b), p = local(e);
    // the apex where it is grabbed, and the pointer: a drag moves it by the distance moved (no jump to the pointer)
    // captured only once it really moves (as a device drag): captured at the press, the double-click went to the canvas
    drag = { kind: "bend", l, from: styleOf(l).bend || 0, moved: false, start: p, grab: screenToWorld(view, p), apex: a && b ? geoOf(l, a, b).mid : null, pointer: e.pointerId };
  }

  function bgDown(e) {
    if (e.button !== 0 && e.button !== 1) return;
    portMenu = null;
    const p = local(e);
    if (drawMode && e.button === 0 && !spaceDown) { startDraw(e); return; }
    if (e.button === 1 || spaceDown) drag = { kind: "pan", start: p, view: { ...view }, moved: false };
    else drag = { kind: "band", start: p, add: e.shiftKey || e.ctrlKey };
    svg.setPointerCapture?.(e.pointerId);
  }

  // ---------------------------------------------------------------- drawing tools (F8): press, drag, release
  function startDraw(e) {
    const w = screenToWorld(view, local(e));
    drag = { kind: "draw", a: w };
    draft = { kind: drawMode, a: w, b: w };
    svg.setPointerCapture?.(e.pointerId);
  }
  function endDraw(e) {
    const a = drag.a, b = screenToWorld(view, local(e)), kind = draft?.kind;
    draft = null;
    if (!kind) return;
    if (kind === "line") {
      const far = Math.hypot(b.x - a.x, b.y - a.y) >= 6;
      onDraw(kind, lineBox(a, far ? b : { x: a.x + 160, y: a.y }));          // a click: a 160 px line from that point
    } else onDraw(kind, dragBox(a, b, kind === "text" ? { width: 200, height: 40 } : { width: 160, height: 90 }));
  }

  // ---------------------------------------------------------------- resize handles (F8)
  const HANDLES = [[-1, -1], [0, -1], [1, -1], [1, 0], [1, 1], [0, 1], [-1, 1], [-1, 0]];
  const CURSOR = { "-1,-1": "nwse", "1,1": "nwse", "1,-1": "nesw", "-1,1": "nesw", "0,-1": "ns", "0,1": "ns", "-1,0": "ew", "1,0": "ew" };
  const backs = $derived.by(() => { const all = texts.map((t) => t.it).filter(Boolean); return new Map(texts.map((t) => [t.id, t.it ? backOf(t.it, all, dark) : pageBack(t.d, all, dark)])); });      // what is behind a note's words
  // Firefox draws nothing that grows out of a foreignObject's box after its first drawing (new words, a font that comes late), until the box changes
  function redrawn(el, _words) {
    const again = () => { const h = Math.floor(Number(el.getAttribute("height"))); el.setAttribute("height", Number(el.getAttribute("height")) > h ? h : h + 0.01); };
    document.fonts?.addEventListener("loadingdone", again);
    return { update: again, destroy: () => document.fonts?.removeEventListener("loadingdone", again) };
  }
  const shown = (t) => (reshaped?.id === t.id ? reshaped.it : t.it);
  function handleDown(e, t, hx, hy) {
    if (e.button !== 0) return;
    e.stopPropagation();
    drag = { kind: "resize", id: t.id, it: t.it, hx, hy, start: screenToWorld(view, local(e)) };
    svg.setPointerCapture?.(e.pointerId);
  }
  // a line's end in world units (a rotated line too: its points turn around the box's centre)
  function lineEnd(it, which) {
    const lx = which === "a" ? it.ax : it.bx, ly = which === "a" ? it.ay : it.by;
    const t = ((it.rotation || 0) * Math.PI) / 180, cx = it.width / 2, cy = it.height / 2;
    return { x: it.left + cx + (lx - cx) * Math.cos(t) - (ly - cy) * Math.sin(t), y: it.top + cy + (lx - cx) * Math.sin(t) + (ly - cy) * Math.cos(t) };
  }
  function endDown(e, t, which) {
    if (e.button !== 0) return;
    e.stopPropagation();
    drag = { kind: "lineend", id: t.id, it: t.it, which, other: lineEnd(t.it, which === "a" ? "b" : "a") };
    svg.setPointerCapture?.(e.pointerId);
  }
  function reshape(e) {
    const w = screenToWorld(view, local(e));
    if (drag.kind === "resize") {
      const b = resizeBox(drag.it, drag.it.rotation || 0, drag.hx, drag.hy, w.x - drag.start.x, w.y - drag.start.y, MIN_SIZE);
      const k = { x: b.width / drag.it.width, y: b.height / drag.it.height };
      reshaped = { id: drag.id, it: { ...drag.it, ...b, bare: false } };      // it has a size now: its words wrap in it
      if (drag.it.kind === "line") reshaped.it = { ...reshaped.it, ax: drag.it.ax * k.x, ay: drag.it.ay * k.y, bx: drag.it.bx * k.x, by: drag.it.by * k.y };
    } else {
      const p = snapOn ? { x: snap(w.x, 10), y: snap(w.y, 10) } : w;
      const box = drag.which === "a" ? lineBox(p, drag.other) : lineBox(drag.other, p);
      reshaped = { id: drag.id, it: { ...drag.it, ...box, rotation: 0 } };
    }
  }
  function endReshape() {
    const r = reshaped;
    reshaped = null;
    if (!r) return;
    const old = lab.texts?.[String(r.id)];
    if (old) onTextChange(r.id, writeItem(r.id, r.it), old);              // one step for Ctrl+Z; the others see it
  }

  // where the held items are now, for the others
  function tellDrag() {
    drag.sent = performance.now();
    const live = itemsAt(mvD.dx, mvD.dy, false).filter((it) => it.kind !== "text");       // texts are sent once, on drop
    if (live.length) onMove(live, false, drag.items.filter((it) => it.kind !== "t"));
  }
  function itemsAt(dx, dy, snapIt) {
    return drag.items.map((it) => {
      let left = it.left + dx, top = it.top + dy;
      if (snapIt) { left = snap(left); top = snap(top); }
      return { kind: { n: "node", w: "network", t: "text" }[it.kind], id: it.id, left: Math.round(left), top: Math.round(top) };
    });
  }

  function move(e) {
    const p = local(e);
    if (linkFrom) mouse = screenToWorld(view, p);
    if (!drag) return;
    drag.last = p;                                       // where a lost pointer capture ends the gesture
    if (drag.kind === "pan") {
      drag.moved = drag.moved || Math.hypot(p.x - drag.start.x, p.y - drag.start.y) > 3;
      if (drag.moved) stir();
      view = { ...drag.view, x: drag.view.x + p.x - drag.start.x, y: drag.view.y + p.y - drag.start.y };
    } else if (drag.kind === "band") {
      stir();
      band = { x: Math.min(p.x, drag.start.x), y: Math.min(p.y, drag.start.y), w: Math.abs(p.x - drag.start.x), h: Math.abs(p.y - drag.start.y) };
    } else if (drag.kind === "draw") {
      draft = { ...draft, b: screenToWorld(view, p) };
    } else if (drag.kind === "resize" || drag.kind === "lineend") {
      stir();
      reshape(e);
    } else if (drag.kind === "bend") {
      const a = endPoint(drag.l.a), b = endPoint(drag.l.b);
      if (!a || !b || !drag.apex) return;
      const bend = bendDrag(a, b, drag.apex, drag.start, p, drag.grab, screenToWorld(view, p), drag.moved);
      if (bend === null) return;                              // under 3 px: a click, not a bend
      if (!drag.moved) svg.setPointerCapture?.(drag.pointer);
      drag.moved = true;
      stir();
      bendLive = { id: drag.l.id, bend };
    } else if (drag.kind === "items") {
      const dx = (p.x - drag.start.x) / view.k, dy = (p.y - drag.start.y) / view.k;
      if (!drag.moved && Math.hypot(dx, dy) < 3 / view.k) return;
      if (!drag.moved) {
        const k = new Set(drag.items.filter((it) => it.kind !== "t").map((it) => `${it.kind}:${it.id}`));
        if (k.size) mvKeys = k;                                 // the moving layer, fixed for this drag
        // held still, it is told again: the others take a drag they hear nothing of for 2 s as ended
        const d = drag, again = setInterval(() => { if (drag !== d) clearInterval(again); else if (performance.now() - (d.sent || 0) >= 900) tellDrag(); }, 500);
      }
      drag.moved = true;
      dragging = true;
      stir();
      svg.setPointerCapture?.(drag.pointer);
      mvD = { dx, dy };                                         // one shift per frame for the whole group
      // drawings keep their own key each (only the dragged ones' keys change; replacing the whole object re-ran every
      // device and cable each frame: 36 ms a step with 100 devices, 47 with 120; ui_bench.py)
      for (const it of drag.items) if (it.kind === "t") dragPos[`t:${it.id}`] = { left: it.left + dx, top: it.top + dy };
      // other viewers get the live position 10 times a second, not every frame (each one came back as a whole-lab update)
      if (!drag.frame && performance.now() - (drag.sent || 0) >= 100) {
        drag.frame = requestAnimationFrame(() => {
          if (!drag || drag.kind !== "items") return;
          drag.frame = 0;
          tellDrag();
        });
      }
    }
  }

  // only the canvas's own capture ending ends a gesture (review 5: a child's implicit touch capture moving to the canvas
  // bubbles here too); it ends at the last position seen, not the event's
  function lost(e) { if (e.target === svg && drag) up(e, drag.last); }
  function up(e, at = null) {
    if (!drag) return;
    const d = drag, p = at || local(e);
    drag = null;
    queueMicrotask(newRoom);                                  // the room changed while it was held
    if (d.kind === "items") {
      if (d.frame) cancelAnimationFrame(d.frame);
      if (d.moved) {
        const dx = (p.x - d.start.x) / view.k, dy = (p.y - d.start.y) / view.k;
        const final = d.items.map((it) => ({ kind: { n: "node", w: "network", t: "text" }[it.kind], id: it.id, left: sn(it.left + dx), top: sn(it.top + dy) }));
        onMove(final, true, d.items);
      } else if (d.pick) onPick(d.pick);                        // a plain click on a device: its details (App waits for a second one)
      dragPos = {}; dragging = false; mvKeys = null; mvD = { dx: 0, dy: 0 };
    } else if (d.kind === "bend") {
      const live = bendLive;
      bendLive = null;
      if (d.moved && live && live.bend !== d.from) onBend(d.l, live.bend);   // one step for Ctrl+Z
    } else if (d.kind === "draw") {
      drag = d; endDraw(e); drag = null;
    } else if (d.kind === "resize" || d.kind === "lineend") {
      endReshape();
    } else if (d.kind === "band" && band) {
      const a = screenToWorld(view, { x: band.x, y: band.y }), b = screenToWorld(view, { x: band.x + band.w, y: band.y + band.h });
      const inside = (x, y) => x >= a.x && x <= b.x && y >= a.y && y <= b.y;
      const hit = [...nodes.filter((n) => inside(n.left + NODE_W / 2, n.top + ICON / 2)).map((n) => `n:${n.id}`),
                   ...nets.filter((w) => inside(w.left + NET / 2, w.top + NET / 2)).map((w) => `w:${w.id}`),
                   ...texts.filter((t) => inside(t.d.left + t.d.width / 2, t.d.top + t.d.height / 2)).map((t) => `t:${t.id}`)];
      onSelect(d.add ? [...new Set([...selection, ...hit])] : hit);
      band = null;
    } else if (d.kind === "band") {
      if (!d.add) onSelect([]);
    } else if (d.kind === "pan" && !d.moved) {
      onSelect([]);
    } else if (d.kind === "linkclick") {
      linkClick(d.kind2, d.item, p);
    }
  }

  // ---------------------------------------------------------------- the cable tool (F7: the one way to cable, one picker)
  let asking = 0;
  async function linkClick(kind, item, p) {
    if (kind === "w") {
      if (linkFrom?.node !== undefined) { onLink(linkFrom, { network: item.id }); linkFrom = null; portMenu = null; mouse = null; }
      else if (!linkFrom) linkFrom = { network: item.id, name: item.name };   // network first: then the device's port
      return;
    }
    if (kind !== "n") return;
    let names = {}, serial = {}, failed = "";
    const mine = ++asking;
    // the Ethernet ports, and the serial ones (brief L6f): a serial port is cabled only to another serial port
    try { [names, serial] = await Promise.all([get(`/lab/ifaces?node=${item.id}`), get(`/lab/serials?node=${item.id}`)]); } catch (e) { failed = e.message; }
    if (mine !== asking || !linkMode) return;               // the tool was put down, or another device clicked, meanwhile
    const used = item.interfaces || {};
    const ports = [...Object.entries(names).map(([id, name]) => ({ id: Number(id), name, used: !!used[id] })),
      ...Object.entries(serial).filter(([id]) => !(id in names)).map(([id, name]) => ({ id: Number(id), name, serial: true,
        used: !!used[id] && (Number(used[id].network_id) > 0 || Number(used[id].remote_id) > 0) }))];
    portMenu = { x: Math.min(p.x + 8, size.w - 200), y: Math.min(p.y + 8, size.h - 120), node: item.id, nodeName: item.name, ports, failed };
  }

  function pickPort(port) {
    const end = { node: portMenu.node, iface: port.id, iface_name: port.name, ...(port.serial ? { serial: true } : {}) };
    portMenu = null;
    if (!linkFrom) { linkFrom = end; mouse = null; }
    else if (linkFrom.network !== undefined) { onLink(end, { network: linkFrom.network }); linkFrom = null; mouse = null; }
    else { onLink(linkFrom, end); linkFrom = null; mouse = null; }
  }

  $effect(() => { if (!linkMode) { linkFrom = null; portMenu = null; mouse = null; } });
  $effect(() => { if (!drawMode) draft = null; });

  let wheelAt = -1e9, wheelMouse = false;
  function wheel(e) {
    e.preventDefault();
    stir();
    if (e.timeStamp - wheelAt > 250) wheelMouse = isNotch(e);   // one device per burst: a fast swipe never turns into a zoom half-way
    wheelAt = e.timeStamp;
    view = wheelView(view, e, local(e), wheelMouse);
  }

  // ---------------------------------------------------------------- keyboard (D3): one Tab stop, arrows move, Enter selects
  // The canvas is one Tab stop. Arrows, Home and End move the keyboard's item in reading order; Enter or Space selects it
  // (the same path as a click); the Menu key or Shift+F10 opens its menu. No key moves or changes anything.
  function placesOf() {
    const out = [];
    for (const n of nodes) out.push({ key: `n:${n.id}`, x: n.left + NODE_W / 2, y: n.top + ICON / 2 });
    for (const w of nets) out.push({ key: `w:${w.id}`, x: w.left + NET / 2, y: w.top + NET / 2 });
    for (const t of texts) out.push({ key: `t:${t.id}`, x: t.d.left + t.d.width / 2, y: t.d.top + t.d.height / 2 });
    for (const l of links) { const a = endPoint(l.a), b = endPoint(l.b); if (a && b) out.push({ key: `l:${l.id}`, x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }); }
    return out;
  }
  const idOf = (key) => `cv-${String(key).replace(/[^\w-]/g, "_")}`;
  function targetOf(key) {
    const [k, ...rest] = key.split(":"), id = rest.join(":");
    if (k === "n") return lab.nodes[id] ? ["node", lab.nodes[id]] : null;
    if (k === "w") return lab.networks[id] ? ["network", lab.networks[id]] : null;
    if (k === "t") return lab.texts?.[id] ? ["text", lab.texts[id]] : null;
    const l = links.find((x) => x.id === id);
    return l ? ["link", l] : null;
  }
  function bringIntoView(key) {
    const p = placesOf().find((x) => x.key === key);
    if (!p) return;
    const s = worldToScreen(view, p), m = 60;
    if (s.x < m || s.y < m || s.x > size.w - m || s.y > size.h - m) view = { ...view, x: view.x + size.w / 2 - s.x, y: view.y + size.h / 2 - s.y };
  }
  function keydown(e) {
    if (e.target !== svg || e.altKey || e.ctrlKey || e.metaKey) return;
    const order = ["ArrowRight", "ArrowLeft", "ArrowUp", "ArrowDown", "Home", "End"].includes(e.key) ? readingOrder(placesOf()) : null;
    if (order) {
      e.preventDefault();
      active = stepKey(order, active, e.key);
      activeAt = order.indexOf(active);
      if (active) bringIntoView(active);
    } else if ((e.key === "Enter" || e.key === " ") && active) {
      e.preventDefault();
      onSelect([active]);
      if (active.startsWith("n:")) onPick(active);           // as a click: the side opens on its details
    } else if ((e.key === "ContextMenu" || (e.key === "F10" && e.shiftKey)) && active) {
      e.preventDefault();
      const t = targetOf(active), el = document.getElementById(idOf(active));
      if (!t || !el) return;
      const r = el.getBoundingClientRect();                // a key has no pointer: the menu opens at the item
      if (!sel.has(active)) onSelect([active]);
      onMenu(t[0], t[1], { currentTarget: el, clientX: r.x + r.width / 2, clientY: r.y + r.height / 2, preventDefault() {}, stopPropagation() {} });
    }
  }
  // the keyboard's item is deleted (here or by another user): the stop moves to its neighbour, or to the canvas itself
  $effect(() => {
    if (!active || !lab) return;
    if (targetOf(active)) return;
    const order = readingOrder(placesOf());
    active = order.length ? order[Math.min(activeAt, order.length - 1)] : null;
  });

  export function fitAll() {
    view = fit(fitBoxes(), size);
  }
  // a device found by the search: brought to the middle when it is not in sight, the zoom kept where it can be read (row 79)
  export function reveal(id) {
    const n = lab.nodes?.[String(id)];
    if (!n) return;
    const x = (Number(n.left) + NODE_W / 2) * view.k + view.x, y = (Number(n.top) + ICON / 2) * view.k + view.y;
    if (view.k < 0.7) view = { k: 1, x: size.w / 2 - Number(n.left) - NODE_W / 2, y: size.h / 2 - Number(n.top) - ICON / 2 };   // too far out to read it
    else if (x < 40 || y < 40 || x > size.w - 40 || y > size.h - 60) view = { ...view, x: view.x + size.w / 2 - x, y: view.y + size.h / 2 - y };
  }
  // a device picked at the drawing's edge, half of it out of sight: the drawing moves only as far as it takes to see it whole
  export function keepInSight(id) {
    const n = lab?.nodes?.[String(id)];
    if (!n || drag) return;
    const to = bring(boxOf(n), view, size);
    rooms.moved(view, to); view = to;
  }
  export function zoomTo(k) { stir(); view = zoomAt(view, k / view.k, { x: size.w / 2, y: size.h / 2 }); }
  export function center_() { return screenToWorld(view, { x: size.w / 2, y: size.h / 2 }); }
  export function toWorld(clientX, clientY) {
    const r = svg.getBoundingClientRect();
    return screenToWorld(view, { x: clientX - r.left, y: clientY - r.top });
  }
  // Escape during a draw or a resize drops it (the app's own Escape then leaves the tool)
  export function cancel() {
    if (drag && (drag.kind === "draw" || drag.kind === "resize" || drag.kind === "lineend")) { drag = null; draft = null; reshaped = null; return true; }
    return false;
  }

  // the frame around the drawing is for the keyboard only: never after a click (Duet, row 9)
  let viaKeys = $state(false), pressed = false;
  const gridSize = $derived(20 * view.k);
  const hs = $derived(7 / view.k);                       // a handle is 7 px on screen at any zoom
  const DRAW_HINT = { text: "Text: click where it goes, or drag its box", rect: "Box: drag to draw it", ellipse: "Ellipse: drag to draw it", line: "Line: drag from one end to the other" };
</script>

<!-- a press on an item is not captured until it moves, so it may be released anywhere: the gesture ends there too (the item followed the mouse afterwards) -->
<svelte:window onpointermove={nameMove} onpointerup={(e) => { pressed = false; nameUp(); up(e); }} onpointercancel={(e) => { nameDrag = null; up(e); }} />

{#snippet portMark(st, x, y, name)}
  <!-- effect 5: a cross where the cable is pulled; a port that carries, or whose device is stopped, needs no mark: the device says it -->
  <g class="port {st}" data-port={st} transform="translate({x} {y})"><title>{name || "Port"}: cable pulled at this end</title>
    <circle class="mark-hit" r="7"></circle><path d="M-3.6,-3.6 L3.6,3.6 M3.6,-3.6 L-3.6,3.6"></path></g>
{/snippet}

{#snippet cable(l, inLayer)}
  {@const a = endPoint(l.a, inLayer)}
  {@const b = endPoint(l.b, inLayer)}
  {#if a && b}
    {@const ls = styleOf(l)}
    {@const lk = lookOf(l)}
    {@const geo = geoOf(l, a, b)}
    <!-- a cable crossing from a drag's moving layer to the rest: its resting shape moved by ONE transform each frame (rigid),
         never a new path. Firefox applies a transform at once but paints a changed path later, at its own pace: the cable
         was seen a few frames behind its device (owner 12-04 screencast). Its exact shape comes back at the drop. -->
    {@const rigid = !inLayer && !!mvKeys && moves(l.a) !== moves(l.b)}
    {@const g0 = rigid ? geoOf(l, endPoint(l.a, true), endPoint(l.b, true)) : null}
    <!-- svelte-ignore a11y_interactive_supports_focus -->
    <g class="link {lk.state}" class:off={!carries(l)} class:serial={l.serial} class:sel={sel.has(`l:${l.id}`)} class:dim={path && !path.links.has(String(l.id))} class:onpath={path?.links.has(String(l.id))} class:kf={active === `l:${l.id}`} data-link={l.id} id={idOf(`l:${l.id}`)} role="button"
       aria-label="Cable {lab.nodes[String(l.a.node)]?.name || ''} to {l.b.node !== undefined ? lab.nodes[String(l.b.node)]?.name || '' : lab.networks[String(l.b.network)]?.name || ''}"
       onpointerdown={(e) => { if (e.button !== 0 || linkMode) return; if (drawMode) { e.stopPropagation(); startDraw(e); return; } e.stopPropagation(); active = `l:${l.id}`; onSelect([`l:${l.id}`]); }}
       oncontextmenu={(e) => { e.preventDefault(); e.stopPropagation(); onSelect([`l:${l.id}`]); onMenu("link", l, e); }}>
      {#if rigid}
        <g transform={rigidMatrix(endPoint(l.a, true), endPoint(l.b, true), a, b)}>
          <path class="hitline" d={g0.d} vector-effect="non-scaling-stroke"></path>
          <path class="wire" d={g0.d} data-shape={drawnAs(l)} vector-effect="non-scaling-stroke"
                style="{ls.color ? `--lc:${ls.color};` : ''}{ls.width ? `--lw:${ls.width};` : ''}{DASH[ls.dash] ? `stroke-dasharray:${DASH[ls.dash]};` : ''}{ls.dash === 'dotted' ? 'stroke-linecap:round;' : ''}"></path>
        </g>
      {:else}
      <path class="hitline" d={geo.d}></path>
      <path class="wire" d={geo.d} data-shape={drawnAs(l)}
            style="{ls.color ? `--lc:${ls.color};` : ''}{ls.width ? `--lw:${ls.width};` : ''}{DASH[ls.dash] ? `stroke-dasharray:${DASH[ls.dash]};` : ''}{ls.dash === 'dotted' ? 'stroke-linecap:round;' : ''}"></path>
      {/if}
      {#if lk.flow && !gone("traffic") && !(path && !path.links.has(String(l.id)))}   <!-- a cable stepped back by a path selection does not move -->
        <!-- effect 1: streaks, the busier way, faster with more traffic; none while something is dragged; a chevron when motion is reduced -->
        {@const st = streaks(lengthOf(geo), lk.flow, ART / 2)}
        {@const parts = polyOf(geo).length > 2 ? PIECES : [{ d: STREAK, lag: 0 }]}
        {#each st?.at || [] as at (at)}{#each parts as p (p.lag)}<path class="flow" class:back={lk.back} d={p.d} style="{p.o ? `fill:var(--flow);fill-opacity:${p.o};` : ''}offset-path:path('{geo.d}');--from:{st.from}px;--to:{st.to}px;--tail:{st.tail};animation-duration:{st.dur}s;animation-delay:{at + (p.lag * st.tail) / st.speed}s"></path>{/each}{/each}
        <path class="flow-still" d="M-4,-4 L1,0 L-4,4" transform="translate({geo.mid.x} {geo.mid.y}) rotate({(Math.atan2(b.y - a.y, b.x - a.x) * 180) / Math.PI + (lk.back ? 180 : 0)})"></path>
      {/if}
      {#if lk.state === "suspended"}
        <g class="spark" transform="translate({geo.mid.x} {geo.mid.y})"><circle r="11" class="cut"></circle><path d="M-6,-7 L1,-1 L-3,1 L5,8" class="bolt"></path></g>
      {/if}
      {#if lk.capturing}
        <g class="rec" transform="translate({geo.mid.x} {geo.mid.y})"><circle r="9"></circle><circle class="in" r="4"></circle></g>
      {/if}
      {#if lk.badge}<text class="badge" x={geo.mid.x} y={geo.mid.y - (lk.capturing ? 13 : 6)}>{lk.badge}{#if lk.why}<title>{lk.why}</title>{/if}</text>{/if}
      {#if pulses[l.id] && !gone("pulse")}   <!-- after the spark and the recording mark: the up/down shape is on top (review 3) -->
        {@const pu = pulses[l.id]}
        {#key pu.at}<path class="pulse" class:dn={!pu.up} d={geo.d}></path>
          <g class="mark" class:dn={!pu.up} transform="translate({geo.mid.x} {geo.mid.y})"><circle r="8"></circle>{#if pu.up}<path d="M-3.5,1.5 L0,-2 L3.5,1.5"></path>{:else}<path d="M-3.5,0 L3.5,0"></path>{/if}</g>{/key}
      {/if}
      <!-- the middle label at the apex, on the curve's outer side -->
      {#if ls.label}{@const off = lk.badge || lk.capturing || lk.state === "suspended" ? 26 : 12}<text class="clabel" data-label x={geo.mid.x + geo.out.x * off} y={geo.mid.y + geo.out.y * off + 4 + (geo.out.y > 0.5 ? 6 : geo.out.y < -0.5 ? -2 : 0)}
                          style:text-anchor={geo.out.x > 0.5 ? "start" : geo.out.x < -0.5 ? "end" : "middle"}
                          style={ls.color ? `fill:${ls.color}` : ""}>{ls.label}</text>{/if}
    </g>
  {/if}
{/snippet}

<!-- a name, and the words under it, each on a plate in the drawing's own colour (owner 12-20: no cable is read through a name) -->
{#snippet label(item, state = "", words = "", why = "")}
  {#if roomy.get(item.key)}
    {@const it = nameDrag?.key === item.key && nameDrag.moved ? { ...item, moved: nameDrag.now } : item}
    {@const side = it.moved ? "below" : roomy.get(it.key)}
    {@const at = nameSpot(it, side, nk)}
    {@const y = words && side === "above" ? at.y - LINE : at.y}
    <rect class="plate" {...plate(it.name, { ...at, y }, 11 / nk)} rx="3"></rect>
    <text x={at.x} {y} class="name" class:grab={!!onNameMove} class:quiet={state === "stopped"} style="text-anchor:{at.a};{nameSize}"
      data-name={it.key} onpointerdown={(e) => nameDown(e, it, at)}>{it.name}</text>
    {#if words}<rect class="plate" {...plate(words, { ...at, y: y + LINE }, SMALL_PX)} rx="3"></rect>
      <text x={at.x} y={y + LINE} class="sub {state}" style="text-anchor:{at.a}">{#if why}<title>{why}</title>{/if}{words}</text>{/if}
  {/if}
{/snippet}

<!-- effect 8 and the others' selections: one frame in their colour, and who it is, never on a name -->
{#snippet who(item, p, words = "")}
  {@const m = marks[item.key]}
  {#if m}
    {@const t = item.tile}
    {@const own = nameDrag?.key === item.key && nameDrag.moved ? { ...item, moved: nameDrag.now } : item}
    {@const q = drawnAt(item.key, p)}
    {@const at = whoSpot(own, roomy.get(item.key), nk, m.text, words, named4who.filter((b) => b.key !== item.key).map((b) => ({ x0: b.x0 - q.left, x1: b.x1 - q.left, y0: b.y0 - q.top, y1: b.y1 - q.top })))}
    <g class="other" data-who={m.users.join(",")} data-changed-by={m.what ? m.users[0] : null}>
      <rect x={t.x0 - 3} y={t.y0 - 3} width={t.x1 - t.x0 + 6} height={t.y1 - t.y0 + 6} rx="9" style="stroke:{m.color}"></rect>
      <rect class="plate" {...plate(m.text, at, at.size)} rx="3"></rect>
      <text class="other-n" x={at.x} y={at.y} style="text-anchor:{at.a};font-size:{at.size}px;fill:{m.color}">{m.text}</text></g>
  {/if}
{/snippet}

{#snippet net(w)}
  {@const p = pos("w", w)}
  <!-- svelte-ignore a11y_interactive_supports_focus -->
  <g class="net" class:sel={sel.has(`w:${w.id}`)} class:dim={path && !path.nets.has(String(w.id))} class:kf={active === `w:${w.id}`} class:from={linkFrom?.network === w.id} data-network={w.id} id={idOf(`w:${w.id}`)} transform="translate({p.left} {p.top})"
     onpointerdown={(e) => itemDown(e, "w", w)} onpointerenter={() => (hovered = `w:${w.id}`)} onpointerleave={() => (hovered = null)} role="button" aria-label="{w.name}, {netWord(w)}"
     oncontextmenu={(e) => { e.preventDefault(); e.stopPropagation(); onSelect([`w:${w.id}`]); onMenu("network", w, e); }}>
    <rect class="hit" x="-8" y="-8" width={NET + 16} height={NET + 32} rx="10"></rect>
    {@render label(netItem(w, 0, 0, fullNets))}
    {#if symbolStyle === "real3d" && models}<image href={netGlyph(w) === "cloud" ? models.cloud : models.hub} x={NO} y={NO} width={NET_ART} height={NET_ART}></image>
    {:else if symbolStyle === "affinity"}<image class="blueprint" href="/images/icons/twinax-affinity-square-blue-{netGlyph(w)}.svg" x={NO} y={NO} width={NET_ART} height={NET_ART}></image>
    {:else}<use class="segg" href="#g-{netGlyph(w)}" x={NO} y={NO} width={NET_ART} height={NET_ART}></use>{/if}
    <rect class="ringsel" x={NO - 3} y={NO - 3} width={NET_ART + 6} height={NET_ART + 6} rx="9" style={ringW(`w:${w.id}`)}></rect>
    {@render who(netItem(w, 0, 0, fullNets), p)}
  </g>
{/snippet}

{#snippet tile(n)}
  {@const p = pos("n", n)}
  {@const st = stateOf(n.id)}
  {@const s = st.name}
  {@const gl = glyph(n)}
  {@const bx = edgesOf(n)}
  <!-- svelte-ignore a11y_interactive_supports_focus -->
  <g class="node" class:sel={sel.has(`n:${n.id}`)} class:dim={path && !path.nodes.has(String(n.id))} class:kf={active === `n:${n.id}`} class:from={linkFrom?.node === n.id} data-node={n.id} id={idOf(`n:${n.id}`)}
     transform="translate({p.left} {p.top})" role="button" aria-label="{n.name}, device, {LABEL[s]}{fx.news !== false && news.has(Number(n.id)) ? ", new console output" : ""}{fx.memwall !== false && mem[n.id] ? `, memory ${Math.round(mem[n.id].f * 100)} % of its limit` : ""}"
     onpointerdown={(e) => itemDown(e, "n", n)} onpointerenter={() => (hovered = `n:${n.id}`)} onpointerleave={() => (hovered = null)} ondblclick={() => onOpen(n)}
     oncontextmenu={(e) => { e.preventDefault(); e.stopPropagation(); if (!sel.has(`n:${n.id}`)) onSelect([`n:${n.id}`]); onMenu("node", n, e); }}>
    <rect class="hit" x="-6" y="-6" width={NODE_W + 12} height={ICON + 38} rx="10"></rect>
    {#if fx.boot && !gone("boot") && booting.has(Number(n.id))}
      {@const ring = bootRing(boots[n.id], clock)}
      <!-- effect 3: filled against the last measured boot time; while none is known the turning mark at the corner says it -->
      {#if ring.known}<circle class="ring-t" cx={NODE_W / 2} cy={ICON / 2} r={RING_R}></circle><circle class="ring" cx={NODE_W / 2} cy={ICON / 2} r={RING_R} stroke-dasharray="{RING * ring.f} {RING}"></circle>{/if}
    {/if}
    <!-- before the device: the plate never lies on the frame of a selected one -->
    {@render label(deviceItem(n, bx, 0, 0), s, near ? underName(st) : "", whyNot(st))}
    {#if gl}<g class="dev {s}"><use href="#g-{gl}" x={(NODE_W - TILE) / 2} y={(ICON - TILE) / 2} width={TILE} height={TILE}></use></g>
    {:else}<g class="art {s}">
      {#if symbolStyle === "real3d" && models}<image href={models[modelKind(n, category(n))] || models.router} x={(NODE_W - ART) / 2 - 6} y={(ICON - ART) / 2 - 8} width={ART + 12} height={ART + 12}></image>
      {:else if symbolStyle !== "panel"}<image class:blueprint={!icon(n).includes("/uploaded/")} href={icon(n)} onerror={(e) => iconFallback(e, n.icon || n.template)} x={(NODE_W - ART) / 2} y={(ICON - ART) / 2} width={ART} height={ART}></image>
      {:else}<use href="#sym-panel-{panelOf(n)}" x={(NODE_W * (1 - PANEL)) / 2} y={(ICON * (1 - PANEL)) / 2} width={NODE_W * PANEL} height={ICON * PANEL}></use>{/if}
    </g>{/if}
    <rect class="ringsel" x={bx.x0 - 5} y={bx.y0 - 5} width={bx.x1 - bx.x0 + 10} height={bx.y1 - bx.y0 + 10} rx="11" style={ringW(`n:${n.id}`)}></rect>
    {#if fx.memwall !== false && mem[n.id]}
      {@const m = mem[n.id]}
      {@const R = ART / 2 + 5}
      <!-- effect 6: the device's memory against its own wall, an arc over the tile from 85 % (warn) to 100 % -->
      <g class="memw {m.level}" data-memwall={m.level}><title>{n.name}: working set {m.used} of {m.wall} MB, its memory limit{m.level === "crit" ? ". It is about to slow down or be stopped." : ""}</title>
        <path class="memw-t" d="M{NODE_W / 2 - R},{ICON / 2} A{R},{R} 0 0 1 {NODE_W / 2 + R},{ICON / 2}"></path>
        <path class="memw-v" d="M{NODE_W / 2 - R},{ICON / 2} A{R},{R} 0 0 1 {NODE_W / 2 + R},{ICON / 2}" stroke-dasharray="{Math.PI * R * Math.max(0.12, (m.f - 0.85) / 0.15)} {Math.PI * R}"></path>
        <text class="memw-n" x={NODE_W / 2} y={-R + ICON / 2 - 6}>{#if m.level === "crit"}! {/if}{Math.round(m.f * 100)} %</text></g>
    {/if}
    {#if fx.news !== false && news.has(Number(n.id))}
      <!-- effect 7: the console printed something this viewer has not seen; opening it clears the mark -->
      <!-- pointer only: the device's own label says it to a screen reader, and its console is one step away in the side -->
      <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
      <g class="news" data-news transform="translate({bx.x0 + 3} {bx.y0 + 3})" aria-hidden="true"
         onpointerdown={(e) => e.stopPropagation()} onclick={(e) => { e.stopPropagation(); onOpen(n); }}>
        <title>{n.name}: new console output. Open the console</title>
        <rect class="mark-hit" x="-12" y="-12" width="24" height="24"></rect>
        <rect x="-7" y="-6" width="14" height="12" rx="2.5"></rect><path d="M-4,-2 L-1.5,0 L-4,2 M0,2.5 H3.5"></path></g>
    {/if}
    {@render who(deviceItem(n, bx, 0, 0), p, near ? underName(st) : "")}
    {#if n.locked === "1"}
      <g class="lock" data-locked transform="translate({(NODE_W + TILE) / 2 + 2} {ICON - 20})"><title>Position locked</title>
        <rect x="-1" y="5" width="12" height="9" rx="2"></rect><path d="M2,5 V3 a3,3 0 0 1 6,0 V5"></path></g>
    {/if}
    <!-- how it stands, one small mark at the corner of every picture set: a dot runs, a hollow one is stopped, a turning ring is on
         its way, a red mark did not start; the words under the name say why -->
    <g class="badge-s {s}" transform="translate({cornerOf(bx, gl)})">
      {#if st.reason}<title>{whyNot(st)}</title>{/if}
      {#if s === "failed"}<circle class="dot" r="7.5"></circle><path class="glyph line" d="M0,-3.6 V.8 M0,3.6 V3.7"></path>
      {:else if s === "unavailable"}<circle class="dot" r="6"></circle><path class="slash" d="M-6.5,6.5 L6.5,-6.5"></path>
      {:else if s === "starting" || s === "stopping" || s === "wiping" || s === "booting"}<circle class="back" r="5.5"></circle><circle class="spin" r="5.5" stroke-dasharray="24 12"></circle>
      {:else}<circle class="dot" r="5"></circle>{/if}
    </g>
    {#if stacks.get(Number(n.id))}
      {@const ids = stacks.get(Number(n.id))}
      <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions (the device below is reached by the keyboard and by the list) -->
      <g class="stack" data-stack={ids.length} transform="translate({(NODE_W - TILE) / 2 - 4} {ICON - 10})" onpointerdown={(e) => e.stopPropagation()} onclick={(e) => { e.stopPropagation(); spread(ids); }} ondblclick={(e) => e.stopPropagation()}>
        <title>{count(ids.length, "device")} on one spot. Click to lay them out</title><rect x="-11" y="-10" width="22" height="20" rx="4"></rect><text y="4.5">{ids.length}</text></g>
    {/if}
  </g>
{/snippet}

{#snippet drawing(t)}
  {@const it = shown(t)}
  {@const p = pos("t", t)}
  {#if it}
    {@const dx = p.left - t.d.left}
    {@const dy = p.top - t.d.top}
    <!-- svelte-ignore a11y_interactive_supports_focus -->
    <g class="draw {it.kind}" class:sel={sel.has(`t:${t.id}`)} class:kf={active === `t:${t.id}`} data-text={t.id} data-kind={it.kind} id={idOf(`t:${t.id}`)}
       role="button" aria-label={it.kind === "text" ? `Text: ${it.text}` : { rect: "Box", ellipse: "Ellipse", line: "Line" }[it.kind]}
       transform="translate({it.left + dx} {it.top + dy}) rotate({it.rotation || 0} {it.width / 2} {it.height / 2})"
       style={it.opacity < 1 ? `opacity:${it.opacity}` : ""}
       onpointerdown={(e) => itemDown(e, "t", t)} ondblclick={() => onOpen({ text: t })}
       oncontextmenu={(e) => { e.preventDefault(); e.stopPropagation(); onSelect([`t:${t.id}`]); onMenu("text", t, e); }}>
      {#if it.kind === "text"}
        <rect class="dhit" width={it.width} height={it.height}></rect>
        <foreignObject width={it.width} height={it.height} use:redrawn={[it.text, it.size, it.bold, it.italic, it.font, backs.get(t.id)]}>
          <div class="tbox" class:bare={it.bare} style="color:{it.color || inkOn(backs.get(t.id)) || 'var(--text)'};font-size:{it.size}px;font-weight:{it.bold ? 700 : 400};font-style:{it.italic ? 'italic' : 'normal'};font-family:{FONTS[it.font] || FONTS['']};text-align:{it.align}">{#if backs.get(t.id)}{#each it.text.split("\n") as l, i (i)}{i ? "\n" : ""}{#if l.trim()}<span class="back" style="--back:{backs.get(t.id)}">{l}</span>{/if}{/each}{:else}{it.text}{/if}</div>
        </foreignObject>
      {:else if it.kind === "line"}
        <line class="dhit" x1={it.ax} y1={it.ay} x2={it.bx} y2={it.by}></line>
        {#if it.dash !== "none"}<line x1={it.ax} y1={it.ay} x2={it.bx} y2={it.by} stroke={it.stroke || "currentColor"} stroke-width={it.strokeWidth} stroke-dasharray={DASHES[it.dash] || null} stroke-linecap="round"></line>{/if}
      {:else}
        {@const sw = it.dash === "none" ? 0 : it.strokeWidth}
        {@const g = shapeGeom(it)}
        {#if it.kind === "rect"}
          <rect x={g.x} y={g.y} width={g.w} height={g.h} rx={it.radius || 0}
                fill={it.fill || "transparent"} fill-opacity={it.fill ? it.fillOpacity : 1} stroke={it.dash === "none" ? "none" : it.stroke || "currentColor"} stroke-width={sw} stroke-dasharray={DASHES[it.dash] || null}></rect>
        {:else}
          <ellipse cx={g.cx} cy={g.cy} rx={g.rx} ry={g.ry}
                   fill={it.fill || "transparent"} fill-opacity={it.fill ? it.fillOpacity : 1} stroke={it.dash === "none" ? "none" : it.stroke || "currentColor"} stroke-width={sw} stroke-dasharray={DASHES[it.dash] || null}></ellipse>
        {/if}
      {/if}
      {#if handled?.id === t.id && !dragging}
        {#if it.kind === "line"}
          {#each [["a", it.ax, it.ay], ["b", it.bx, it.by]] as [w, x, y]}
            <!-- svelte-ignore a11y_no_static_element_interactions -->
            <circle class="handle" data-end={w} cx={x} cy={y} r={hs * 0.75} style="cursor:crosshair" onpointerdown={(e) => endDown(e, t, w)}></circle>
          {/each}
        {:else}
          <rect class="frame" width={it.width} height={it.height}></rect>
          {#each HANDLES as [hx, hy]}
            <!-- svelte-ignore a11y_no_static_element_interactions -->
            <rect class="handle" data-handle="{hx},{hy}" x={(hx + 1) / 2 * it.width - hs / 2} y={(hy + 1) / 2 * it.height - hs / 2} width={hs} height={hs}
                  style="cursor:{CURSOR[`${hx},${hy}`]}-resize" onpointerdown={(e) => handleDown(e, t, hx, hy)}></rect>
          {/each}
        {/if}
      {/if}
    </g>
  {:else}
    <!-- made elsewhere and not readable exactly: drawn as it is, moved and deleted, never rewritten (F5) -->
    <!-- svelte-ignore a11y_interactive_supports_focus -->
    <foreignObject class="txt" use:redrawn={[t.d.inner, backs.get(t.id)]} class:sel={sel.has(`t:${t.id}`)} class:kf={active === `t:${t.id}`} data-text={t.id} id={idOf(`t:${t.id}`)} x={p.left} y={p.top} width={t.d.width + 4} height={t.d.height + 4}
                   role="button" aria-label="Drawing" onpointerdown={(e) => itemDown(e, "t", t)}
                   ondblclick={() => onOpen({ text: t })}
                   oncontextmenu={(e) => { e.preventDefault(); e.stopPropagation(); onSelect([`t:${t.id}`]); onMenu("text", t, e); }}>
      <div class="tbox legacy" class:bare={t.d.bare} style:background={backs.get(t.id) || null} style:color={inkOn(backs.get(t.id)) || null}>{@html sanitize(t.d.inner)}</div>
    </foreignObject>
  {/if}
{/snippet}

<div class="wrap" class:linking={linkMode || !!drawMode} data-moving={moving ? "" : undefined} bind:clientWidth={size.w} bind:clientHeight={size.h} role="region" aria-label="Lab topology"
     ondragover={(e) => { if ([...(e.dataTransfer?.types || [])].includes("application/x-twinax-template")) { e.preventDefault(); e.dataTransfer.dropEffect = "copy"; } }}
     ondrop={(e) => { const t = e.dataTransfer?.getData("application/x-twinax-template"); if (!t) return; e.preventDefault();
                      const w = toWorld(e.clientX, e.clientY); onDrop(t, { left: snap(w.x - NODE_W / 2), top: snap(w.y - ICON / 2) }); }}>
  <!-- the canvas is one Tab stop (D3): its items are reached with the arrow keys, announced through aria-activedescendant -->
  <!-- svelte-ignore a11y_no_noninteractive_tabindex, a11y_no_noninteractive_element_interactions -->
  <svg bind:this={svg} class="canvas" class:keys={viaKeys} role="application" aria-roledescription="topology" aria-label="Topology. Arrow keys move between items, Enter selects one and shows a device's details."
       tabindex="0" aria-activedescendant={active ? idOf(active) : undefined}
       onpointerdowncapture={() => { pressed = true; viaKeys = false; }} onfocus={() => { viaKeys = !pressed && svg.matches(":focus-visible"); pressed = false; }}
       onpointerdown={bgDown} onpointermove={move} onpointerup={(e) => { pressed = false; up(e); }} onpointercancel={up} onlostpointercapture={lost} onwheel={wheel} onkeydown={(e) => { if (e.target === svg && !e.ctrlKey && !e.metaKey && /^(Arrow|Home|End|Tab|Enter| )/.test(e.key)) viaKeys = true; keydown(e); }}
       oncontextmenu={(e) => { e.preventDefault(); onMenu("canvas", toWorld(e.clientX, e.clientY), e); }}>
    <defs>
      <linearGradient id="streak" gradientUnits="userSpaceOnUse" x1={-STREAK_LEN} x2="3"><stop offset="0" class="s0"></stop><stop offset="1" class="s1"></stop></linearGradient>
      <pattern id="grid" width={gridSize} height={gridSize} patternUnits="userSpaceOnUse" x={view.x % gridSize} y={view.y % gridSize}>
        <circle cx="1" cy="1" r={view.k > 0.5 ? 1 : 0.6} fill="var(--grid)"></circle>
      </pattern>
    </defs>
    <rect class="bg" width="100%" height="100%" fill={showGrid ? "url(#grid)" : "transparent"}></rect>
    <g transform="translate({view.x} {view.y}) scale({view.k})">
      {#each below as t (t.id)}{@render drawing(t)}{/each}
      {#each linksOut as l (l.id)}{@render cable(l, false)}{/each}
      {#if mvKeys}<g class="moving" data-moving-layer transform="translate({mvD.dx} {mvD.dy})">{#each linksIn as l (l.id)}{@render cable(l, true)}{/each}</g>{/if}
      {#each netsOut as w (w.id)}{@render net(w)}{/each}
      {#if mvKeys}<g class="moving" transform="translate({mvD.dx} {mvD.dy})">{#each netsIn as w (w.id)}{@render net(w)}{/each}</g>{/if}
      {#each nodesOut as n (n.id)}{@render tile(n)}{/each}
      {#if mvKeys}<g class="moving" transform="translate({mvD.dx} {mvD.dy})">{#each nodesIn as n (n.id)}{@render tile(n)}{/each}</g>{/if}
      {#each above as t (t.id)}{@render drawing(t)}{/each}
      {#if !showLabels && fx.ports !== false}
        <!-- effect 5 without port names: the cross sits on the cable just outside the device -->
        {#each links as l (l.id)}
          {@const a = endPoint(l.a)}
          {@const b = endPoint(l.b)}
          {#if a && b}
            {@const geo = geoOf(l, a, b)}
            {#each [[l.a, "a"], [l.b, "b"]] as [e, end]}
              {#if e.node !== undefined && ports[`${e.node}:${e.iface}`] === "pulled"}
                {@const m = pointAt(geo, end, ART / 2 + 9)}
                {@render portMark(ports[`${e.node}:${e.iface}`], m.x, m.y, ifName(e))}
              {/if}
            {/each}
          {/if}
        {/each}
      {/if}
      {#if showLabels && near}
        {#each links as l (l.id)}
          {@const a = endPoint(l.a)}
          {@const b = endPoint(l.b)}
          {#if a && b}
            {@const geo = geoOf(l, a, b)}
            {@const pulled = (e) => fx.ports !== false && e.node !== undefined && ports[`${e.node}:${e.iface}`] === "pulled"}
            {#each [["a", l.a], ["b", l.b]] as [end, e]}
              {#if e.node !== undefined && ifName(e)}
                {@const pp = pill(l, geo, end, ifName(e))}
                <g class="pname" transform="translate({pp.x} {pp.y})"><rect class="plate" x={-pp.w / 2 - 2} y={-HH} width={pp.w + 4} height={2 * HH} rx="3"></rect><text y={SMALL_PX * 0.35}>{pp.name}</text>{#if pulled(e)}{@render portMark("pulled", -pp.w / 2 - 7, 0, pp.name)}{/if}</g>
              {/if}
            {/each}
          {/if}
        {/each}
      {/if}
      {#if bendable}
        {@const a = endPoint(bendable.a)}
        {@const b = endPoint(bendable.b)}
        {#if a && b}
          {@const geo = geoOf(bendable, a, b)}
          <!-- the one selected curved cable: a handle at its apex bends it (one undo step); a double-click: automatic again -->
          <!-- svelte-ignore a11y_no_static_element_interactions -->
          <g class="bendh" class:own={!!(bendLive?.id === bendable.id ? bendLive.bend : styleOf(bendable).bend)} data-bend-handle transform="translate({geo.mid.x} {geo.mid.y})"
             onpointerdown={(e) => bendDown(e, bendable)} ondblclick={(e) => { e.stopPropagation(); if (styleOf(bendable).bend) onBend(bendable, 0); }}>
            <title>Drag to bend this cable. Double-click: automatic</title>
            <circle class="bendh-hit" r="12"></circle><circle r="6"></circle></g>
        {/if}
      {/if}
      {#if linkFrom && mouse}
        {@const a = endPoint(linkFrom.node !== undefined ? { node: linkFrom.node } : { network: linkFrom.network })}
        {#if a}<line class="drawing" x1={a.x} y1={a.y} x2={mouse.x} y2={mouse.y}></line>{/if}
      {/if}
      {#if draft}
        {@const x = Math.min(draft.a.x, draft.b.x)}
        {@const y = Math.min(draft.a.y, draft.b.y)}
        {#if draft.kind === "line"}<line class="draft" x1={draft.a.x} y1={draft.a.y} x2={draft.b.x} y2={draft.b.y}></line>
        {:else if draft.kind === "ellipse"}<ellipse class="draft" cx={(draft.a.x + draft.b.x) / 2} cy={(draft.a.y + draft.b.y) / 2} rx={Math.abs(draft.b.x - draft.a.x) / 2} ry={Math.abs(draft.b.y - draft.a.y) / 2}></ellipse>
        {:else}<rect class="draft" {x} {y} width={Math.abs(draft.b.x - draft.a.x)} height={Math.abs(draft.b.y - draft.a.y)}></rect>{/if}
      {/if}
    </g>
  </svg>
  <!-- the area selection is its own layer above the drawing: moving it never repaints the topology (120 devices: 50 ms a frame) -->
  {#if band}<div class="band" style="transform: translate({band.x}px, {band.y}px); width: {band.w}px; height: {band.h}px"></div>{/if}
  <svg class="defs" width="0" height="0" aria-hidden="true"><defs bind:this={defs}></defs></svg>
  {#if hiddenNames && (nodes.length || nets.length)}<div class="unseen" data-hidden-names>{count(hiddenNames, "name")} hidden at this zoom</div>{/if}
  {#if !nodes.length && !nets.length && !texts.length}
    <div class="hint">This lab is empty. Pick Device above to add the first one.</div>
  {/if}
  {#if linkMode}
    <div class="mode" role="status">Cable: {linkFrom ? `from ${linkFrom.node !== undefined ? `${lab.nodes[String(linkFrom.node)]?.name} ${linkFrom.iface_name}` : linkFrom.name}, click the other end` : "click the first device or switch"} <kbd>Esc</kbd> stops</div>
  {:else if drawMode}
    <div class="mode" role="status">{DRAW_HINT[drawMode]} <kbd>Esc</kbd> stops</div>
  {/if}
  {#if portMenu}
    <div class="ports" style="left:{portMenu.x}px; top:{portMenu.y}px" role="menu" aria-label="Ports of {portMenu.nodeName}" data-portpicker use:outside={() => { portMenu = null; linkFrom = null; mouse = null; }}>
      <div class="ph">{portMenu.nodeName}</div>
      {#each portMenu.ports as port}
        <button role="menuitem" data-port={port.id} disabled={port.used} onclick={() => pickPort(port)}><span>{port.name}</span>{#if port.used}<small>in use</small>{:else if port.serial}<small>serial</small>{/if}</button>
      {:else}
        <div class="ph">{portMenu.failed || "This device has no ports"}</div>
      {/each}
    </div>
  {/if}
  {#if diagOn && diag}<div class="diag" data-diag>Last drag: {diag.frames} frames · longest frame {diag.gap} ms · cable drift {diag.drift} px</div>{/if}
</div>

<style>
  .wrap { position: relative; width: 100%; height: 100%; overflow: hidden; background: var(--canvas); }
  .canvas { display: block; width: 100%; height: 100%; touch-action: none; user-select: none; cursor: default; outline: none; }
  .canvas.keys:focus { box-shadow: inset 0 0 0 2px var(--focus); }
  .linking .canvas { cursor: crosshair; }
  /* canvas items never take the browser's focus box (F6); the keyboard's item gets the one ring below */
  .canvas :global([role="button"]) { outline: none; }
  .canvas.keys:focus .kf .hit, .canvas.keys:focus .kf .dhit { stroke: var(--focus); stroke-width: 2.5; stroke-dasharray: none; }
  .canvas.keys:focus .link.kf .hitline { stroke: var(--focus); stroke-opacity: .45; }
  .link .wire { fill: none; stroke: var(--lc, var(--link)); stroke-width: var(--lw, 3); pointer-events: none; stroke-linecap: round; stroke-linejoin: round; }
  .link.off .wire { stroke: var(--lc, var(--link-off)); }   /* a device at its end is stopped: paler, never dashed (dashes are a style somebody chose, or a fault) */
  .link.serial .wire { stroke: var(--lc, var(--info)); stroke-dasharray: 12 3 2 3; stroke-linecap: butt; }   /* a serial cable (brief L6f) */
  .pname text { font: var(--fs-canvas-s) var(--font-mono); fill: var(--muted); text-anchor: middle; } .pname { pointer-events: none; }
  .clabel { font: var(--fw-strong) var(--fs-canvas-s) var(--font-ui); fill: var(--text); text-anchor: middle; paint-order: stroke; stroke: var(--canvas); stroke-width: 4px; pointer-events: none; }
  .drawing { stroke: var(--accent); stroke-width: 2.6; stroke-dasharray: 7 5; pointer-events: none; animation: dash .6s linear infinite; }
  @keyframes dash { to { stroke-dashoffset: -24; } }
  /* the badge's circle by its class: a tooltip placed before it made "the first circle" miss and the badge black (F16) */
  .badge-s .dot { fill: var(--canvas); stroke: var(--device-off); stroke-width: 1.8; }
  .badge-s.ended .dot { stroke: var(--warn); }
  .badge-s.running .dot { fill: var(--ok); stroke: var(--canvas); stroke-width: 1.5; }
  .badge-s.failed .dot { fill: var(--bad); stroke: var(--canvas); stroke-width: 1.5; }
  .badge-s .glyph.line { fill: none; stroke: var(--canvas); stroke-width: 2; stroke-linecap: round; } .badge-s .slash { stroke: var(--device-off); stroke-width: 1.8; }
  .badge-s .back { fill: var(--canvas); stroke: none; }
  .art.unavailable { opacity: .55; } .art:not(.running) { --led: var(--device-off); }
  .badge-s .spin { fill: none; stroke: var(--warn); stroke-width: 2.2; stroke-linecap: round; transform-origin: center; transform-box: fill-box; animation: spin 1s linear infinite; }
  .lock rect { fill: var(--panel); stroke: var(--muted); stroke-width: 1.4; }
  .lock path { fill: none; stroke: var(--muted); stroke-width: 1.4; }
  .link .hitline { fill: none; stroke: transparent; stroke-width: 14; cursor: pointer; }
  .link:hover .hitline { stroke: var(--accent-soft); stroke-width: 12; }
  .link.sel .hitline { stroke: var(--sel-bg); stroke-width: 12; }   /* row 19: accent-soft vanished on the drawing (1.1:1), worst when the cables of its path are accent too */
  .link.degraded .wire { stroke: var(--warn); stroke-dasharray: 9 4; }
  .link.suspended .wire { stroke: var(--bad); stroke-dasharray: 2 6; stroke-linecap: round; }
  .badge { font: var(--fw-strong) var(--fs-canvas-s) var(--font-ui); fill: var(--warn-text); text-anchor: middle; paint-order: stroke; stroke: var(--canvas); stroke-width: 3px; }
  .link.suspended .badge { fill: var(--bad-text); }
  /* effect 1: a streak of light on the solid cable (owner 12-20); it ends where the devices begin, and fades in and out there.
     Shortened by `transform`: `scale` comes before the path and moves it off its cable */
  .flow { fill: url(#streak); pointer-events: none; offset-rotate: auto; transform: scaleX(var(--tail)); animation: flow linear infinite; }
  .s0 { stop-color: var(--flow); stop-opacity: 0; } .s1 { stop-color: var(--flow); }
  .flow.back { offset-rotate: reverse; animation-direction: reverse; }
  /* the frozen form: kept in place, every animation of the canvas paused by the root's flag; no class changes on items */
  .wrap[data-moving] :is(.drawing, .badge-s .spin, .flow, .pulse, .mark, .ring) {
    animation-play-state: paused !important;   /* only what animates: the flag restyles these, not every element (effects 5-8 bench) */
  }
  @keyframes flow { from { offset-distance: var(--from); opacity: 0; } 18%, 82% { opacity: 1; } to { offset-distance: var(--to); opacity: 0; } }
  .flow-still { display: none; fill: none; stroke: var(--text); stroke-width: 1.6; stroke-linecap: round; stroke-linejoin: round; pointer-events: none; }
  /* effect 2: one widening (0.5 s) and a shape for 2 s: an up chevron or a bar */
  .pulse { fill: none; stroke: var(--ok); stroke-linecap: round; opacity: 0; pointer-events: none; animation: pulse .5s var(--ease-out) 1; }
  .pulse.dn { stroke: var(--bad); }
  @keyframes pulse { from { stroke-width: 9; opacity: .5; } to { stroke-width: 2.6; opacity: 0; } }
  .mark { pointer-events: none; animation: mark 2s steps(1, end) 1 forwards; }   /* shown 2 s, then gone: one change, not a 2 s fade */
  .mark circle { fill: var(--panel); stroke: var(--text); stroke-width: 1.4; }
  .mark path { fill: none; stroke: var(--text); stroke-width: 1.8; stroke-linecap: round; stroke-linejoin: round; }
  @keyframes mark { to { opacity: 0; } }
  /* effect 4: what is not on the selected cable's path steps back; the path is drawn heavier, in the accent */
  .dim { opacity: .28; }
  .link.onpath .wire { stroke: var(--accent); }
  /* effect 3: a thin ring; known boot time: it fills (redrawn once a second); unknown: an open arc that turns */
  .ring-t { fill: none; stroke: var(--border-control); stroke-width: 2; opacity: .5; pointer-events: none; }
  .ring { fill: none; stroke: var(--warn); stroke-width: 3; stroke-linecap: round; pointer-events: none; transform: rotate(-90deg); transform-box: fill-box; transform-origin: center; }
  .spark .cut { fill: var(--canvas); stroke: var(--bad); stroke-width: 2; }
  .spark .bolt { fill: none; stroke: var(--warn); stroke-width: 2.4; stroke-linejoin: round; }
  .rec circle { fill: var(--panel); stroke: var(--info); stroke-width: 2; }
  .rec .in { fill: var(--info); stroke: none; }
  .defs { position: absolute; width: 0; height: 0; overflow: hidden; }
  @keyframes spin { to { transform: rotate(360deg); } }
  .link.sel .wire { stroke: var(--sel); stroke-width: 5; }
  .name { font: var(--fw-strong) var(--fs-canvas) var(--font-ui); fill: var(--text); } .name.grab { cursor: move; user-select: none; -webkit-user-select: none; } .plate { fill: var(--canvas); } .name.quiet { fill: var(--muted); }
  .sub { font: var(--fs-canvas-s) var(--font-ui); fill: var(--muted); } .sub.failed, .sub.unavailable { fill: var(--bad-text); font-weight: var(--fw-medium); } .sub:is(.starting, .stopping, .wiping, .booting, .ended) { fill: var(--warn-text); }
  .dev use, .segg { fill: none; stroke: currentColor; stroke-width: 1.7; stroke-linecap: round; stroke-linejoin: round; color: var(--device); }
  .dev:is(.stopped, .unavailable) use { color: var(--device-off); } .dev.failed use { color: var(--bad); }
  .ringsel { fill: none; stroke: none; pointer-events: none; } .sel .ringsel { stroke: var(--sel); stroke-width: 2.5; }
  .stack { cursor: pointer; } .stack rect { fill: var(--panel); stroke: var(--border-strong); } .stack:hover rect { stroke: var(--accent); } .stack text { font: var(--fw-strong) var(--fs-canvas-s) var(--font-ui); fill: var(--text); text-anchor: middle; }
  .hit { fill: transparent; stroke: transparent; }
  .node, .net, .draw { cursor: grab; }
  .node:hover:not(.sel) .ringsel, .net:hover:not(.sel) .ringsel { stroke: var(--border-strong); stroke-width: 1.5; }
  .from .hit { stroke: var(--ok); stroke-width: 2; stroke-dasharray: 4 3; }
  .band { position: absolute; left: 0; top: 0; pointer-events: none; will-change: transform; box-sizing: border-box;
           background: color-mix(in srgb, var(--accent-soft) 55%, transparent); border: 1px dashed var(--sel); }
  /* drawings (F8): the theme's colour unless the user chose one */
  .draw { color: var(--muted); }
  .draw .dhit { fill: transparent; stroke: transparent; stroke-width: 10; }
  .draw.line .dhit { stroke-width: 14; stroke-linecap: round; }
  .draw.sel .dhit { stroke: var(--sel); stroke-width: 1.5; stroke-dasharray: 5 4; }
  .draw.line.sel .dhit { stroke: var(--accent-soft); stroke-width: 14; stroke-dasharray: none; }
  .draw .frame { fill: none; stroke: var(--sel); stroke-width: 1; stroke-dasharray: 4 3; vector-effect: non-scaling-stroke; pointer-events: none; }
  .draw .handle { fill: var(--panel); stroke: var(--sel); stroke-width: 1.5; vector-effect: non-scaling-stroke; }
  .tbox { width: 100%; height: 100%; color: var(--text); font-size: var(--fs-canvas); line-height: 1.3; white-space: pre-wrap; min-width: min-content; }
  .tbox.legacy { white-space: normal; }                       /* written as a page: its line breaks are not its words' */
  .tbox.bare { width: max-content; min-width: 100%; white-space: pre; }       /* on the lines it was written in */
  .tbox .back { background: var(--back); box-shadow: calc(-1 * var(--sp-1)) 0 var(--back), var(--sp-1) 0 var(--back); -webkit-box-decoration-break: clone; box-decoration-break: clone; }      /* takes no room: a padding wrapped the words once more */
  .tbox.legacy.bare { white-space: nowrap; }
  .draw foreignObject { overflow: visible; }                  /* words wider in our letters than in the author's: never cut */
  .tbox.legacy :global(p) { margin: 0; }
  .txt { overflow: visible; cursor: grab; }
  .txt.sel .tbox { outline: 1.5px dashed var(--sel); outline-offset: 2px; }
  .draft { fill: var(--accent-soft); fill-opacity: .4; stroke: var(--sel); stroke-width: 1.5; stroke-dasharray: 5 4; vector-effect: non-scaling-stroke; pointer-events: none; }
  .hint { position: absolute; inset: 0; display: grid; place-items: center; color: var(--muted); pointer-events: none; font-size: var(--fs-md); }
  .mode { position: absolute; top: var(--sp-3); left: 50%; transform: translateX(-50%); display: flex; align-items: center; gap: var(--sp-2); background: var(--panel); border: 1px solid var(--border); border-radius: var(--r-ctl); padding: var(--sp-1) var(--sp-3); box-shadow: var(--shadow-1); font-size: var(--fs-sm); color: var(--text); white-space: nowrap; }
  .ports { position: absolute; min-width: 180px; background: var(--panel); border: 1px solid var(--border); border-radius: var(--r-ctl); box-shadow: var(--shadow-2); padding: var(--sp-1); z-index: 5; max-height: 280px; overflow: auto; font-size: var(--fs-sm); }
  .ports .ph { color: var(--muted); font-weight: var(--fw-strong); padding: var(--sp-1) var(--sp-2); }
  .ports button { display: flex; justify-content: space-between; gap: var(--sp-3); width: 100%; text-align: left; background: none; border: 0; padding: var(--sp-1) var(--sp-2); border-radius: var(--r-ctl); cursor: pointer; color: var(--text); font: inherit; }
  .ports button small { color: var(--muted); }
  .ports button:hover:not(:disabled), .ports button:focus-visible { background: var(--accent-soft); color: var(--accent-text); outline: none; }
  .ports button:disabled { color: var(--disabled); cursor: not-allowed; }
  .unseen { position: absolute; left: var(--sp-3); bottom: var(--sp-3); padding: var(--sp-1) var(--sp-2); background: var(--panel); border: 1px solid var(--border); border-radius: var(--r-ctl); color: var(--muted); font-size: var(--fs-sm); pointer-events: none; }
  kbd { font: var(--fs-xs) var(--font-mono); border: 1px solid var(--border-strong); border-radius: var(--r-ctl); padding: 0 var(--sp-1); background: var(--panel-2); }
  /* effect 5: port state marks (a shape each, colour only repeats it) */
  /* the marks are hit-testable so their titles show (events still bubble to the device); never while drawing a cable or
     a shape, so a click at a device's corner starts the cable */
  .port, .other { pointer-events: visiblePainted; } .mark-hit { fill: transparent; stroke: none; }
  .linking .port, .linking .other, .linking .memw, .linking .news { pointer-events: none; }
  .port.pulled path { stroke: var(--bad-text); stroke-width: 2; stroke-linecap: round; }
  /* effect 6: memory against the device's own wall; the figure in words above the tile */
  .memw-t { fill: none; stroke: var(--border-control); stroke-width: 3; opacity: .45; }
  .memw-v { fill: none; stroke: var(--warn); stroke-width: 3; stroke-linecap: round; }
  .memw.crit .memw-v { stroke: var(--bad); }
  .memw-n { font: var(--fw-strong) var(--fs-canvas-s) var(--font-ui); text-anchor: middle; fill: var(--warn-text); paint-order: stroke; stroke: var(--canvas); stroke-width: 3px; }
  .memw.crit .memw-n { fill: var(--bad-text); }
  .memw { pointer-events: visiblePainted; }
  /* effect 7: console news, a small terminal mark at the tile's corner (opens the console) */
  .news { cursor: pointer; } .news rect { fill: var(--info); stroke: var(--panel); stroke-width: 1.5; }
  .news path { fill: none; stroke: var(--panel); stroke-width: 1.5; stroke-linecap: round; stroke-linejoin: round; }
  /* effect 8: another user's change, 3 s (App removes it): their colour, their name */
  .other rect:not(.plate) { fill: none; stroke-width: 2; stroke-dasharray: 6 3; }
  .other-n { font: var(--fw-strong) var(--fs-canvas-s) var(--font-ui); paint-order: stroke; stroke: var(--canvas); stroke-width: 3px; }
  /* the bend handle at a selected curved cable's apex: hollow = automatic, filled = bent by hand */
  .bendh { cursor: grab; } .bendh-hit { fill: transparent; stroke: none; }
  .bendh circle:not(.bendh-hit) { fill: var(--panel); stroke: var(--accent); stroke-width: 2; }
  .bendh.own circle:not(.bendh-hit) { fill: var(--accent); }
  @media (prefers-reduced-motion: reduce) {
    .flow, .pulse { display: none; } .flow-still { display: inline; }   /* the busier way, still */
    .mark { animation: none; }                                         /* the shape stays its 2 s, without fading */
    .badge-s .spin { animation: none; }
  }
  .diag { position: absolute; left: var(--sp-3); bottom: calc(var(--sp-3) + 44px); padding: var(--sp-1) var(--sp-2);
          background: var(--panel); border: 1px solid var(--border); border-radius: var(--r-ctl); font: var(--fs-xs) var(--font-ui);
          color: var(--text); pointer-events: none; }
</style>
