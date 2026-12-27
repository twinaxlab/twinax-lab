// The lab as the app sees it: the server's confirmed copy ("base") plus this user's edits still waiting for the
// server ("pending"). view() = base with pending replayed. Ops mirror the server's unl.apply on the JSON view
// (ids as string keys; numbers for id/left/top/network_id).

// Edits drawn before the server confirms them. Creations wait for the server, which assigns their ids.
export const OPTIMISTIC = new Set(["move", "move_many", "set_node", "delete_node", "delete_network", "detach",
  "unlink", "set_text", "delete_text", "attach"]);

const k = (id) => String(id);

function need(obj, id, what) {
  const v = obj[k(id)];
  if (!v) throw new Error(`no ${what} ${id}`);
  return v;
}

function members(lab, net) {
  const out = [];
  for (const n of Object.values(lab.nodes))
    for (const [i, f] of Object.entries(n.interfaces || {})) if (f.network_id === Number(net)) out.push([n, i]);
  return out;
}

function dropNetwork(lab, net) {
  for (const [n, i] of members(lab, net)) delete n.interfaces[i];
  delete lab.networks[k(net)];
}

function tidyHidden(lab, net) {
  const e = lab.networks[k(net)];
  if (e && Number(e.visibility) === 0 && members(lab, net).length < 2) dropNetwork(lab, net);
}

// a serial cable's far half points back at this port: it goes with it (the server drops both halves, unl._detach)
function dropFar(lab, nodeId, iface, f) {
  const far = Number(f?.remote_id) > 0 ? lab.nodes[k(f.remote_id)] : null, g = far?.interfaces?.[k(f.remote_if ?? 0)];
  if (g && g.type === "serial" && Number(g.remote_id) === Number(nodeId) && Number(g.remote_if ?? 0) === Number(iface)) delete far.interfaces[k(f.remote_if ?? 0)];
}

function detach(lab, node, iface) {
  const f = node.interfaces?.[k(iface)];
  if (!f) return;
  delete node.interfaces[k(iface)];
  if (f.type === "serial") dropFar(lab, node.id, iface, f);
  if (f.network_id) tidyHidden(lab, f.network_id);
}

function attach(lab, node, iface, name, net, type = "ethernet") {
  detach(lab, node, iface);
  node.interfaces = node.interfaces || {};
  node.interfaces[k(iface)] = { name: name ?? String(iface), type, network_id: Number(net) };
}

const INT = new Set(["left", "top", "ram", "cpu", "ethernet", "delay"]);

// own: `input` is the caller's own copy already, changed in place
export function applyOp(input, op, own = false) {
  // a move copies only what it moves: every other device stays the same object, so the canvas redraws one device, not
  // the lab (a deep copy per move made every live drag position redraw everything: ui_bench.py, 2026-11-30)
  if (op.op === "move" || op.op === "move_many") {
    const lab = { ...input, nodes: { ...input.nodes }, networks: { ...input.networks }, texts: input.texts || {} };
    const items = op.op === "move" ? [{ kind: op.node !== undefined ? "node" : "network", id: op.node ?? op.network, left: op.left, top: op.top }] : op.items || [];
    for (const it of items) {
      const all = it.kind === "node" ? lab.nodes : lab.networks;
      const e = need(all, it.id, it.kind);
      all[k(it.id)] = { ...e, left: Math.round(Number(it.left)), top: Math.round(Number(it.top)) };
    }
    return lab;
  }
  const lab = own ? input : structuredClone(input);
  lab.texts = lab.texts || {};
  switch (op.op) {
    case "move": {
      const e = op.node !== undefined ? need(lab.nodes, op.node, "node") : need(lab.networks, op.network, "network");
      e.left = Math.round(Number(op.left)); e.top = Math.round(Number(op.top));
      break;
    }
    case "move_many":
      for (const it of op.items || []) {
        const e = it.kind === "node" ? need(lab.nodes, it.id, "node") : need(lab.networks, it.id, "network");
        e.left = Math.round(Number(it.left)); e.top = Math.round(Number(it.top));
      }
      break;
    case "set_node": {
      const e = need(lab.nodes, op.id, "node");
      for (const [a, v] of Object.entries(op.attrs || {})) e[a] = INT.has(a) && (a === "left" || a === "top") ? Math.round(Number(v)) : INT.has(a) ? String(Math.round(Number(v))) : String(v);
      break;
    }
    case "delete_node": {
      const e = need(lab.nodes, op.id, "node");
      const nets = Object.values(e.interfaces || {}).map((f) => f.network_id).filter(Boolean);
      for (const [i, f] of Object.entries(e.interfaces || {})) if (f.type === "serial") dropFar(lab, e.id ?? op.id, i, f);
      delete lab.nodes[k(op.id)];
      for (const n of nets) tidyHidden(lab, n);
      break;
    }
    case "serial_link": {                                   // both halves, each naming the other end (brief L6f)
      const a = need(lab.nodes, op.a.node, "node"), b = need(lab.nodes, op.b.node, "node");
      for (const [n, e, far] of [[a, op.a, op.b], [b, op.b, op.a]]) {
        n.interfaces = n.interfaces || {};
        n.interfaces[k(e.iface)] = { name: e.iface_name ?? n.interfaces[k(e.iface)]?.name ?? String(e.iface), type: "serial", remote_id: Number(far.node), remote_if: Number(far.iface) };
      }
      break;
    }
    case "serial_unlink":
      detach(lab, need(lab.nodes, op.node, "node"), op.iface);
      break;
    case "set_switch":                                      // a built-in switch's settings: node attributes as the lab keeps them
      Object.assign(need(lab.nodes, op.id, "node"), Object.fromEntries(Object.entries(op.attrs || {}).map(([a, v]) =>
        [a, INT.has(a) ? Number(v) : String(v ?? "")])));             // the port count stays a number, as set_node keeps it (C2-19)
      break;
    case "set_slots": {                                     // a Dynamips router's modules (brief DEC-C): {slot: module}, "" = empty
      const n = need(lab.nodes, op.id, "node");
      const slots = { ...(n.slots || {}) };
      for (const [s, m] of Object.entries(op.slots || {})) { if (m) slots[s] = m; else delete slots[s]; }
      n.slots = slots;
      break;
    }
    case "set_network": {
      const w = need(lab.networks, op.id, "network");
      for (const [a, v] of Object.entries(op.attrs || {})) { if (v === "" || v == null) delete w[a]; else w[a] = String(v); }
      break;
    }
    case "set_meta": {                                      // the lab's details: what the snapshot's lab.meta holds
      const m = { ...(lab.meta || {}) };
      for (const [a, v] of Object.entries(op.attrs || {})) m[a] = v ?? null;
      if ("lock" in (op.attrs || {})) m.locked = String(op.attrs.lock) === "1";
      if ("scripttimeout" in (op.attrs || {})) m.script_timeout = /^\d+$/.test(String(op.attrs.scripttimeout ?? "")) ? Number(op.attrs.scripttimeout) : 300;
      lab.meta = m;
      break;
    }
    case "add_network":
      lab.networks[k(op.id)] = { id: Number(op.id), type: op.type || "bridge", name: op.name || `Net-${op.id}`,
        left: Math.round(Number(op.left || 0)), top: Math.round(Number(op.top || 0)), visibility: Number(op.visibility ?? 1), icon: op.icon || "lan.png" };
      break;
    case "delete_network":
      need(lab.networks, op.id, "network");
      dropNetwork(lab, op.id);
      break;
    case "attach":
      need(lab.networks, op.network, "network");
      attach(lab, need(lab.nodes, op.node, "node"), op.iface, op.iface_name, op.network, op.type);
      break;
    case "detach":
      detach(lab, need(lab.nodes, op.node, "node"), op.iface);
      break;
    case "link": {
      const a = need(lab.nodes, op.a.node, "node"), b = need(lab.nodes, op.b.node, "node");
      lab.networks[k(op.network)] = { id: Number(op.network), type: "bridge", name: `Net-${a.name}iface_${op.a.iface}`,
        left: Math.round((a.left + b.left) / 2), top: Math.round((a.top + b.top) / 2), visibility: 0, icon: "lan.png" };
      attach(lab, a, op.a.iface, op.a.iface_name, op.network, op.a.type);
      attach(lab, b, op.b.iface, op.b.iface_name, op.network, op.b.type);
      break;
    }
    case "unlink":
      need(lab.networks, op.network, "network");
      dropNetwork(lab, op.network);
      break;
    case "add_text":
      lab.texts[k(op.id)] = { id: Number(op.id), name: op.name || `txt ${op.id}`, type: op.type || "text", data: op.data || "" };
      break;
    case "set_text": {
      const e = need(lab.texts, op.id, "text");
      for (const a of ["name", "type", "data"]) if (op[a] !== undefined) e[a] = op[a];
      break;
    }
    case "delete_text":
      need(lab.texts, op.id, "text");
      delete lab.texts[k(op.id)];
      break;
    default:
      throw new Error(`unknown op ${op.op}`);
  }
  return lab;
}

// ------------------------------------------------------------------ state
export function initState(snap) {
  return { v: snap.version, base: snap.lab, pending: [], running: new Set((snap.running || []).map(Number)),
    busy: new Set(), doing: {}, failed: new Set(), failWhy: {}, unsaved: snap.unsaved || "", serialLate: snap.serial_late || {}, unavailable: { ...(snap.unavailable || {}) }, placement: { ...(snap.placement || {}) }, lastError: null, by: {},
    ...engineState(snap.engine) };
}

// The lab in the engine API's objects (the snapshot's `engine`): each node's state (one of six, with since and reason), the
// links, the machines. An older server sends none: the readers below then answer from the sets above.
export const STATES = ["never_built", "stopped", "queued", "started", "ready", "unreachable"];

function engineState(e) {
  if (!e) return { states: {}, engine: null };
  const states = {};
  for (const n of e.nodes || []) states[n.id] = { ...n.state };
  return { states, engine: { nodes: Object.fromEntries((e.nodes || []).map((n) => [n.id, n])), links: Object.fromEntries((e.links || []).map((l) => [l.id, l])),
    machines: e.machines || [], settled: !!e.settled } };
}

// Where each device runs, as the device popup needs it, from what the app already holds (the engine's node objects of the
// snapshot, `placement` kept current by events, the states): the popup opens filled without asking the server.
// Same shape as GET /lab/placement: {pins, where, synced, moving, moves}.
export function placedOf(s) {
  const out = { pins: {}, where: {}, synced: {}, moving: {}, moves: {} };
  for (const [id, n] of Object.entries(s?.engine?.nodes || {})) {
    const now = s.placement?.[id];                           // a device on another machine (events keep this current)
    const m = now || (n.machine?.id === "master" ? n.machine : null);
    out.where[id] = m?.id || "master";
    if (s.pins && id in s.pins) { if (s.pins[id]) out.pins[id] = s.pins[id]; }      // announced since the snapshot (also a pin to this machine)
    else if (m?.pinned) out.pins[id] = m.id;
    if (n.disk?.synced_at) out.synced[id] = n.disk.synced_at;
    if (n.moving) out.moving[id] = n.moving;
    const st = s.states?.[id] || n.state;
    if (st?.name === "unreachable" && m && m.id !== "master")
      out.moves[id] = { from_id: m.id, from: m.name, reason: st.reason || "", synced: !!n.disk?.synced_at, as_of: n.disk?.synced_at || null };
  }
  return out;
}

// A node's state for the screen: {name, since, reason, readiness}. From the engine's objects and events when the server
// sends them, else worked out from what the older events said.
export function stateOf(s, id) {
  const st = s.states?.[id];
  if (st) return st;
  if (s.unavailable?.[id]) return { name: "unreachable", reason: s.unavailable[id], readiness: "unknown" };
  if (s.running?.has(Number(id))) return { name: "started", readiness: "unknown" };
  if (s.busy?.has(Number(id))) return { name: "queued", readiness: "unknown" };
  return { name: "stopped", readiness: "unknown", ...(s.failWhy?.[id] ? { reason: s.failWhy[id] } : {}) };
}

// How many nodes are in each state (the status bar).
export function stateCounts(s) {
  const out = Object.fromEntries(STATES.map((k) => [k, 0]));
  for (const id of Object.keys(view(s).nodes || {})) out[stateOf(s, id).name] = (out[stateOf(s, id).name] || 0) + 1;
  return out;
}

// "ready" is the device's own console saying it booted (step 5c): it runs. Read as "in progress", a running device turned
// back to STARTING the moment its console was opened and printed its prompt (F17).
const DONE = { running: true, ready: true, stopped: false, wiped: false, failed: false };

function applyState(s, op) {
  const running = new Set(s.running), busy = new Set(s.busy), failed = new Set(s.failed || []), unavailable = { ...(s.unavailable || {}) }, failWhy = { ...(s.failWhy || {}) }, doing = { ...(s.doing || {}) };
  const ids = (op.nodes ?? [op.node]).map(Number);
  if (["starting", "reloading", "stopped", "wiped"].includes(op.state) && ids.some((id) => s.serialLate?.[id])) {      // its next start has the cables as drawn
    s = { ...s, serialLate: Object.fromEntries(Object.entries(s.serialLate).filter(([id]) => !ids.includes(Number(id)))) };
  }
  for (const id of ids) {
    if (op.state === "unavailable") {                      // its machine does not answer: looks stopped, the reason is the tooltip
      busy.delete(id); delete doing[id]; running.delete(id); failed.delete(id); unavailable[id] = op.reason || "its machine does not answer";
    } else if (op.state in DONE) {
      delete unavailable[id]; delete doing[id];
      busy.delete(id);
      if (DONE[op.state]) running.add(id); else running.delete(id);
      // a failed start or a device that died on its own stays marked until the next power action
      if (op.state === "failed" || op.action === "crashed") failed.add(id); else failed.delete(id);
      if (op.state === "failed" && op.reason) failWhy[id] = op.reason; else delete failWhy[id];    // e.g. "not started: needs 4 GB…"
    } else { busy.add(id); doing[id] = op.state; failed.delete(id); delete unavailable[id]; delete failWhy[id]; }
  }
  if (op.now && s.states) {                                // the engine's own word for the state, with when it began and why
    const states = { ...s.states };
    for (const id of ids) states[id] = { readiness: "unknown", ...(states[id] || {}), ...op.now, ...(op.now.reason ? {} : { reason: undefined }) };
    return { ...s, running, busy, doing, failed, failWhy, unavailable, states };
  }
  return { ...s, running, busy, doing, failed, failWhy, unavailable };
}

// Where devices run (machines exist only with a cluster): {node: {id, name, pinned}}; null = back on the master, no badge.
function applyPlacement(s, op) {
  const placement = { ...(s.placement || {}) };
  for (const [id, w] of Object.entries(op.nodes || {})) { if (w) placement[id] = w; else delete placement[id]; }
  const pins = { ...(s.pins || {}) };                      // the pin as last announced: a machine id, or null = picked at start
  for (const [id, p] of Object.entries(op.pins || {})) pins[id] = p ?? null;
  return { ...s, placement, pins };
}

export function applyEvent(s, m) {
  switch (m.type) {
    case "snapshot":
      return { ...initState(m), pending: s.pending };
    case "local":
      return { ...s, pending: [...s.pending, { cid: m.cid, op: m.op }] };
    case "event": {
      let next = { ...s, v: m.v };
      const op = m.op || {};
      if (op.op === "state") return applyState(next, op);
      if (op.op === "placement") return applyPlacement(next, op);
      if (op.op === "serial_late") return { ...next, serialLate: op.ports || {} };   // serial cables that count from the next start
      if (op.op === "unsaved") return { ...next, unsaved: op.said || "" };      // the lab's edits do not reach the server's disk
      if (op.op === "add_node") return next;                  // arrives with a reload; the snapshot brings the nodes
      if (op.op === "day0" || op.op === "day0_files" || op.op === "timer" || op.op === "boot_loader") return next;   // notes (day-0 files, the lab timer): nothing drawn changes (no lab copy)
      try { next.base = applyOp(s.base, op); } catch (e) { /* already gone: a no-op for us */ }
      return next;
    }
    case "ack":
      return { ...s, v: Math.max(s.v, m.v || 0), pending: s.pending.filter((p) => p.cid !== m.cid) };
    case "lost":                                              // sent, the connection dropped before its answer: no longer drawn
      return { ...s, pending: s.pending.filter((p) => !m.cids.includes(p.cid)) };
    case "error":
      return { ...s, pending: s.pending.filter((p) => p.cid !== m.cid), lastError: { code: m.code, message: m.message, cid: m.cid } };
    default:
      return s;
  }
}

export function view(s) {
  let lab = s.base, own = false;                           // one copy for all the waiting edits: one each froze the page on a big delete (Duet C-103)
  for (const p of s.pending) {
    if (!OPTIMISTIC.has(p.op.op)) continue;
    try { lab = applyOp(lab, p.op, own); own ||= p.op.op !== "move" && p.op.op !== "move_many"; } catch (e) { /* stale local edit: ignore */ }
  }
  return lab;
}

// ------------------------------------------------------------------ links
// What deleting one cable sends. A hidden network goes with its cable only when the two are one thing, a cable between two
// devices: with three on it, one is taken off and the others stay cabled (Duet C-113).
export function cutOp(l) {
  if (l.serial) return { op: "serial_unlink", node: l.a.node, iface: l.a.iface };
  return l.hidden && l.b?.node !== undefined ? { op: "unlink", network: l.network } : { op: "detach", node: l.a.node, iface: l.a.iface };
}

// A hidden bridge with exactly two ends is drawn as one node-to-node cable; everything else as node-to-network.
export function links(lab) {
  // one pass over the devices, grouped by network (same order as members()): asking members() per network walked every
  // device once per network, 17% of a drag's time with 120 devices (ui_profile.py, 2026-11-30)
  const by = new Map();
  for (const n of Object.values(lab.nodes))
    for (const [i, f] of Object.entries(n.interfaces || {})) {
      if (!f.network_id) continue;
      let m = by.get(f.network_id);
      if (!m) by.set(f.network_id, (m = []));
      m.push([n, i]);
    }
  const out = [];
  for (const n of Object.values(lab.nodes))                 // serial cables: no network, each half names the other end
    for (const [i, f] of Object.entries(n.interfaces || {})) {
      if (f.type !== "serial" || !(Number(f.remote_id) > 0)) continue;
      const far = lab.nodes[k(f.remote_id)], back = far?.interfaces?.[k(f.remote_if ?? 0)];
      if (!far) continue;
      const mine = [Number(n.id), Number(i)], theirs = [Number(f.remote_id), Number(f.remote_if ?? 0)];
      const pair = back && back.type === "serial" && Number(back.remote_id) === mine[0] && Number(back.remote_if ?? 0) === mine[1];
      if (pair && (theirs[0] < mine[0] || (theirs[0] === mine[0] && theirs[1] < mine[1]))) continue;      // drawn once, from the lower end
      out.push({ id: `s${mine[0]}:${mine[1]}`, serial: true, hidden: true, a: { node: n.id, iface: mine[1] }, b: { node: far.id, iface: theirs[1] } });
    }
  for (const net of Object.values(lab.networks)) {
    const m = by.get(Number(net.id)) || [];
    if (Number(net.visibility) === 0 && m.length === 2) {
      out.push({ id: `n${net.id}`, network: net.id, hidden: true,
        a: { node: m[0][0].id, iface: Number(m[0][1]) }, b: { node: m[1][0].id, iface: Number(m[1][1]) } });
    } else {
      for (const [n, i] of m) out.push({ id: `${n.id}:${i}`, network: net.id, hidden: Number(net.visibility) === 0,
        a: { node: n.id, iface: Number(i) }, b: { network: net.id } });
    }
  }
  return out;
}
