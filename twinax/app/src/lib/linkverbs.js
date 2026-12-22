// The link object's verbs (engine step 6) as the app uses them: plain JS, so the unit tests load it. A cable's runtime
// entry (GET /lab, `links[]`) carries `link: {id, end, state, stopped, disconnected}` for each of its ports.

export const linkPath = (labId, id, verb = "") => `/v1/labs/${labId}/links/${id}${verb ? `/${verb}` : ""}`;

// The runtime entry of a canvas link's first end, and its link object part (undefined before the server knows it).
export function rtOf(runtime, l) {
  return (runtime?.links || []).find((x) => x.node === Number(l.a.node) && x.iface === Number(l.a.iface));
}
export const linkOf = (runtime, l) => rtOf(runtime, l)?.link;

// "up" | "stopped" | "disconnected": what the link is set to. A link the server has no object for reads its old state:
// a port whose interface is down is "stopped" (the old suspend), otherwise "up".
export function stateOf(runtime, l) {
  const rt = rtOf(runtime, l);
  if (rt?.link) return rt.link.state;
  return rt?.up === false ? "stopped" : "up";
}

// The directions a conditioning popup offers: both (the default), or toward one end. `names` = {a, b} of the ends.
// A cable to a network holds its values on its one port, toward the device: that is the only way it offers ("both", the port's own id).
export function directions(l, names = {}) {
  const a = `Toward ${names.a || "end A"}`;
  if (l.b.node === undefined) return [{ id: "both", label: a }];
  return [{ id: "both", label: "Both directions" }, { id: "a", label: a }, { id: "b", label: `Toward ${names.b || "end B"}` }];
}

// The ports an impairment profile is applied to for a direction: both ends of a cable, or only the end it goes toward
// (a profile's values land on the port it names: toward that device).
export function profilePorts(l, direction = "both") {
  const a = { node: Number(l.a.node), iface: Number(l.a.iface) };
  if (l.b.node === undefined || direction === "a") return [a];
  const b = { node: Number(l.b.node), iface: Number(l.b.iface) };
  return direction === "b" ? [b] : [a, b];
}

// The round trip a set of values adds, for the popup's one-line explanation. A cable to a network has one port to hold the
// values, so its delay is paid one way (live 12-19: 50 ms on PC1's cable to LAN, ping PC1 to PC2 0.4 -> 50.1 ms, not 100).
export function roundTripMs(form, direction = "both", l = null) {
  const d = Number.isFinite(+form.delay_ms) ? Math.max(0, +form.delay_ms) : 0;
  return direction === "both" && (!l || l.b?.node !== undefined) ? 2 * d : d;
}

// ---- the quality popup opens filled with what the link holds, and sends only what the user changed (review 1, item 11)
export const FIELDS = ["delay_ms", "jitter_ms", "loss_pct", "rate_kbit", "duplicate_pct", "reorder_pct", "corrupt_pct"];
const pick = (c) => Object.fromEntries(FIELDS.map((k) => [k, Number(c?.[k]) || 0]));

// The values the popup shows for a direction: what the link holds toward that end, else (never set through the link)
// what is on that end's interface, else nothing. "both" shows end A's and says whether B's differ.
export function formFor(lo, wire, dir = "both") {
  const c = lo?.conditioning || {};
  const a = c.a ? pick(c.a) : pick(wire), b = c.b ? pick(c.b) : pick({});
  const values = dir === "b" ? b : a;
  const on = dir === "b" ? !!c.b?.on : c.a ? !!c.a.on : Object.values(pick(wire)).some(Boolean);
  const differ = dir === "both" && !!c.b && FIELDS.some((k) => a[k] !== b[k]);
  return { values, on, differ };
}

// The fields of `form` that differ from what the popup opened with: only those are sent, so a value the user did not
// touch (corrupt toward B, a kept value of a link turned off) is never overwritten.
export function changedFields(initial, form) {
  const out = {};
  for (const k of FIELDS) if (form[k] !== undefined && (Number(form[k]) || 0) !== (Number(initial?.[k]) || 0)) out[k] = Math.max(0, Number(form[k]) || 0);
  return out;
}
