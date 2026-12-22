// A cable drawn between two devices on a logical-topology diagram becomes a real link in the lab (F73). The link is
// confirmed by the answer to the operation itself (the event names its network), never by waiting a fixed time for the
// lab to show it, and an uncertain create is never sent again (audit 12-02: a second link op on the same ports detaches
// the first cable and makes another network):
// - one create at a time per pair of devices: a second Finish waits for the first and reuses its cable;
// - the cable just made between the same two devices, not yet on the diagram, is reused, not made twice;
// - no answer at all (the connection dropped): the cable may exist. It is looked for in the lab (its ports), never
//   asked for again; its line attaches by itself when the lab shows it. Only when the user removes that waiting line is
//   the uncertainty dropped (a new cable then takes free ports, so nothing the first one made is touched).
export const pairKey = (a, b) => [Number(a), Number(b)].sort((x, y) => x - y).join("-");
export const netOn = (lab, node, iface) => Number(lab?.nodes?.[String(node)]?.interfaces?.[String(iface)]?.network_id) || null;

// The link operation as the lab would have recorded it, for the Undo history of a cable found in the lab.
export const linkOp = (r) => ({ op: "link", a: { node: r.a, iface: r.ia }, b: { node: r.b, iface: r.ib }, network: r.net });

// made: Map(pairKey -> { a, ia, b, ib, net, pending, recorded }) kept by the editor while it is open.
// used: the networks already drawn on the diagram. freePort(node) -> a free interface id. post(op) -> the event.
// Returns { net, op } for a new link (op goes to the Undo history), { net, reused: true[, op] } or { pending: record }.
const flight = new WeakMap();                     // made -> Map(pairKey -> the create in progress)

export async function cable(args) {
  const { a, b, made } = args, key = pairKey(a, b);
  if (!flight.has(made)) flight.set(made, new Map());
  const busy = flight.get(made);
  while (busy.has(key)) { try { await busy.get(key); } catch (e) { /* the next one decides again */ } }
  const p = create(args, key);
  busy.set(key, p);
  try { return await p; } finally { if (busy.get(key) === p) busy.delete(key); }
}

async function create({ a, b, lab, made, used, freePort, post }, key) {
  const prev = made.get(key);
  if (prev) {
    const n = prev.net || netOn(lab, prev.a, prev.ia);
    if (n && !used.has(n)) {
      const found = !prev.net;                   // an uncertain create the lab now shows: its op goes to the Undo history
      Object.assign(prev, { net: n, pending: false });
      if (found && !prev.recorded) { prev.recorded = true; return { net: n, reused: true, op: linkOp(prev) }; }
      return { net: n, reused: true };
    }
    if (prev.pending) return { pending: prev };   // still uncertain: look again later, never send it twice
  }
  const ia = await freePort(a), ib = await freePort(b);
  const rec = { a: Number(a), ia, b: Number(b), ib, net: null, pending: true, recorded: false };
  made.set(key, rec);
  let ev;
  try {
    ev = await post({ op: "link", a: { node: Number(a), iface: ia }, b: { node: Number(b), iface: ib } });
  } catch (e) {
    if (e?.code === 0) return { pending: rec };   // no answer: it may have been made
    made.delete(key);                             // the server refused: nothing was made
    throw e;
  }
  rec.net = Number(ev?.op?.network) || netOn(lab, a, ia);
  rec.pending = !rec.net;
  if (!rec.net) return { pending: rec };
  rec.recorded = true;
  return { net: rec.net, op: ev?.op };
}

// Lines whose cable was still unconfirmed get their network as soon as the lab shows it (no redraw asked). Runs when the
// lab changes AND when a waiting line is added (either can come first). recovered: the ops to put in the Undo history.
export function settle(lines, made, lab) {
  let changed = false;
  const recovered = [];
  const out = lines.map((l) => {
    if (l.net || !l.pend) return l;
    const r = made.get(l.pend), n = r && (r.net || netOn(lab, r.a, r.ia));
    if (!n) return l;
    Object.assign(r, { net: n, pending: false });
    if (!r.recorded) { r.recorded = true; recovered.push(linkOp(r)); }
    changed = true;
    const { pend, ...rest } = l;
    return { ...rest, net: n };
  });
  return { lines: changed ? out : lines, recovered };
}

// The user removed a waiting line: the cable it stood for is no longer looked for, but its ports stay out of use for this
// editor (held), so a new cable never lands on ports the first one may hold.
export function forget(made, key) {
  const r = made.get(key);
  if (!r?.pending) return;
  made.held = made.held || new Set();
  made.held.add(`${r.a}:${r.ia}`); made.held.add(`${r.b}:${r.ib}`);
  made.delete(key);
}
export const held = (made, node, iface) => !!made.held?.has(`${Number(node)}:${iface}`) ||
  [...made.values()].some((r) => r.pending && ((r.a === Number(node) && String(r.ia) === String(iface)) || (r.b === Number(node) && String(r.ib) === String(iface))));
