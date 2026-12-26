// The canvas effects (owner 12-02, docs/briefs/effects-proposal.md), as plain logic so node --test covers it.

// Effect 4: the layer-2 path of one cable: the networks it reaches and every cable and device on them. A cable between
// two devices is its own path. -> { links, nets, nodes } as Sets of string ids, or null for an unknown cable.
export function cablePathOf(id, links = []) {
  const l = links.find((x) => String(x.id) === String(id));
  if (!l) return null;
  const out = { links: new Set([String(l.id)]), nets: new Set(), nodes: new Set() };
  const add = (x) => { out.links.add(String(x.id)); for (const e of [x.a, x.b]) if (e?.node !== undefined) out.nodes.add(String(e.node)); };
  add(l);
  for (const e of [l.a, l.b]) if (e?.network !== undefined) out.nets.add(String(e.network));
  for (const x of links) if ([x.a, x.b].some((e) => e?.network !== undefined && out.nets.has(String(e.network)))) add(x);
  return out;
}

// Effect 3: how full the start-progress ring is. boot = { since (ms, when this start began), expect (s, the device's last
// measured boot) }. Known: f grows to 0.95 at the expected time and stays there until the device is ready (never a full
// ring for a device that is late). Unknown (a first boot): { known: false }, an open turning arc.
export function bootRing(boot, now = Date.now()) {
  const exp = Number(boot?.expect), since = Number(boot?.since);
  if (!(exp > 0) || !(since > 0)) return { known: false, f: 0 };
  return { known: true, f: Math.max(0.03, Math.min(0.95, (now - since) / (exp * 1000))) };
}

// Effect 3's data: for each booting device, when this start began and how long its last boot took. memo = { "id:template":
// boot_s } (memoKey) from earlier boots (the server reports boot_s once a device is ready). since only ever moves later:
// a /lab row can be up to a poll old, or still the previous process's (an hour-long uptime), and the next fresh row wins
// (review 3). A device that is not running yet (busy) starts now. started = Map id -> ms, kept by the caller.
export const memoKey = (id, node) => `${id}:${node?.template || ""}`;
export function bootsOf(booting, runtimeNodes = [], memo = {}, started = new Map(), now = Date.now(), running = null, nodes = {}) {
  const out = {};
  for (const id of booting) {
    const r = runtimeNodes.find((n) => n.id === id);
    const fresh = running && !running.has(id) ? now : r?.uptime_s != null ? now - r.uptime_s * 1000 : now;
    started.set(id, Math.max(started.get(id) ?? -Infinity, fresh));
    out[id] = { since: started.get(id), expect: memo[memoKey(id, nodes[String(id)])] || null };
  }
  for (const id of [...started.keys()]) if (!booting.has(id)) started.delete(id);
  return out;
}

// How long a running device without a measured boot still counts as booting: at least 2 minutes, or 1.5 times its last
// boot (a 300 s device keeps its ring to the end; review 3; boot_s is measured up to 1800 s, auto.py).
export const bootCutoff = (expect) => Math.max(120, 1.5 * (Number(expect) || 0));

// Only the boot times of devices this lab still has, under their template (a reused id with another template starts
// clean; review 3).
export function pruneBoots(memo = {}, nodes = {}) {
  const keep = new Set(Object.entries(nodes).map(([id, n]) => memoKey(id, n)));
  return Object.fromEntries(Object.entries(memo).filter(([k]) => keep.has(k)));
}

// Effect 2: a cable's up state from its runtime row: true, false, or unknown (a device not running reports up: None).
// nextPulse(before, now) -> { keep, pulse }: an unknown value forgets the baseline, so the next known one is silent; only a
// known change pulses (review 3: opening a lab, or a device stopping or starting, no longer pulses every cable).
// A cable stopped or pulled with the link verbs is down whatever its ports say (live run 12-03: "Stop traffic" leaves the
// ports up, so the effect never showed for the one way a user takes a cable down).
export const upOf = (rt) => {
  if (!rt) return undefined;
  if (rt.link?.state && rt.link.state !== "up") return false;
  return typeof rt.up === "boolean" ? rt.up : undefined;
};
export function nextPulse(before, now) {
  if (now === undefined) return { keep: undefined, pulse: null };
  if (before === undefined || before === now) return { keep: now, pulse: null };
  return { keep: now, pulse: now ? "up" : "down" };
}

// "Still while moving" (owner 12-02): effects are for steady watching. While anything on the canvas moves (a drag of any
// item, panning, zooming, band selection, another user's live drag), no effect is drawn, computed or ticking. stir() on
// every movement; still() fires `settle` ms after the last one (so a series of small drags does not flicker), and not
// while a pointer is still held (held() says so). Timers are injected for the tests.
export function stillness(onChange, { settle = 150, held = () => false, setT = setTimeout, clearT = clearTimeout } = {}) {
  let moving = false, t = null;
  const done = () => { t = null; if (held()) { t = setT(done, settle); return; } if (moving) { moving = false; onChange(false); } };
  return {
    stir() { if (!moving) { moving = true; onChange(true); } if (t) clearT(t); t = setT(done, settle); },
    get moving() { return moving; },
    stop() { if (t) clearT(t); t = null; },
  };
}

// Whether the canvas is still "moving" when the settle timer fires (review 4): an item drag that moved, a band, a resize or
// a line end being dragged (they never set moved), or another user's live drag (remotePos empties on their drop, or 2 s
// after their last step), so a pause mid-gesture or the gaps between remote steps do not bring the effects back.
export function heldStill(drag, remotePos) {
  return !!(drag && (drag.moved || ["band", "resize", "lineend"].includes(drag.kind))) || Object.keys(remotePos || {}).length > 0;
}

// ---------------------------------------------------------------- effects 5-8 (owner 12-02: "build all four, enhanced")

// Effect 5: each device end of a cable: "up" (its device runs and the cable is plugged in: carrier), "off" (no running
// device behind it), "pulled" (the cable is pulled at that end). From the runtime rows (/lab: link.end, link.disconnected)
// and the device's state; a network end has no port. A port shut down inside the device's own config is not shown:
// knowing it would mean reading device configs, which twinax never does. -> { "node:iface": state }
export function portStates(links = [], rtLinks = {}, running = new Set()) {
  const out = {};
  for (const l of links)
    for (const e of [l.a, l.b]) {
      if (e?.node === undefined) continue;
      const k = `${e.node}:${e.iface}`, row = rtLinks[k], end = row?.link?.end;
      out[k] = end && row.link.disconnected?.[end] ? "pulled" : running.has(Number(e.node)) ? "up" : "off";
    }
  return out;
}

// Effect 6: a device's working set against its own memory wall, from the /lab row it already polls: wall_mb = the lower of
// its cgroup's memory.high and memory.max (or its agent's), wall_used_mb = memory.current of the same cgroup less its
// inactive file cache. Page cache is left out on purpose: under cgroup v2 the kernel lets cache grow up to the wall and
// drops it there, so memory.current sitting at the wall says nothing; the working set is what cannot be dropped. Warn
// from 85 %: under 15 % of the wall is then left for the cache the guest's disk needs and for a burst (a table, a
// reload), and a burst that reaches the wall makes the kernel reclaim the guest's own memory (it slows, and at
// memory.high it is throttled); at memory.max it is killed. Critical from 95 %. A missing figure: nothing.
// -> null | { f, level: "warn" | "crit", used, wall }
export const MEM_WARN = 0.85, MEM_CRIT = 0.95;
export function memLevel(row) {
  const used = Number(row?.wall_used_mb), wall = Number(row?.wall_mb);
  if (!(wall > 0) || !(used >= 0) || row?.wall_used_mb == null) return null;
  const f = used / wall;
  return f < MEM_WARN ? null : { f: Math.min(1, f), level: f >= MEM_CRIT ? "crit" : "warn", used: Math.round(used), wall: Math.round(wall) };
}

// A running device still booting (its start ring and console news follow this): not a device that is ready the moment it
// runs (VPCS, containers), no boot time reported yet (boot_s), and up for less than its cutoff (bootCutoff of what its
// earlier starts took). Members' rows carry uptime_s and boot_s too; a row without uptime is not taken as booting.
export const INSTANT = new Set(["vpcs", "docker"]);
// a console that waits at a prompt (row.prompt: a login, a shell) has booted, whatever time its type usually takes; so has a
// device with no readiness line whose CPU went quiet (calmS: seconds under CALM_PCT): its boot is the busy part (owner 12-24:
// an Ubuntu on a graphical console, at its login after 9 s, showed Booting for 2 minutes; 156 % of a core, then 4 %)
export const CALM_PCT = 20, CALM_S = 8;
export function stillBooting(row, type, memo, calmS = 0) {
  return !INSTANT.has(type) && !!row && !row.boot_s && !row.prompt && !(calmS >= CALM_S) && (row.uptime_s ?? 999) < bootCutoff(memo);
}
// since when each device's CPU has been quiet ({id: ms}), from one /lab answer to the next: a busy or unknown reading ends it
export function calmOf(prev = {}, rows = [], now = Date.now()) {
  const out = {};
  for (const r of rows || []) if (typeof r?.cpu_pct === "number" && r.cpu_pct < CALM_PCT) out[r.id] = prev[r.id] ?? now;
  return out;
}

// Effect 7: a device's console has news when its record (the /lab row's console_next, in bytes) has grown past what this
// viewer has seen in the same boot. seen = { "id:template": [boot, bytes, at, settle, read] }, kept per lab in this browser:
// boot = when the device started (the answer's time less its uptime_s; null when the row has none), at = when the
// answer that set it was asked for, settle = 1 when seen was last moved by a boot (the answer after a boot ends is one
// more baseline: what a device prints as it becomes ready is still its start), read = the service's time (said_at) when the
// console was last seen open, until a report made CLOSED_S after it has counted what was read there.
// Silent, with seen following the record: a first sight, a new boot (the record got smaller, or the start time moved by
// more than BOOT_SLACK_S, which also absorbs a member's uptime being a few seconds stale), a device booting, the answer
// right after its boot, and a console being read (`follow`: shown in the drawer, or opened from this page in its own
// window). An answer older than what seen holds changes nothing (it can neither lower seen nor mark).
// -> { news: Set of ids, seen }
export const BOOT_SLACK_S = 30, CLOSED_S = 5, LATE_S = 30;       // the last two: seconds of the service's own clock
export function newsOf(rows = {}, seen = {}, labNodes = {}, { at = 0, booting = new Set(), follow = new Set(), had = new Set() } = {}) {
  const news = new Set(), next = { ...seen };
  for (const [id, r] of Object.entries(rows)) {
    const bytes = Number(r?.console_next), nid = Number(id), rep = Number.isFinite(r?.report_at) ? r.report_at : null, said = rep != null && Number.isFinite(r.said_at) ? r.said_at : null;
    if (r?.console_next == null && r?.uptime_s != null && had.has(nid) && labNodes[String(id)]) news.add(nid);   // running, its record being read: its mark stays meanwhile
    if (r?.console_next == null && said != null && follow.has(nid) && labNodes[String(id)]) { const k = memoKey(id, labNodes[String(id)]); if (Array.isArray(next[k])) next[k] = [...next[k].slice(0, 4), said]; }
    if (r?.console_next == null || !Number.isFinite(bytes) || !labNodes[String(id)]) continue;
    const k = memoKey(id, labNodes[String(id)]), up = Number(r.uptime_s);
    const boot = r.uptime_s != null && Number.isFinite(up) ? Math.round(at / 1000 - up) : null;
    const prev = Array.isArray(next[k]) && next[k].length >= 3 ? next[k] : null;    // an older memo form starts again silently
    if (prev && prev[2] > at) continue;                                              // an answer older than what is seen
    const newBoot = prev && (bytes < prev[1] || (boot != null && prev[0] != null && Math.abs(boot - prev[0]) > BOOT_SLACK_S));
    const starting = booting.has(nid) || newBoot;
    if (!prev || starting || prev[3] || follow.has(nid)) { next[k] = [boot ?? prev?.[0] ?? null, bytes, at, starting ? 1 : 0, ...(follow.has(nid) && said != null ? [said] : [])]; continue; }
    if (prev[4] != null && rep != null && rep - prev[4] < LATE_S) {      // just closed: what was read is counted by a report made after it was closed,
      next[k] = [boot ?? prev[0], bytes, at, 0, ...(rep < prev[4] + CLOSED_S ? [prev[4]] : [])];   // at most one poll after it was last seen open
      continue;
    }
    if (bytes > prev[1]) news.add(nid);
    if (prev[0] == null && boot != null) next[k] = [boot, prev[1], prev[2], 0];
  }
  return { news, seen: next };
}

// One mark an item for the other people in the lab: who drags it now, else what someone just changed, else who has it selected.
// drags: { client: { user, at: { key: place } } }, selected: { client: { user, sel: [key] } }, changes: { key: { user, what, color } }
export function whoMarks(drags = {}, changes = {}, selected = {}, colorOf = () => "") {
  const out = {};
  for (const { user, sel } of Object.values(selected)) for (const k of sel) {
    const m = (out[k] ||= { users: [], color: colorOf(user), text: "" });
    if (!m.users.includes(user)) { m.users.push(user); m.text = m.users.join(", "); }
  }
  for (const [k, c] of Object.entries(changes)) out[k] = { users: [c.user], color: c.color, what: c.what, text: `${c.user} · ${c.what}` };
  for (const { user, at } of Object.values(drags)) for (const k of Object.keys(at)) out[k] = { users: [user], color: colorOf(user), text: `${user} · moving` };
  return out;
}

// Effect 8: what another user's operation changed, in words, and on which items ("n:3", "w:7", "l:12" or "t:2").
// -> { keys, what } or null for an operation that changes nothing drawn (or the viewer's own).
export function changedBy(op = {}, byMe = false) {
  if (byMe || !op) return null;
  switch (op.op) {
    case "move": return op.node !== undefined ? { keys: [`n:${op.node}`], what: "moved" } : op.network !== undefined ? { keys: [`w:${op.network}`], what: "moved" } : null;
    case "move_many": return { keys: (op.items || []).map((i) => `${i.kind === "network" ? "w" : "n"}:${i.id}`), what: "moved" };
    case "set_node": return { keys: [`n:${op.id}`], what: "changed" };
    case "add_node": return { keys: (op.ids || []).map((i) => `n:${i}`), what: "added" };
    case "duplicate": return { keys: [`n:${op.node ?? op.id}`], what: "duplicated" };
    case "link": return { keys: [op.a?.node, op.b?.node].filter((x) => x !== undefined).map((i) => `n:${i}`), what: "cabled" };
    case "attach": case "detach": return { keys: [`n:${op.node}`], what: op.op === "attach" ? "cabled" : "uncabled" };
    case "set_network": case "add_network": return op.id !== undefined ? { keys: [`w:${op.id}`], what: op.op === "add_network" ? "added" : "changed" } : null;
    case "set_text": case "add_text": return op.id !== undefined ? { keys: [`t:${op.id}`], what: op.op === "add_text" ? "drew" : "edited" } : null;
    default: return null;
  }
}
