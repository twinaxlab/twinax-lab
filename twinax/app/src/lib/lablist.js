// The lab as two lists, beside its topology (the owner's pick of 2026-12-19): one row per device, one per cable. Plain data,
// so the filter, the order and what "needs attention" means are tested without a page.
import { deviceState, LABEL, underName, whyNot } from "./devstate.js";
import { rtOf, stateOf as linkState } from "./linkverbs.js";
import { NONE } from "./format.js";
const byName = (a, b) => String(a).localeCompare(String(b), undefined, { numeric: true });
export const STEP = 100;                                  // rows drawn at a time; more as the list is scrolled

export function deviceRows(lab, live, rt = {}, { type = () => "", where = () => "", wired = () => 0 } = {}) {
  return Object.values(lab?.nodes || {}).map((n) => {
    const st = deviceState(live, n.id), up = ["running", "booting"].includes(st.name), r = up ? rt[n.id] || {} : {};
    return { id: Number(n.id), node: n, name: n.name, type: type(n), state: st.name, label: (["stopped", "ended"].includes(st.name) && underName(st)) || LABEL[st.name], why: whyNot(st), up: r.uptime_s ?? null, cpu: r.cpu_pct == null ? null : Math.round(r.cpu_pct),
      mem: r.mem_mb ?? null, where: up ? where(n) : "", ports: Object.keys(n.interfaces || {}).length, cables: wired(n) };
  });
}
export const attention = (r) => ["failed", "unavailable"].includes(r.state) || !!r.why;      // why: also one that stays off for its image
export const SHOWS = { all: () => true, up: (r) => ["running", "booting", "starting", "stopping"].includes(r.state), bad: attention };

export function cableRows(lab, links, runtime, running = new Set(), late = {}) {
  const waits = (e) => running.has(Number(e.node)) && late[e.node]?.includes(Number(e.iface));
  const end = (e) => (e.node !== undefined ? { name: lab.nodes[String(e.node)]?.name || "", port: lab.nodes[String(e.node)]?.interfaces?.[String(e.iface)]?.name || "", node: Number(e.node) }
    : { name: lab.networks[String(e.network)]?.name || "", port: "", network: Number(e.network) });
  return links.map((l) => {
    const rt = rtOf(runtime, l), s = l.serial ? "up" : linkState(runtime, l), on = [l.a, l.b].every((e) => e.node === undefined || running.has(Number(e.node)));
    const state = s === "disconnected" ? "pulled" : s === "stopped" ? "held" : !on ? "off" : l.serial && (waits(l.a) || waits(l.b)) ? "late" : "up";
    return { id: l.id, link: l, a: end(l.a), b: end(l.b), state, label: { pulled: "Pulled", held: "Traffic stopped", up: "Up", late: "From the next start", off: "Not running" }[state], quality: l.serial ? NONE : qualityText(rt?.quality), capturing: !l.serial && !!(rt?.capturing || (l.b.node !== undefined && rtOf(runtime, { a: l.b })?.capturing)) };
  });
}
// a cable's delay, loss and limit in a few words: "50 ms · 2 %"
export function qualityText(q = {}) {
  const out = [];
  if (+q?.delay_ms) out.push(`${q.delay_ms} ms${+q.jitter_ms ? ` ±${q.jitter_ms}` : ""}`);
  if (+q?.loss_pct) out.push(`${q.loss_pct} %`);
  if (+q?.rate_kbit) out.push(+q.rate_kbit >= 1000 ? `${+(q.rate_kbit / 1000).toFixed(1)} Mbit/s` : `${q.rate_kbit} kbit/s`);
  return out.join(" · ") || NONE;
}

export function sift(rows, q, of) {
  const words = String(q || "").toLowerCase().split(/\s+/).filter(Boolean);
  return words.length ? rows.filter((r) => { const t = of(r).join(" ").toLowerCase(); return words.every((w) => t.includes(w)); }) : rows;
}
export const deviceWords = (r) => [r.name, r.type, r.label, r.where], cableWords = (r) => [r.a.name, r.a.port, r.b.name, r.b.port, r.label, r.quality, r.capturing ? "recording" : ""];
// sorted by one column; a row with nothing to say there is last, whatever the direction
export function order(rows, key, down = false) {
  const val = (r) => (typeof key === "function" ? key(r) : r[key]), none = (v) => v == null || v === "" || v === NONE;
  return [...rows].sort((x, y) => { const a = val(x), b = val(y); return none(a) - none(b) || (none(a) ? 0 : (typeof a === "number" && typeof b === "number" ? a - b : byName(a, b)) * (down ? -1 : 1)) || byName(x.name || x.a?.name, y.name || y.a?.name); });
}
// a click on a row: that row only; with Ctrl or Shift, as in any list
export function pick(sel, ids, id, { ctrl = false, shift = false, from = null } = {}) {
  if (shift && from != null && ids.includes(from)) { const [i, j] = [ids.indexOf(from), ids.indexOf(id)].sort((a, b) => a - b); return ids.slice(i, j + 1); }
  if (ctrl) return sel.includes(id) ? sel.filter((x) => x !== id) : [...sel, id];
  return [id];
}
