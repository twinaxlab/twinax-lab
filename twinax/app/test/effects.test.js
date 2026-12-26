// The four canvas effects (owner 12-02): their logic, and the rules each must keep (no glow, no SMIL motion that ignores
// reduced motion, still during a drag, a shape so state never rests on colour).
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { cablePathOf, bootRing, bootsOf, bootCutoff, pruneBoots, memoKey, upOf, nextPulse, stillness, heldStill } from "../src/lib/effects.js";

const canvas = fs.readFileSync(new URL("../src/Canvas.svelte", import.meta.url), "utf8");

test("effect 4: a cable's layer-2 path is its network and everything cabled to it", () => {
  const links = [{ id: 1, a: { node: 1, iface: 0 }, b: { network: 7 } }, { id: 2, a: { node: 2, iface: 0 }, b: { network: 7 } },
                 { id: 3, a: { node: 3, iface: 0 }, b: { network: 8 } }, { id: 4, a: { node: 4, iface: 0 }, b: { node: 5, iface: 0 } }];
  const p = cablePathOf("1", links);
  assert.deepEqual([...p.links].sort(), ["1", "2"]); assert.deepEqual([...p.nets], ["7"]); assert.deepEqual([...p.nodes].sort(), ["1", "2"]);
  assert.deepEqual([...cablePathOf(4, links).nodes].sort(), ["4", "5"]);
  assert.equal(cablePathOf(9, links), null);
});

test("effect 3: the ring fills against the last boot time, never closes before ready, turns when unknown", () => {
  assert.deepEqual(bootRing(null), { known: false, f: 0 });
  assert.equal(bootRing({ since: 1000, expect: 40 }, 21000).f, 0.5);
  assert.equal(bootRing({ since: 1000, expect: 40 }, 999999).f, 0.95);
  assert.ok(bootRing({ since: 1000, expect: 40 }, 1000).f > 0);
});

test("the effects keep their rules: no SMIL motion and no glow in any file; nothing drawn while moving; reduced-motion forms; shapes", () => {
  const walk = (d) => fs.readdirSync(d, { withFileTypes: true }).flatMap((f) => (f.isDirectory() ? walk(`${d}/${f.name}`) : [`${d}/${f.name}`]));
  for (const f of walk(new URL("../src", import.meta.url).pathname.replace(/%20/g, " ")).filter((x) => /\.(svelte|css|js)$/.test(x) && !x.endsWith("lucide.js"))) {
    const t = fs.readFileSync(f, "utf8");
    assert.ok(!/<animate(Motion|Transform)?\b|<set\b/.test(t), `${f}: SMIL motion ignores reduced motion`);
    assert.ok(!/feGaussianBlur|drop-shadow|filter:\s*(url|blur|drop)|box-shadow:\s*0 0 [1-9][\d.]*px/.test(t), `${f}: no glow (a blurred shadow around a dot is one too)`);
  }
  // still while moving: every effect is behind !moving, and the root says so
  // still while moving (lead 12-02, measured): dashes and pulses not rendered, rings and recording waves frozen by one root
  // rule; the ring's clock stops; the static path fade stays drawn
  for (const re of [/\{#if lk\.flow && !gone\("traffic"\)/, /\{#if pulses\[l\.id\] && !gone\("pulse"\)\}/, /\{#if fx\.boot && !gone\("boot"\) && booting\.has/,
                    /const STILL = \{ traffic: "remove", pulse: "remove", boot: "freeze" \};/,
                    /\.wrap\[data-moving\] :is\([^)]*\.flow[^)]*\.ring[^)]*\) \{\s*animation-play-state: paused !important;/,
                    /if \(!fx\.boot \|\| !booting\.size \|\| moving\) return;/, /const path = \$derived\(selection\.length/,
                    /data-moving=\{moving \? "" : undefined\}/]) assert.match(canvas, re);
  assert.match(canvas, /class="flow"[^>]*animation-delay:\{at \+ \(p\.lag \* st\.tail\) \/ st\.speed\}s/, "a delay of its own place on the cable, never of the poll; the flows go on the document clock");
  assert.match(canvas, /\(\^\|-\)flow\$\/\.test\(a\.animationName\) && a\.startTime !== 0\) a\.startTime = 0/);
  assert.match(canvas, /\.flow \{ fill: url\(#streak\);[^}]*offset-rotate: auto;[^}]*animation: flow linear infinite; \}/, "a streak that glides, no steps (owner 12-20)");
  assert.match(canvas, /\.flow\.back \{ offset-rotate: reverse; animation-direction: reverse; \}/, "its head leads, both ways");
  assert.match(canvas, /prefers-reduced-motion: reduce\)[^@]*\.flow-still \{ display: inline; \}/s);
  assert.match(canvas, /M-3\.5,1\.5 L0,-2 L3\.5,1\.5/);                                // up: a chevron
  assert.match(canvas, /M-3\.5,0 L3\.5,0/);                                            // down: a bar
});

test("effect 3 (review 3): the start only moves later: a stale row of the old process, then a fresh one", () => {
  const started = new Map(), nodes = { 1: { template: "vios" }, 2: { template: "vios" } }, run = new Set([1]);
  const memo = { [memoKey(1, nodes[1])]: 45 };
  assert.equal(bootsOf(new Set([1]), [{ id: 1, uptime_s: 3600 }], memo, started, 4000000, run, nodes)[1].since, 400000);
  const b = bootsOf(new Set([1]), [{ id: 1, uptime_s: 2 }], memo, started, 4001000, run, nodes);
  assert.deepEqual(b[1], { since: 3999000, expect: 45 });
  assert.equal(bootsOf(new Set([1, 2]), [], memo, started, 4002000, run, nodes)[2].since, 4002000);   // busy, not running: now
  assert.ok(!bootsOf(new Set([2]), [], memo, started, 4003000, run, nodes)[1]);
});

test("effect 3 (review 3): a slow boot keeps its ring; boot times only for devices the lab has, under their template", () => {
  assert.equal(bootCutoff(null), 120); assert.equal(bootCutoff(300), 450);
  assert.deepEqual(pruneBoots({ "1:vios": 40, "9:vios": 50, "2:iol": 30 }, { 1: { template: "vios" }, 2: { template: "viosl2" } }), { "1:vios": 40 });
});

test("effect 2 (review 3): only a known change pulses; unknown forgets, so the next known value is silent", () => {
  assert.equal(upOf({ up: null }), undefined); assert.equal(upOf({ up: false }), false); assert.equal(upOf(undefined), undefined);
  // live run 12-03: a cable stopped or pulled with the link verbs is down even with its ports up; back up when resumed
  assert.equal(upOf({ up: true, link: { state: "stopped" } }), false); assert.equal(upOf({ up: true, link: { state: "disconnected" } }), false);
  assert.equal(upOf({ up: true, link: { state: "up" } }), true); assert.equal(upOf({ up: null, link: { state: "stopped" } }), false);
  assert.deepEqual(nextPulse(upOf({ up: true, link: { state: "up" } }), upOf({ up: true, link: { state: "stopped" } })).pulse, "down");
  assert.deepEqual(nextPulse(undefined, false), { keep: false, pulse: null });     // a lab opened with a suspended cable
  assert.deepEqual(nextPulse(false, undefined), { keep: undefined, pulse: null }); // its device stopped
  assert.deepEqual(nextPulse(undefined, false), { keep: false, pulse: null });     // and started again
  assert.deepEqual(nextPulse(false, true), { keep: true, pulse: "up" });
  assert.deepEqual(nextPulse(true, false), { keep: false, pulse: "down" });
});

test("still while moving: on at the first movement, off 150 ms after the last, never while a pointer is held", () => {
  const timers = [], seen = []; let held = false;
  const st = stillness((m) => seen.push(m), { held: () => held, setT: (f, ms) => { timers.push(f); return timers.length; }, clearT: () => {} });
  st.stir(); st.stir();
  assert.deepEqual(seen, [true]); assert.equal(st.moving, true);
  held = true; timers.at(-1)();                    // the settle fires while the pointer is still down: still moving
  assert.equal(st.moving, true);
  held = false; timers.at(-1)();
  assert.deepEqual(seen, [true, false]); assert.equal(st.moving, false);
});

test("effects 1-3 keep their Settings switches; effect 2 has its own, on by default; effect 4 has none", () => {
  const settings = fs.readFileSync(new URL("../src/Settings.svelte", import.meta.url), "utf8");
  const app = fs.readFileSync(new URL("../src/App.svelte", import.meta.url), "utf8");
  for (const k of ["traffic", "boot", "linkstate"]) assert.match(settings, new RegExp(`\\["${k}", "`), k);
  assert.match(app, /const FX = \{ traffic: true, boot: true, linkstate: true,/);
  assert.ok(!/\["path", "/.test(settings));
  assert.match(app, /\/lab\/traffic\?dir=1/);                               // the real counters, both ways
});

test("review 4: a pause mid-resize, mid-band or between another user's steps keeps the canvas still", () => {
  assert.equal(heldStill({ kind: "resize" }, {}), true);
  assert.equal(heldStill({ kind: "lineend" }, {}), true);
  assert.equal(heldStill({ kind: "band" }, {}), true);
  assert.equal(heldStill({ kind: "items", moved: true }, {}), true);
  assert.equal(heldStill({ kind: "items", moved: false }, {}), false);         // a press that has not moved yet
  assert.equal(heldStill(null, { "n:3": { left: 1, top: 2 } }), true);         // another user's live drag
  assert.equal(heldStill(null, {}), false);
});

test("review 4: in a cable, the up/down shape is painted last of the middle marks (after the spark, the recording mark and the badge)", () => {
  const i = (re) => canvas.search(re);
  const pulse = i(/\{#if pulses\[l\.id\] && !gone\("pulse"\)\}/);
  for (const re of [/<g class="spark"/, /<g class="rec"/, /\{#if lk\.badge\}<text class="badge"/]) assert.ok(i(re) > 0 && i(re) < pulse, String(re));
});

test("review 5: only the canvas's own lost capture ends a gesture, at the last position seen; mid-drag traffic answers are held", () => {
  assert.match(canvas, /onlostpointercapture=\{lost\}/);
  assert.match(canvas, /function lost\(e\) \{ if \(e\.target === svg && drag\) up\(e, drag\.last\); \}/);
  assert.match(canvas, /drag\.last = p;/);
  assert.match(canvas, /\$effect\(\(\) => \{ const t = traffic; if \(!moving\) trafficSeen = t; \}\);/);
  assert.match(canvas, /const f = flowOf\(l, trafficSeen\)/);
  assert.doesNotMatch(canvas, /\.(?:link\.suspended \.wire|spark \.bolt|rec [^{]*) \{[^}]*animation/);      // a stopped or recorded cable says it by its shape, still
});

// ---------------------------------------------------------------- effects 5-8
import { portStates, memLevel, newsOf, changedBy, whoMarks, MEM_WARN, stillBooting, bootCutoff as cutoffOf } from "../src/lib/effects.js";
import { ordered } from "../src/lib/poll.js";

test("effect 5: each device end is up (carrier), off (no running device) or pulled; a network end has no port", () => {
  const links = [{ id: 1, a: { node: 1, iface: 0 }, b: { node: 2, iface: 0 } }, { id: 2, a: { node: 3, iface: 1 }, b: { network: 7 } }];
  const rt = { "1:0": { link: { end: "a", disconnected: { a: true, b: false } } }, "2:0": { link: { end: "b", disconnected: { a: true, b: false } } } };
  assert.deepEqual(portStates(links, rt, new Set([1, 2])), { "1:0": "pulled", "2:0": "up", "3:1": "off" });
});

test("effect 6: the working set (not the page cache) against the device's own wall: warn from 85 %, critical from 95 %", () => {
  assert.equal(memLevel({ mem_mb: 900 }), null);                                           // no wall: nothing
  assert.equal(memLevel({ wall_mb: 1024 }), null);                                          // no working set: nothing
  assert.equal(memLevel({ wall_mb: 1024, wall_used_mb: 800, mem_mb: 1020 }), null);         // cache at the wall is not a warning
  assert.equal(memLevel({ wall_mb: 1024, wall_used_mb: 900, mem_mb: 100 }).level, "warn");   // 88 % of the wall, whatever mem_mb says
  assert.deepEqual(memLevel({ wall_mb: 1024, wall_used_mb: 1000 }), { f: 1000 / 1024, level: "crit", used: 1000, wall: 1024 });
  assert.equal(MEM_WARN, 0.85);
});

test("effect 7: console news is what grew past what this viewer saw in the same boot", () => {
  const lab = { 1: { template: "vios" }, 2: { template: "iol" } }, T = 1_000_000_000_000;
  const row = (bytes, up) => ({ console_next: bytes, uptime_s: up });
  const a = newsOf({ 1: row(500, 100), 2: row(80, 50) }, {}, lab, { at: T });
  assert.equal(a.news.size, 0);                                                              // first sight: silent
  assert.deepEqual(a.seen["1:vios"], [T / 1000 - 100, 500, T, 0]);
  const b = newsOf({ 1: row(900, 103), 2: row(80, 53) }, a.seen, lab, { at: T + 3000 });
  assert.deepEqual([...b.news], [1]);                                                        // grew in the same boot: news
  assert.equal(newsOf({ 9: row(5, 1) }, {}, lab, { at: T }).news.size, 0);                   // a device the lab no longer has
});

test("effect 7: a start is never news (booting, a smaller record, or a new start time with a larger record)", () => {
  const lab = { 1: { template: "vios" } }, T = 1_000_000_000_000, row = (bytes, up) => ({ console_next: bytes, uptime_s: up });
  const s0 = newsOf({ 1: row(500, 100) }, {}, lab, { at: T }).seen;
  const boot = newsOf({ 1: row(4000, 103) }, s0, lab, { at: T + 3000, booting: new Set([1]) });
  assert.equal(boot.news.size, 0); assert.equal(boot.seen["1:vios"][1], 4000);                // booting: seen follows the record
  const again = newsOf({ 1: row(9000, 20) }, s0, lab, { at: T + 60000 });                     // restarted, record kept and larger
  assert.equal(again.news.size, 0); assert.equal(again.seen["1:vios"][1], 9000);
  const smaller = newsOf({ 1: row(200, null) }, s0, lab, { at: T + 3000 });                   // no uptime, smaller record
  assert.equal(smaller.news.size, 0); assert.equal(smaller.seen["1:vios"][1], 200);
  const read = newsOf({ 1: row(700, 103) }, s0, lab, { at: T + 3000, follow: new Set([1]) });  // a console being read
  assert.equal(read.news.size, 0); assert.equal(read.seen["1:vios"][1], 700);
});

test("effect 7: an answer older than what is seen neither lowers seen nor marks", () => {
  const lab = { 1: { template: "vios" } }, T = 1_000_000_000_000, row = (bytes, up) => ({ console_next: bytes, uptime_s: up });
  const opened = { "1:vios": [T / 1000 - 100, 900, T + 6000, 0] };                               // console opened at 900 bytes
  const late = newsOf({ 1: row(500, 103) }, opened, lab, { at: T + 3000 });                   // an earlier poll's answer, late
  assert.equal(late.news.size, 0); assert.deepEqual(late.seen, opened);
  const next = newsOf({ 1: row(900, 109) }, late.seen, lab, { at: T + 9000 });
  assert.equal(next.news.size, 0);                                                           // no false mark after it
});

test("effect 8: what another user changed, on which items; the viewer's own operations are not marked", () => {
  assert.deepEqual(changedBy({ op: "move", node: 3, left: 1, top: 2 }), { keys: ["n:3"], what: "moved" });
  assert.deepEqual(changedBy({ op: "move_many", items: [{ kind: "node", id: 1 }, { kind: "network", id: 7 }] }).keys, ["n:1", "w:7"]);
  assert.deepEqual(changedBy({ op: "link", a: { node: 1 }, b: { node: 2 } }), { keys: ["n:1", "n:2"], what: "cabled" });
  assert.deepEqual(changedBy({ op: "set_node", id: 4 }), { keys: ["n:4"], what: "changed" });   // the title adds the name once
  assert.equal(changedBy({ op: "move", node: 3 }, true), null);
  assert.equal(changedBy({ op: "state", node: 3 }), null);
});

test("effects 5-7 have their Settings switches, on by default; 8 follows sharing; each is drawn behind its switch with its shape", () => {
  const settings = fs.readFileSync(new URL("../src/Settings.svelte", import.meta.url), "utf8");
  const app = fs.readFileSync(new URL("../src/App.svelte", import.meta.url), "utf8");
  for (const k of ["ports", "memwall", "news"]) assert.match(settings, new RegExp(`\\["${k}", "`), k);
  assert.match(app, /const FX = \{[^}]*ports: true, memwall: true, news: true/);
  assert.match(app, /if \(presence\.length < 2\) return;\s+\/\/ on when the lab is shared/);
  assert.doesNotMatch(app, /\/v1\/labs\//);                                                // no second poll: the /lab rows
  assert.match(app, /pollLab = ordered\(get, \(r, t\) => \{ if \(here\(\)\) \{ runtime = r; rowsAt = t; calm = calmOf\(calm, r\?\.nodes\); \} \}\);/);   // answers in order, none waits
  assert.doesNotMatch(app, /polling/);
  // round 2 item 7: a console in a window of its own counts as read only while that window is open; a telnet handoff for
  // one poll only. A graphical console opens in the side (L6b: the screen pane), read like any console shown there
  assert.match(app, /const reading = \(id, o\) => \(o\.w \? !o\.w\.closed && !!st\?\.running\?\.has\(id\) : rowsAt <= o\.at \+ POLL_MS\);/);
  assert.match(app, /if \(k === "screen" && mode === "console"\) mode = "screen";/);
  assert.doesNotMatch(app, /HTML5 console/);
  assert.match(app, /filter\(\(\[id, o\]\) => reading\(id, o\)\)\.map\(\(\[id\]\) => id\)/);
  assert.match(app, /memLevel\(n\)/);
  assert.match(app, /if \(mode === "console"\) markSeen\(/);                               // opening a console clears its news
  assert.match(canvas, /\{#if fx\.memwall !== false && mem\[n\.id\]\}/);
  assert.match(canvas, /\{#if fx\.news !== false && news\.has\(Number\(n\.id\)\)\}/);
  assert.match(canvas, /fx\.ports !== false/);
  assert.match(canvas, /\{@render who\(deviceItem\(/);                                             // while things move too (owner 12-26)
  assert.match(canvas, /=== "pulled"\}/);                                                       // only a pulled end is marked, by a cross: a green dot on
  assert.match(canvas, /<path d="M-3\.6,-3\.6 L3\.6,3\.6/);                                     // every working port was noise (Duet, 2026-12-19)
  assert.match(canvas, /\{#if m\.level === "crit"\}! \{\/if\}\{Math\.round\(m\.f \* 100\)\} %/);     // the figure in words, "!" when critical
  // review item 8: the marks' titles can show, the device's label says what they say, the news mark is pointer only with
  // a real target, and no mark takes a click while a cable or a shape is being drawn
  assert.match(canvas, /\.port, \.other \{ pointer-events: visiblePainted; \}/);
  assert.match(canvas, /\.linking \.port, \.linking \.other, \.linking \.memw, \.linking \.news \{ pointer-events: none; \}/);
  assert.match(canvas, /aria-label="\{n\.name\}, device, \{LABEL\[s\]\}\{[^}]*", new console output"[^}]*\}\{[^}]*memory \$\{Math\.round\(mem\[n\.id\]\.f \* 100\)\} % of its limit/);
  assert.match(canvas, /class="news" data-news [^>]*aria-hidden="true"/);
  assert.doesNotMatch(canvas, /class="news"[^>]*tabindex/);
  assert.match(canvas, /<rect class="mark-hit" x="-12" y="-12" width="24" height="24">/);                                    // reduced motion: shown its 3 s
});

test("the pause rule covers every animation the canvas has (a new one must be added to it)", () => {
  const rule = /\.wrap\[data-moving\] :is\(([^)]*)\)/.exec(canvas)[1].split(",").map((r) => r.trim()).filter(Boolean);
  const css = canvas.slice(canvas.indexOf("<style>"), canvas.indexOf("</style>"));
  // every `selector { body }` block, @media ones included; @keyframes bodies are not rules
  const blocks = [], re = /([^{}]+)\{([^{}]*)\}/g;
  for (const m of css.replace(/@keyframes[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}/g, "").replace(/\/\*[\s\S]*?\*\//g, "").replace(/@media[^{]*\{/g, "").matchAll(re))
    blocks.push([m[1].trim(), m[2]]);
  const animated = blocks.filter(([, body]) => /(^|;|\s)animation(-name)?\s*:\s*(?!none\b)[^;]+/.test(body)).flatMap(([sel]) => sel.split(",").map((x) => x.trim()));
  assert.ok(animated.length >= 7, `found only ${animated.length} animated selectors`);
  // the rule must name the element itself (exact, or a compound such as ".ring" for ".ring.turn"); a descendant is not it
  for (const one of animated) assert.ok(rule.some((r) => one === r || one.startsWith(r + ".")), `${one} animates but the moving flag does not pause it`);
});

test("effect 7: a member's device stopped and started (smaller record, then growth) has no news until it is ready or past its cutoff", () => {
  const lab = { 1: { template: "vios", type: "qemu" } }, T = 1_000_000_000_000;
  const step = (seen, row, dt) => {   // one poll: booting is decided by the same rule the app uses
    const booting = new Set(row.status === 2 && stillBooting(row, "qemu", undefined) ? [1] : []);
    return newsOf({ 1: row }, seen, lab, { at: T + dt, booting });
  };
  let r = step({}, { status: 2, uptime_s: 900, boot_s: 40, console_next: 5000 }, 0);            // running, first sight
  r = step(r.seen, { status: 0, uptime_s: null, boot_s: null, console_next: 5000 }, 3000);       // stopped
  assert.equal(r.news.size, 0);
  r = step(r.seen, { status: 2, uptime_s: 2, boot_s: null, console_next: 300 }, 6000);           // started: a smaller record
  assert.equal(r.news.size, 0);
  r = step(r.seen, { status: 2, uptime_s: 5, boot_s: null, console_next: 2600 }, 9000);          // booting, printing
  assert.equal(r.news.size, 0);
  r = step(r.seen, { status: 2, uptime_s: 41, boot_s: 39, console_next: 4100 }, 45000);          // ready: what it printed to get there
  assert.equal(r.news.size, 0);
  r = step(r.seen, { status: 2, uptime_s: 44, boot_s: 39, console_next: 4200 }, 48000);          // after: news
  assert.deepEqual([...r.news], [1]);
  // no boot_s ever: past the cutoff it is no longer booting, the answer after is the baseline, then growth is news
  let c = step({}, { status: 2, uptime_s: 2, boot_s: null, console_next: 100 }, 0);
  const late = cutoffOf(undefined) + 5;
  c = step(c.seen, { status: 2, uptime_s: late - 8, boot_s: null, console_next: 800 }, (late - 10) * 1000);   // still under the cutoff
  c = step(c.seen, { status: 2, uptime_s: late, boot_s: null, console_next: 900 }, (late - 2) * 1000);        // past it: the baseline
  assert.equal(c.news.size, 0);
  c = step(c.seen, { status: 2, uptime_s: late + 3, boot_s: null, console_next: 950 }, (late + 1) * 1000);
  assert.deepEqual([...c.news], [1]);
});

test("effect 7: an uptime a few seconds stale does not reset seen; a real restart does", () => {
  const lab = { 1: { template: "iol" } }, T = 1_000_000_000_000, row = (bytes, up) => ({ console_next: bytes, uptime_s: up });
  const s0 = newsOf({ 1: row(500, 600) }, {}, lab, { at: T }).seen;
  const stale = newsOf({ 1: row(900, 591) }, s0, lab, { at: T + 3000 });                          // 12 s behind
  assert.deepEqual([...stale.news], [1]); assert.equal(stale.seen["1:iol"][1], 500);
  const restarted = newsOf({ 1: row(900, 30) }, s0, lab, { at: T + 600000 });                     // started 10 min later
  assert.equal(restarted.news.size, 0); assert.equal(restarted.seen["1:iol"][1], 900);
});

test("the state poll: a hung request does not stop the next one, and a late answer never replaces a newer one", async () => {
  const got = [], pending = [];
  let clock = 1000;
  const get = (path, opts) => new Promise((ok) => pending.push({ ok, path, signal: opts?.signal }));
  const poll = ordered(get, (v, t) => got.push([v, t]), { now: () => clock });
  const first = poll("/lab");                         // hangs
  clock = 4000; const second = poll("/lab");          // the next poll still goes out
  assert.equal(pending.length, 2);
  assert.ok(pending[0].signal, "each request carries a give-up signal");
  pending[1].ok("new"); await second;
  pending[0].ok("old"); await first;                  // the hung one answers late
  assert.deepEqual(got, [["new", 4000]]);
});

test("effect 7: a record still being read keeps the mark it had, and gives none (12-20: the service says no length meanwhile)", async () => {
  const { newsOf } = await import("../src/lib/effects.js");
  const lab = { 1: { template: "vpcs" }, 2: { template: "vpcs" } }, wait = { uptime_s: 100 };
  assert.deepEqual([...newsOf({ 1: wait, 2: wait }, {}, lab, { at: 1, had: new Set([1]) }).news], [1]);
  assert.deepEqual(newsOf({ 1: wait }, {}, lab, { at: 1 }).seen, {});
  assert.equal(newsOf({ 1: {} }, {}, lab, { at: 1, had: new Set([1]) }).news.size, 0, "a stopped device has no mark");
});

test("effect 7: what was read just before the console was closed is no news (owner 12-20): its count comes with a later report", async () => {
  const { newsOf } = await import("../src/lib/effects.js");
  const lab = { 1: { template: "viosl2" } }, T = 1e9;
  const look = (seen, s, report, bytes, follow = []) => newsOf({ 1: { console_next: bytes, uptime_s: 100 + s, report_at: report, said_at: s } }, seen, lab, { at: T + s * 1000, follow: new Set(follow) });
  const none = (r, why) => { assert.equal(r.news.size, 0, why); return r.seen; }, marked = (r, why) => assert.deepEqual([...r.news], [1], why);
  const open = look(look({}, 0, 0, 400).seen, 9, 8, 500, [1]).seen;             // shown in the side; closed at 11
  let seen = none(look(open, 12, 9.5, 500));                                    // a report made before he read the last lines (review)
  seen = none(look(seen, 15, 14, 900), "what was read is marked as new");
  none(look(seen, 18, 14, 900));
  marked(look(seen, 25, 24, 950), "a message after that is news");
  none(look(open, 21, 19, 900), "a quiet machine: the next report is 10 s later");
  marked(look(JSON.parse(JSON.stringify(open)), 500, 499, 950), "the page opened again much later: what came meanwhile is news");
  // open while its record is being read (no length yet), closed before it came
  const blind = newsOf({ 1: { uptime_s: 109, report_at: 8, said_at: 9 } }, look({}, 0, 0, 400).seen, lab, { at: T + 9000, follow: new Set([1]) }).seen;
  none(look(blind, 15, 14, 900));
  // a service that does not say the times: as before
  const old = newsOf({ 1: { console_next: 500, uptime_s: 100 } }, {}, lab, { at: T, follow: new Set([1]) });
  assert.deepEqual([...newsOf({ 1: { console_next: 600, uptime_s: 103 } }, old.seen, lab, { at: T + 3000 }).news], [1]);
});

test("a device whose console waits at a login or shell prompt is no longer booting (owner 12-24: an Ubuntu at its login showed Booting)", () => {
  assert.equal(stillBooting({ uptime_s: 30 }, "qemu", undefined), true, "no ready line and no prompt yet: the time decides");
  assert.equal(stillBooting({ uptime_s: 30, prompt: 1 }, "qemu", undefined), false);
  assert.equal(stillBooting({ uptime_s: 30, prompt: 1 }, "qemu", 400), false, "also where its last boot took long");
});

test("a device with no readiness line is booted once its CPU went quiet (owner 12-24: an Ubuntu on a graphical console at its login after 9 s showed Booting for 2 minutes)", async () => {
  const { calmOf, CALM_S, CALM_PCT } = await import("../src/lib/effects.js");
  assert.equal(stillBooting({ uptime_s: 20 }, "qemu", undefined, CALM_S), false);
  assert.equal(stillBooting({ uptime_s: 20 }, "qemu", undefined, CALM_S - 1), true, "quiet for a moment only");
  let c = calmOf({}, [{ id: 1, cpu_pct: 156 }, { id: 2, cpu_pct: 4 }], 1000);
  assert.deepEqual(c, { 2: 1000 });
  c = calmOf(c, [{ id: 1, cpu_pct: 4.6 }, { id: 2, cpu_pct: 3 }], 4000);
  assert.deepEqual(c, { 1: 4000, 2: 1000 }, "quiet since the first quiet reading");
  c = calmOf(c, [{ id: 1, cpu_pct: CALM_PCT + 50 }, { id: 2 }], 7000);
  assert.deepEqual(c, {}, "busy again, or no reading: not quiet");
});

test("who moves a device is said while it moves, one mark an item (owner 12-26: the name came only when it was let go)", () => {
  const col = (u) => `#${u}`, sel = { 7: { user: "moh", sel: ["n:1", "w:2"] }, 8: { user: "ana", sel: ["n:1"] }, 9: { user: "moh", sel: ["n:1"] } };
  assert.deepEqual(whoMarks({}, {}, sel, col), { "n:1": { users: ["moh", "ana"], color: "#moh", text: "moh, ana" }, "w:2": { users: ["moh"], color: "#moh", text: "moh" } });
  const changes = { "n:1": { user: "ana", what: "changed", color: "#c", at: 1 } };
  assert.equal(whoMarks({}, changes, sel, col)["n:1"].text, "ana · changed");
  assert.equal(whoMarks({ 7: { user: "moh", at: { "n:1": { left: 1, top: 2 } } } }, changes, sel, col)["n:1"].text, "moh · moving");
  assert.doesNotMatch(canvas, /others: "remove"/, "never taken away while things move");
});

test("another person's name never lies on the device's own name, wherever that stands (owner 12-26)", async () => {
  const { whoSpot, wordsBox, plate, deviceItem, NAMED } = await import("../src/lib/labels.js");
  const edges = { x0: 15, x1: 81, y0: -1, y1: 65 }, hit = (p, b) => p.x < b.x1 && p.x + p.width > b.x0 && p.y < b.y1 && p.y + p.height > b.y0;
  for (const name of ["r2", "a-device-with-a-very-long-name-indeed"]) for (const k of [NAMED, 0.3, 0.2]) for (const text of ["moh · moving", "a.long.user@univ.example · duplicated"])
    for (const [side, name_at] of [["below"], ["above"], ["left"], ["right"], ["below", "0,-85"], ["below", "60,-30"], ["below", "0,30"], ["below", "0,-24"]]) for (const words of ["", "Failed: no space left"]) {
      const it = deviceItem({ id: 1, name, name_at }, edges, 0, 0), s = whoSpot(it, side, k, text, words);
      assert.ok(!hit(plate(text, s, s.size), wordsBox(it, side, k, words)), `${name} ${k} ${text} ${side} ${name_at || ""} ${words}`);
    }
  const it = deviceItem({ id: 1, name: "r2" }, edges, 0, 0), over = whoSpot(it, "below", NAMED, "moh");
  assert.ok(over.y < 0, "over the device while its name is under it");
  assert.ok(whoSpot(it, "below", NAMED, "moh", "", [{ x0: 0, x1: 96, y0: -40, y1: -5 }]).a !== "middle", "and beside it when another name is there");
  const ring = [[0, 96, -40, -5], [0, 96, 66, 110], [85, 300, 0, 60], [-200, 10, 0, 60]].map(([x0, x1, y0, y1]) => ({ x0, x1, y0, y1 }));
  for (const k of [NAMED, 0.2]) { const s = whoSpot(it, "below", k, "moh · moving", "", ring), p = plate("moh · moving", s, s.size); assert.ok(![...ring, wordsBox(it, "below", k)].some((b) => hit(p, b)), "names all round: it goes further out"); }
});
