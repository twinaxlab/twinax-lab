// Brief L6f: the app's side of the built-in switches, the lab's pictures and the lab's details. Pure helpers, tested in
// test/l6f.test.js. The server checks everything again (l6f_switches.py, l6f_picmaps.py, l6f_labmeta.py): these only
// let a form say what is wrong before anything is sent, in the same words.

export const SWITCH_TYPES = ["ethswitch", "ethhub", "frswitch", "atmswitch"];
export const isSwitch = (n) => SWITCH_TYPES.includes(n?.type);
const SERIAL = new Set(["frswitch", "atmswitch"]);
const PREFIX = { ethswitch: "e", ethhub: "e", frswitch: "s", atmswitch: "a" };
const DEFAULT_PORTS = 8, DEFAULT_SERIAL = 4, MAX_PORTS = 64;

const int = (v) => (/^\s*\d+\s*$/.test(String(v ?? "")) ? Number(String(v).trim()) : NaN);

export function portCount(node) {
  const n = int(SERIAL.has(node?.type) ? node?.serial : node?.ethernet);
  return n > 0 && n <= MAX_PORTS ? n : SERIAL.has(node?.type) ? DEFAULT_SERIAL : DEFAULT_PORTS;
}
export const portName = (node, i) => `${PREFIX[node?.type] || "e"}${i}`;
export const portAttr = (node) => (SERIAL.has(node?.type) ? "serial" : "ethernet");

// ---------------------------------------------------------------- Ethernet switch ports
const vlan = (v, where) => {
  const n = int(v);
  if (!(n >= 1 && n <= 4094)) throw new Error(`${where}: a VLAN is a number from 1 to 4094`);
  return n;
};

export function parseRanges(text, where) {
  const t = String(text ?? "").trim().toLowerCase();
  if (t === "all" || t === "1-4094" || t === "") return [[1, 4094]];
  const out = [];
  for (const part of t.split(",").map((p) => p.trim()).filter(Boolean)) {
    const [a, b] = part.split("-");
    const lo = vlan(a, where), hi = b === undefined ? lo : vlan(b, where);
    if (hi < lo) throw new Error(`${where}: the VLAN range ${part} runs backwards`);
    out.push([lo, hi]);
  }
  out.sort((x, y) => x[0] - y[0]);
  const merged = [];
  for (const [lo, hi] of out) {
    if (merged.length && lo <= merged.at(-1)[1] + 1) merged.at(-1)[1] = Math.max(merged.at(-1)[1], hi);
    else merged.push([lo, hi]);
  }
  return merged;
}
export const rangesText = (rs) => (rs.length === 1 && rs[0][0] === 1 && rs[0][1] === 4094 ? "all" : rs.map(([a, b]) => (a === b ? `${a}` : `${a}-${b}`)).join(","));

// "1=access 10; 2=trunk 10,20 native 1; 3=qinq 100" -> [{mode, vlan, allowed, native}] for ports 0..count-1
export function parsePorts(text, count) {
  const rows = Array.from({ length: count }, () => ({ mode: "access", vlan: 1, allowed: "all", native: 1 }));
  const seen = new Set();
  for (const raw of String(text || "").split(/[;\n]/).map((x) => x.trim()).filter(Boolean)) {
    const m = /^(\d+)\s*=\s*(.*)$/.exec(raw);
    if (!m) throw new Error(`switch port setting "${raw}": write it as <port>=<access|trunk|qinq>`);
    const p = Number(m[1]), where = `port e${p}`;
    if (p >= count) throw new Error(`${where}: this switch has ports e0 to e${count - 1}`);
    if (seen.has(p)) throw new Error(`${where} is set twice`);
    seen.add(p);
    const w = m[2].trim().split(/\s+/), mode = (w[0] || "").toLowerCase();
    if (mode === "access" && w.length === 2) rows[p] = { ...rows[p], mode: "access", vlan: vlan(w[1], where) };
    else if ((mode === "qinq" || mode === "dot1q-tunnel") && w.length === 2) rows[p] = { ...rows[p], mode: "qinq", vlan: vlan(w[1], where) };
    else if (mode === "trunk" || mode === "dot1q") {
      let args = w.slice(1), allowed = "all", native = 1;
      if (args.length && args[0].toLowerCase() !== "native") { allowed = args[0]; args = args.slice(1); }
      if (args.length) {
        if (args.length !== 2 || args[0].toLowerCase() !== "native") throw new Error(`${where}: a trunk is written trunk <VLANs> native <VLAN>`);
        native = vlan(args[1], where);
      }
      rows[p] = { ...rows[p], mode: "trunk", allowed: rangesText(parseRanges(allowed, where)), native };
    } else throw new Error(`${where}: "${m[2].trim()}" is not access, trunk or qinq`);
  }
  return rows;
}

// the table the editor holds -> the text the lab keeps (only what is not access VLAN 1); throws with the sentence
export function formatPorts(rows) {
  const out = [];
  rows.forEach((r, p) => {
    const where = `port e${p}`;
    if (r.mode === "access") { const v = vlan(r.vlan, where); if (v !== 1) out.push(`${p}=access ${v}`); }
    else if (r.mode === "qinq") out.push(`${p}=qinq ${vlan(r.vlan, where)}`);
    else out.push(`${p}=trunk ${rangesText(parseRanges(r.allowed, where))} native ${vlan(r.native, where)}`);
  });
  return out.join("; ");
}

// ---------------------------------------------------------------- Frame Relay PVCs, ATM connections
function ends(raw, count, sizes, form, where) {
  return raw.split("=").map((side) => {
    const parts = side.trim().split(":");
    if (!sizes.includes(parts.length) || !parts.every((x) => /^\d+$/.test(x))) throw new Error(`${where}: "${side.trim()}" is not ${form}`);
    const v = parts.map(Number);
    if (v[0] >= count) throw new Error(`${where}: this switch has ports 0 to ${count - 1}`);
    return v;
  });
}

export function parsePvcs(text, count) {
  const out = [], used = new Set();
  for (const raw of String(text || "").split(/[;\n]/).map((x) => x.trim()).filter(Boolean)) {
    const where = `PVC ${raw}`;
    if (raw.split("=").length !== 2) throw new Error(`${where}: write a PVC as <port>:<DLCI>=<port>:<DLCI>`);
    const [a, b] = ends(raw, count, [2], "port:DLCI", where);
    for (const [p, d] of [a, b]) {
      if (!(d >= 16 && d <= 1007)) throw new Error(`${where}: a DLCI is a number from 16 to 1007`);
      if (used.has(`${p}:${d}`)) throw new Error(`${where}: port ${p} DLCI ${d} is already in another PVC`);
      used.add(`${p}:${d}`);
    }
    out.push({ a: a[0], da: a[1], b: b[0], db: b[1] });
  }
  return out;
}
export const formatPvcs = (rows) => rows.map((r) => `${r.a}:${r.da}=${r.b}:${r.db}`).join("; ");

export function parseVcs(text, count) {
  const out = [], vcs = new Set(), vps = new Set();
  for (const raw of String(text || "").split(/[;\n]/).map((x) => x.trim()).filter(Boolean)) {
    const where = `connection ${raw}`;
    if (raw.split("=").length !== 2) throw new Error(`${where}: write it as <port>:<VPI>:<VCI>=<port>:<VPI>:<VCI>`);
    const [a, b] = ends(raw, count, [2, 3], "port:VPI:VCI or port:VPI", where);
    if (a.length !== b.length) throw new Error(`${where}: both ends are VCs (port:VPI:VCI) or both are VPs (port:VPI)`);
    for (const e of [a, b]) {
      if (e[1] > 255) throw new Error(`${where}: a VPI is a number from 0 to 255`);
      if (e.length === 3 && !(e[2] >= 32 && e[2] <= 65535)) throw new Error(`${where}: a VCI is a number from 32 to 65535`);
      const set = e.length === 3 ? vcs : vps, key = e.join(":");
      if (set.has(key)) throw new Error(`${where}: ${key} is already in another connection`);
      set.add(key);
    }
    out.push({ a: a[0], va: a[1], ca: a[2] ?? "", b: b[0], vb: b[1], cb: b[2] ?? "" });
  }
  return out;
}
// A row is a VC (a VCI on both ends) or a VP (none on either). One VCI alone is neither: it wrote a mapping that could not
// be read back (every later edit failed), or dropped the VCI and switched the whole path (audit 12-08, M9).
export const formatVcs = (rows) => rows.map((r, i) => {
  const none = (v) => v === "" || v == null;
  if (none(r.ca) !== none(r.cb)) throw new Error(`Connection ${i + 1}: give a VCI on both ends, or leave both empty to switch the whole path`);
  return none(r.ca) ? `${r.a}:${r.va}=${r.b}:${r.vb}` : `${r.a}:${r.va}:${r.ca}=${r.b}:${r.vb}:${r.cb}`;
}).join("; ");

// ---------------------------------------------------------------- picture areas (coordinates in the picture's own pixels)
export function hit(area, x, y) {
  const c = area?.coords || [];
  if (area?.shape === "rect") return x >= c[0] && x <= c[2] && y >= c[1] && y <= c[3];
  if (area?.shape === "circle") return (x - c[0]) ** 2 + (y - c[1]) ** 2 <= c[2] ** 2;
  if (area?.shape === "poly") {
    let inside = false;
    for (let i = 0, j = c.length - 2; i < c.length; j = i, i += 2) {
      const [xi, yi, xj, yj] = [c[i], c[i + 1], c[j], c[j + 1]];
      if ((yi > y) !== (yj > y) && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inside = !inside;
    }
    return inside;
  }
  return false;
}

// the topmost area under a point (the last one drawn wins, as on a map)
export function areaAt(areas, x, y) {
  for (let i = (areas || []).length - 1; i >= 0; i--) if (hit(areas[i], x, y)) return i;
  return -1;
}

// a drag from (x0, y0) to (x1, y1) as a rectangle or a circle (centre at the start); null when too small to click
export function areaFromDrag(shape, x0, y0, x1, y1, min = 6) {
  const r = (v) => Math.round(v);
  if (shape === "circle") {
    const rad = r(Math.hypot(x1 - x0, y1 - y0));
    return rad >= min / 2 ? { shape, coords: [r(x0), r(y0), rad] } : null;
  }
  const c = [r(Math.min(x0, x1)), r(Math.min(y0, y1)), r(Math.max(x0, x1)), r(Math.max(y0, y1))];
  return c[2] - c[0] >= min && c[3] - c[1] >= min ? { shape: "rect", coords: c } : null;
}

// where an area's label goes: its middle
export function centre(area) {
  const c = area?.coords || [];
  if (area?.shape === "rect") return [(c[0] + c[2]) / 2, (c[1] + c[3]) / 2];
  if (area?.shape === "circle") return [c[0], c[1]];
  const xs = c.filter((_, i) => i % 2 === 0), ys = c.filter((_, i) => i % 2 === 1);
  return xs.length ? [xs.reduce((a, b) => a + b, 0) / xs.length, ys.reduce((a, b) => a + b, 0) / ys.length] : [0, 0];
}

// an area as an SVG path (one element for every shape)
export function areaPath(area) {
  const c = area?.coords || [];
  if (area?.shape === "rect") return `M${c[0]} ${c[1]}H${c[2]}V${c[3]}H${c[0]}Z`;
  if (area?.shape === "circle") return `M${c[0] - c[2]} ${c[1]}a${c[2]} ${c[2]} 0 1 0 ${2 * c[2]} 0a${c[2]} ${c[2]} 0 1 0 ${-2 * c[2]} 0Z`;
  let d = "";
  for (let i = 0; i + 1 < c.length; i += 2) d += `${i ? "L" : "M"}${c[i]} ${c[i + 1]}`;
  return d + "Z";
}

// ---------------------------------------------------------------- the lab's details
export const META_KEYS = ["author", "version", "description", "body", "scripttimeout"];
export function detailsForm(meta) {
  const m = meta || {};
  return { author: m.author ?? "", version: m.version ?? "", description: m.description ?? "", body: m.body ?? "",
    scripttimeout: String(m.script_timeout ?? m.scripttimeout ?? 300) };
}
// what changed between the form and the lab, as set_meta attrs; throws with the sentence for a value the server refuses
export function detailsChanged(form, meta) {
  const was = detailsForm(meta), out = {};
  for (const k of META_KEYS) if (String(form[k] ?? "") !== String(was[k] ?? "")) out[k] = String(form[k] ?? "");
  if ("scripttimeout" in out && !(int(out.scripttimeout) >= 0 && int(out.scripttimeout) <= 86400))
    throw new Error("The script timeout is a number of seconds from 0 to 86400");
  if ((form.author || "").length > 200) throw new Error("The author is at most 200 characters");
  if ((form.version || "").length > 64) throw new Error("The version is at most 64 characters");
  return out;
}

// A switch controller's address, by the server's own rule (l6f_ovs.TARGET): tcp:/ssl: with a name, an IPv4 address or a
// bracketed IPv6 one, and a port 1-65535; ptcp:/pssl: a port and an optional address. The app took no IPv6 address at all
// (Codex part 3, C19).
const TARGET = /^(tcp|ssl):([A-Za-z0-9.-]+|\[[0-9A-Fa-f:]+\]):(\d{1,5})$|^(ptcp|pssl):(\d{1,5})(:[0-9A-Fa-f.:[\]]+)?$/;
export function controllerOk(t) {
  const m = TARGET.exec(String(t || ""));
  if (!m) return false;
  const port = Number(m[3] || m[5]);
  // a listening controller opens on this machine only (E2-12), as the server checks
  return port > 0 && port < 65536 && [undefined, ":127.0.0.1", ":[::1]"].includes(m[6]);
}

