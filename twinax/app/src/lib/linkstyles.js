// A cable's style key: its own identity, never its two devices (review 2026-12-02: two parallel cables shared
// "node1|node2", so styling one styled both). Same rule as linkstyle.py on the server.
//   network<id>                   a cable (a hidden bridge of two ports; links() gives it b.node)
//   node<n>:<iface>|network<id>   one port's line to a network
export const styleKey = (l) => (l.b.node !== undefined ? `network${l.network}` : `node${l.a.node}:${l.a.iface}|network${l.b.network}`);

// the keys styles were saved under before (either order): read until the server moves them on its next style write
export const legacyKeys = (l) => (l.b.node !== undefined ? [`node${l.a.node}|node${l.b.node}`, `node${l.b.node}|node${l.a.node}`]
  : [`node${l.a.node}|network${l.b.network}`, `network${l.b.network}|node${l.a.node}`]);

// a cable's two ends as its style names them (linkstyle.py _cables): a new cable may get the number of a deleted one
const endsOf = (l) => [l.a, l.b].map((e) => [Number(e.node), Number(e.iface)]).sort((x, y) => x[0] - y[0] || x[1] - y[1]).map((e) => e.join(":")).join("|");

// the style a cable is drawn with: its own, else the one saved under an old key, else none ({})
export function styleFor(styles, l) {
  if (!styles || !l) return {};
  const own = styles[styleKey(l)];
  if (own && (!own.ends || l.b.node === undefined || own.ends === endsOf(l))) return own;
  for (const k of legacyKeys(l)) if (styles[k]) return styles[k];
  return {};
}

// an event of the "link_style" operation applied to what the app holds: the server sends the whole map (it may have
// moved old keys in the same write)
export const applyStyleEvent = (styles, op) => (op?.styles ? { ...op.styles } : (() => {
  const s = { ...(styles || {}) };
  if (op?.style && Object.keys(op.style).length) s[op.key] = op.style; else delete s[op?.key];
  return s;
})());

// The lab's default path for cables with no path of their own (owner 12-02): kept under the key "lab" ({shape});
// a lab without it ("auto", owner 12-20) draws a single cable straight and several between the same two curved. "" = straight
// (the value cablePath takes).
export const labShapeOf = (styles) => (styles?.lab?.shape === "straight" ? "" : styles?.lab?.shape === "orthogonal" ? "orthogonal" : styles?.lab?.shape === "curved" ? "curved" : "auto");
