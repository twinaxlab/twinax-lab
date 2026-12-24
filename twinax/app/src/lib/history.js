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
      return { op: "set_node", id: op.id, attrs: Object.fromEntries(Object.keys(op.attrs || {}).map((a) => [a, a === "name_at" ? e[a] ?? "" : e[a]])) };   // no name_at: placed for it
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
  let done = [], undone = [];
  return {
    push(op, inv, cid) {
      if (!inv) return;
      done.push({ op, inv, cid });
      if (done.length > limit) done.shift();
      undone = [];
    },
    // the step of an op the server never answered (the connection dropped): it is not a step of the lab; true when one went
    drop(cids) {
      const n = done.length + undone.length;
      done = done.filter((s) => s.cid === undefined || !cids.includes(s.cid));
      undone = undone.filter((s) => s.cid === undefined || !cids.includes(s.cid));
      return done.length + undone.length !== n;
    },
    undo() {
      const s = done.pop();
      if (!s) return null;
      undone.push(s);
      return s.inv;
    },
    redo() {
      const s = undone.pop();
      if (!s) return null;
      done.push(s);
      return s.op;
    },
    // what the next Undo and Redo would reverse, read only (decision D2): the op's kind, or null
    peek() { return { undo: done.at(-1)?.op.op ?? null, redo: undone.at(-1)?.op.op ?? null }; },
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
