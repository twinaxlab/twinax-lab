// What the canvas draws for each device and link, beyond the device's own icon: a category for the generated
// symbol styles, and the look of a link from its real state (quality, suspended, captured, traffic).
const BY_TEMPLATE = [
  [/forti|asa|paloalto|pfsense|opnsense|checkpoint|sophos|firepower|srx|sonic|fw/i, "firewall"],
  [/viosl2|veos|nxos|n9k|cumulus|switch|l2|sonic-vs|arista/i, "switch"],
  [/csr|vios|xrv|iol|vmx|mikrotik|vyos|router|c7200|c3725|junos|frr/i, "router"],
  [/vpcs|win|desktop|kali|ubuntu-desktop|pc/i, "host"],
  [/linux|docker|server|metasploit|centos|debian|alpine/i, "server"],
];
const BY_ICON = [[/firewall|fgt|asa/i, "firewall"], [/switch|sw/i, "switch"], [/router|rtr/i, "router"],
  [/desktop|pc-|laptop|host/i, "host"], [/server|docker|linux|cloud/i, "server"]];

export function category(node) {
  const icon = String(node.icon || ""), tpl = String(node.template || "");
  for (const [re, c] of BY_ICON) if (icon && re.test(icon)) return c;
  for (const [re, c] of BY_TEMPLATE) if (re.test(tpl)) return c;
  return "router";
}

// Traffic on a cable from the real counters (effect 1, owner 12-02): its rate (packets per second, both ways) and which way
// is busier. traffic[port] is {out, in} (sent and received by that device) or, from an older server, one number.
// -> { pps, back } where back = the busier way runs from the cable's b end to its a end.
export const QUIET_PPS = 5;
export function flowOf(l, traffic = {}) {
  const at = (n, i) => traffic[`${n}:${i}`];
  const a = at(l.a.node, l.a.iface), b = l.b.node !== undefined ? at(l.b.node, l.b.iface) : undefined;
  const n = (v) => (typeof v === "number" && Number.isFinite(v) ? v : 0);
  // one end is enough (both ends see the same packets): a's sending is a->b, b's sending is b->a. A device's own background
  // frames go one way and stay under a few a second (a switch's spanning tree every 2 s, keepalives, CDP: owner 12-24, "there's
  // no traffic"); traffic goes both ways (a ping already), or one way at QUIET_PPS and more (a stream): only that is shown
  const seen = (x, y) => (Math.min(x, y) >= 0.5 || Math.max(x, y) >= QUIET_PPS ? x + y : 0);
  if (a && typeof a === "object") return { pps: seen(n(a.out), n(a.in)), back: n(a.in) > n(a.out) };
  if (b && typeof b === "object") return { pps: seen(n(b.out), n(b.in)), back: n(b.out) > n(b.in) };
  return { pps: n(a) + n(b), back: false };
}

// Effect 1 (owner 12-20: the dots before it were "plain and stupid", and slow): a streak of light with a fading tail, so many units
// a second along its cable. Three speeds, so a rate that wavers does not change it at every reading. -> speed, or null without traffic.
export const STREAK = "M0-4A4 4 0 0 1 0 4L-86 0Z", STREAK_LEN = 86;         // its head at 0,0, pointing right
// On a cable that turns, the tail in pieces that follow one another: one stiff shape stood off the curve and cut the corners.
const PIECE = STREAK_LEN / 6, half = (i) => +(4 * (1 - i / 6)).toFixed(2);
export const PIECES = Array.from({ length: 6 }, (_, i) => ({ lag: i * PIECE, o: +(1 - (i + 0.5) / 6).toFixed(2),
  d: `M${PIECE / 2}-${half(i)}${i ? `V${half(i)}` : `A4 4 0 0 1 ${PIECE / 2} 4`}L-${PIECE / 2} ${half(i + 1)}V${-half(i + 1)}Z` }));   // its middle on the cable
export const FLOW_TIERS = [80, 150, 260];
export function flowSpeed(pps) {
  if (!pps || pps < 0.5) return null;
  return pps < 20 ? FLOW_TIERS[0] : pps < 500 ? FLOW_TIERS[1] : FLOW_TIERS[2];
}
// The streaks of one cable between its two devices: how long one runs, when each starts, how long its tail is. A cable whose
// devices nearly touch has none.
export function streaks(len, speed, edge) {
  const free = len - 2 * edge;
  if (!speed || free < 24) return null;
  const n = Math.max(1, Math.round(free / 260)), dur = Math.max(0.6, free / speed);      // a short cable: never faster than the eye follows, it blinked
  return { dur, speed: free / dur, at: Array.from({ length: n }, (_, i) => -(i * dur) / n), from: edge, to: len - edge, tail: Math.min(1, (free * 0.7) / STREAK_LEN) };
}


function rate(kbit) {
  return kbit >= 1000000 ? `${+(kbit / 1000000).toFixed(1)} Gbit/s` : kbit >= 1000 ? `${+(kbit / 1000).toFixed(1)} Mbit/s` : `${kbit} kbit/s`;
}

export function linkLook(rt, pps, fx) {
  if (!rt) return { state: "ok", badge: "", capturing: false };
  // stopped or pulled through the link verbs counts as suspended although the ports stay up (12-03: "Stop traffic" keeps
  // the carrier, so a stopped cable lost its look; the same rule as effects.upOf)
  const down = rt.up === false || (rt.link?.state && rt.link.state !== "up");
  if (rt.link?.not_applied) return { state: "degraded", badge: "not applied", why: rt.link.not_applied, capturing: !!(fx.capture && rt.capturing) };
  if (down) return { state: "suspended", badge: fx.quality ? "suspended" : "", capturing: !!(fx.capture && rt.capturing) };
  const q = rt.quality || {};
  const parts = [];
  if (q.delay_ms) parts.push(`${q.delay_ms} ms`);
  if (q.jitter_ms) parts.push(`±${q.jitter_ms}`);
  if (q.loss_pct) parts.push(`${q.loss_pct}%`);
  if (q.rate_kbit) parts.push(rate(q.rate_kbit));
  const degraded = !!(q.delay_ms || q.loss_pct || q.jitter_ms);
  return { state: degraded ? "degraded" : "ok", badge: fx.quality ? parts.join(" · ") : "", capturing: !!(fx.capture && rt.capturing) };
}
