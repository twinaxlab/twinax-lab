// Undo/redo of this user's own edits. Each step stores the op and its inverse, computed from the lab before
// the op was applied. Ops that cannot be reversed (a deleted node loses its disk and config) are not recorded.
const k = (id) => String(id);

// A deleted network (a visible one, or the hidden bridge of a cable) comes back exactly: the same id (its cable style and
// later steps name it), place and name, then every port that was on it, as its own attach (running devices are rewired
// by each). An undo step may be several ops: they are sent in order.
function restoreNetwork(lab, id) {
  const w = lab.networks?.[k(id)];
  if (!w) return null;
  const ops = [{ op: "add_network", id: Number(id), type: w.type || "bridge", name: w.name, left: w.left, top: w.top, visibility: Number(w.visibility ?? 1), icon: w.icon || "lan.png" }];
  // its settings: an Open vSwitch came back with no controller and no spanning tree (Duet C-106)
  const attrs = Object.fromEntries(Object.entries(w).filter(([a, v]) => (a.startsWith("ovs_") || a === "name_at") && v !== "" && v != null));
  if (Object.keys(attrs).length) ops.push({ op: "set_network", id: Number(id), attrs });
  for (const n of Object.values(lab.nodes || {}))
    for (const [i, f] of Object.entries(n.interfaces || {}))
      if (Number(f.network_id) === Number(id)) ops.push({ op: "attach", node: n.id, iface: Number(i), iface_name: f.name, network: Number(id), ...(f.type && f.type !== "ethernet" ? { type: f.type } : {}) });
  return ops;
}

// The serial cable on a port, as the serial_link op that makes it again (both ends, with their names), or null.
export function serialCable(lab, nodeId, iface) {
  const f = lab.nodes?.[k(nodeId)]?.interfaces?.[k(iface)];
  if (!f || f.type !== "serial" || !(Number(f.remote_id) > 0)) return null;
  const far = Number(f.remote_id), fif = Number(f.remote_if ?? 0);
  return { op: "serial_link", a: { node: Number(nodeId), iface: Number(iface), iface_name: f.name },
    b: { node: far, iface: fif, iface_name: lab.nodes?.[k(far)]?.interfaces?.[k(fif)]?.name ?? String(fif) } };
}

// what a device that does not name a value has: the undo of its first change says that ("" = none, or placed for it)
const UNSET = { locked: 0, z: 0, delay: 0 };

export function inverse(lab, op) {
  const node = (id) => lab.nodes[k(id)];
  switch (op.op) {
    case "serial_link":                    // brief L6f: a serial cable is undone from one of its ends
      return op.a ? { op: "serial_unlink", node: op.a.node, iface: op.a.iface } : null;
    case "serial_unlink":
      return serialCable(lab, op.node, op.iface);
    case "set_switch": {
      const e = node(op.id);
      return e ? { op: "set_switch", id: op.id, attrs: Object.fromEntries(Object.keys(op.attrs || {}).map((a) => [a, e[a] ?? ""])) } : null;
    }
    case "set_slots":                      // brief DEC-C: the bays back to what they held (`was`, set by the picker)
      return op.was ? { op: "set_slots", id: op.id, slots: op.was, was: op.slots } : null;
    case "set_network": {
      const w = lab.networks?.[k(op.id)];
      return w ? { op: "set_network", id: op.id, attrs: Object.fromEntries(Object.keys(op.attrs || {}).map((a) => [a, w[a] ?? ""])) } : null;
    }
    case "set_meta":
      return lab.meta ? { op: "set_meta", attrs: Object.fromEntries(Object.keys(op.attrs || {}).map((a) => [a, lab.meta[a] ?? null])) } : null;
    case "move": {
      const e = op.node !== undefined ? node(op.node) : lab.networks[k(op.network)];
      if (!e) return null;
      return op.node !== undefined ? { op: "move", node: op.node, left: e.left, top: e.top } : { op: "move", network: op.network, left: e.left, top: e.top };
    }
    case "move_many":
      return { op: "move_many", items: (op.items || []).map((it) => {
        const e = it.kind === "node" ? node(it.id) : lab.networks[k(it.id)];
        return { kind: it.kind, id: it.id, left: e?.left, top: e?.top };
      }) };
    case "set_node": {
      const e = node(op.id);
      if (!e) return null;
      return { op: "set_node", id: op.id, attrs: Object.fromEntries(Object.keys(op.attrs || {}).map((a) => [a, e[a] ?? UNSET[a] ?? ""])) };
    }
    case "detach": {
      const s = serialCable(lab, op.node, op.iface);    // a serial end: the cable comes back whole
      if (s) return s;
      const f = node(op.node)?.interfaces?.[k(op.iface)];
      return f ? { op: "attach", node: op.node, iface: op.iface, iface_name: f.name, network: f.network_id } : null;
    }
    case "attach": {
      const f = node(op.node)?.interfaces?.[k(op.iface)];
      return f ? { op: "attach", node: op.node, iface: op.iface, iface_name: f.name, network: f.network_id } : { op: "detach", node: op.node, iface: op.iface };
    }
    case "link":
      return op.network !== undefined ? { op: "unlink", network: op.network } : null;
    case "unlink":
      return restoreNetwork(lab, op.network);
    case "delete_network":
      return restoreNetwork(lab, op.id);
    case "delete_text": {                  // back under its own id, with its own data (the server refuses a taken id)
      const t = lab.texts?.[k(op.id)];
      return t ? { op: "add_text", id: Number(op.id), name: t.name, type: t.type, data: t.data } : null;
    }
    case "add_text":
      return op.id !== undefined ? { op: "delete_text", id: op.id } : null;
    case "set_text": {
      const t = lab.texts?.[k(op.id)];
      return t ? { op: "set_text", id: op.id, name: t.name, type: t.type, data: t.data } : null;
    }
    case "add_network":
      return op.id !== undefined ? { op: "delete_network", id: op.id } : null;
    case "link_style":                     // back to the style the cable was drawn with before (`was`, set by who sends it)
      return op.key ? { op: "link_style", key: op.key, style: op.was || {}, was: op.style || {} } : null;
    default:
      return null;
  }
}

export function create(limit = 100) {
  let done = [], undone = [];                              // a step: its parts, [{ op, inv, cid }], one for each op sent
  const without = (cids) => (s) => ({ ...s, parts: s.parts.filter((p) => p.cid === undefined || !cids.includes(p.cid)) }), full = (s) => s.parts.length > 0;
  const size = () => done.concat(undone).reduce((n, s) => n + s.parts.length, 0);
  const one = (ops) => (ops.length === 1 ? ops[0] : ops);
  return {
    // `gesture`: what one press or one drag sends as several ops is one step (Duet C-109: three deleted, one came back)
    push(op, inv, cid, gesture) {
      if (!inv) return;
      if (gesture !== undefined && done.at(-1)?.gesture === gesture) { done.at(-1).parts.push({ op, inv, cid }); return; }
      done.push({ parts: [{ op, inv, cid }], gesture });
      if (done.length > limit) done.shift();
      undone = [];
    },
    // the step of an op the server never answered (the connection dropped): it is not a step of the lab; true when one went
    drop(cids) {
      const n = size();
      done = done.map(without(cids)).filter(full);
      undone = undone.map(without(cids)).filter(full);
      return size() !== n;
    },
    undo() {
      if (!done.length || done.at(-1).parts.some((p) => p.waits)) return null;      // redone, its number not back yet: the old one may be somebody else's by now
      const s = done.pop();
      undone.push(s);
      return one([...s.parts].reverse().flatMap((p) => p.inv));                    // the last thing done is taken back first
    },
    redo() {
      const s = undone.pop();
      if (!s) return null;
      done.push(s);
      return one(s.parts.map((p) => p.op));
    },
    // the redone step's part `i` went out as `cid`: refused or lost, it is no step of the lab. `waits`: its number is the server's
    // to give, and a cable made again has a new one, so the step's undo comes with the answer (Duet C-107)
    sent(i, cid, waits = false) { Object.assign(done.at(-1).parts[i], { cid, waits }); },
    answered(cid, op, inv) {
      const p = done.concat(undone).flatMap((s) => s.parts).find((x) => x.waits && x.cid === cid);
      if (p) Object.assign(p, { op: op || p.op, inv: inv || p.inv, waits: false });
      return !!p;
    },
    // what the next Undo and Redo would reverse, read only (decision D2): the op's kind, or null
    peek() { return { undo: done.at(-1)?.parts.at(-1).op.op ?? null, redo: undone.at(-1)?.parts.at(-1).op.op ?? null }; },
    get canUndo() { return done.length > 0; },
    get canRedo() { return undone.length > 0; },
  };
}

// The words for a step on the Undo button ("Undo move"). An unknown kind stays a plain "Undo".
const STEP = { move: "move", move_many: "move", set_node: "device change", attach: "cable change", detach: "cable change",
               link: "cable", unlink: "cable removal", add_text: "new text or shape", set_text: "text or shape change",
               add_network: "new switch or cloud", link_style: "cable style", serial_link: "serial cable", serial_unlink: "serial cable removal",
               set_switch: "switch settings", set_slots: "router modules", set_network: "switch or cloud change", set_meta: "lab details" };
export const stepLabel = (verb, kind) => (STEP[kind] ? `${verb} ${STEP[kind]}` : verb);
