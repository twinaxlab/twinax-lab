// twinax's own device drawings, redrawn 2026-12-20: one line drawing per kind on a 48-unit square with a 2-unit margin, the way devices are
// drawn on a network diagram. One line weight, solid arrowheads, two tones: the outline takes the text colour it stands in, the body
// --sym-fill, the second surface --sym-tone, so each theme has its own. The lab keeps the name of its icon; a name of another set, or an
// uploaded one, is still shown as that picture.
import { iconName } from "./devicons.js";
const B = `fill="var(--sym-fill)"`, T = `fill="var(--sym-tone)" stroke="none"`, S = `fill="currentColor" stroke="none"`;
export const BOX = 48;
// a straight arrow from (x, y), `n` long to the tip, with a solid head: d = r, l, u or d
const HEAD = { r: [1, 0], l: [-1, 0], u: [0, -1], d: [0, 1] };
const arrow = (x, y, d, n) => {
  const [a, b] = HEAD[d], p = (f, s) => `${+(x + a * f - b * s).toFixed(2)} ${+(y + b * f + a * s).toFixed(2)}`;
  return `<path d="M${p(0, 0)}L${p(n - 4.5, 0)}"/><path ${S} d="M${p(n, 0)}L${p(n - 6, 3.7)}L${p(n - 6, -3.7)}Z"/>`;
};
const dots = (...at) => at.map(([x, y, r = 1.5]) => `<circle ${S} cx="${x}" cy="${y}" r="${r}"/>`).join("");
export const GLYPHS = {
  router: `<circle cx="24" cy="24" r="20.5" ${B}/>${arrow(20, 24, "l", 12.5)}${arrow(28, 24, "r", 12.5)}${arrow(24, 7.5, "d", 12.5)}${arrow(24, 40.5, "u", 12.5)}`,
  switch: `<rect x="2.5" y="11.5" width="43" height="25" rx="3.5" ${B}/>${arrow(17, 19.5, "r", 22)}${arrow(31, 28.5, "l", 22)}`,
  switch_multilayer: `<rect x="4.5" y="4.5" width="39" height="39" rx="4" ${B}/><path d="M19.5 19.5l-6-6M28.5 19.5l6-6M19.5 28.5l-6 6M28.5 28.5l6 6"/><path ${S} d="M9.3 9.3l7.2 1.9-5.3 5.3zM38.7 9.3l-7.2 1.9 5.3 5.3zM9.3 38.7l7.2-1.9-5.3-5.3zM38.7 38.7l-7.2-1.9 5.3-5.3z"/><circle cx="24" cy="24" r="6.2" fill="var(--sym-tone)"/>`,
  firewall: `<rect x="3.5" y="8.5" width="41" height="31" rx="2.5" ${B}/><path ${T} d="M17.5 9.4h13v9.4h-13zM4.4 20.2h9.1v8.6H4.4zM34.5 20.2h9.1v8.6h-9.1zM17.5 30.2h13v8.4h-13z"/><path d="M3.5 19h41M3.5 29.5h41M16.5 8.5V19M31.5 8.5V19M13 19v10.5M24 19v10.5M35 19v10.5M16.5 29.5v10M31.5 29.5v10"/>`,
  server: `<rect x="10.5" y="3" width="27" height="42" rx="3" ${B}/><rect ${T} x="15" y="7.5" width="18" height="18.5" rx="1.5"/><path d="M15.5 13.7h17M15.5 19.8h17M19 33.5h10M19 37.5h10"/><rect x="15" y="7.5" width="18" height="18.5" rx="1.5"/>${dots([29.8, 10.7, 1.2], [29.8, 16.8, 1.2], [29.8, 22.9, 1.2])}`,
  vm: `<path d="M13 12V9a3 3 0 0 1 3-3h26a3 3 0 0 1 3 3v19a3 3 0 0 1-3 3h-4" fill="var(--sym-tone)"/><rect x="3" y="13" width="35" height="29" rx="3" ${B}/><path ${T} d="M3.9 20.5V16a2.1 2.1 0 0 1 2.1-2.1h29a2.1 2.1 0 0 1 2.1 2.1v4.5z"/><path d="M3 21h35M11 28l4.5 3.7L11 35.4M19.5 35.5h7"/>${dots([8, 17.2, 1.2], [12, 17.2, 1.2], [16, 17.2, 1.2])}`,
  container: `<path d="M24 3.5L42.5 13.5v21L24 44.5 5.5 34.5v-21z" ${B}/><path ${T} d="M24 4.6L41.3 13.9 24 23.3 6.7 13.9z"/><path d="M5.5 13.5L24 23.5l18.5-10M24 23.5v21M11.7 21.3v12.4M17.8 24.6V37M30.2 24.6V37M36.3 21.3v12.4M14.8 8.5l18.5 10"/>`,
  client: `<rect x="3.5" y="6" width="41" height="28.5" rx="3" ${B}/><rect ${T} x="8" y="10.5" width="32" height="19.5" rx="1"/><path d="M20.5 34.5L19 41.5M27.5 34.5l1.5 7M13.5 41.8h21"/>`,
  laptop: `<rect x="8" y="8" width="32" height="23.5" rx="3" ${B}/><rect ${T} x="12" y="12" width="24" height="15.5" rx="1"/><path d="M2.5 34.5h43v1.8a4 4 0 0 1-4 4h-35a4 4 0 0 1-4-4z" ${B}/><path d="M19.5 34.5a2 2 0 0 0 2 2h5a2 2 0 0 0 2-2"/>`,
  cloud: `<path d="M13 38.5a9.7 9.7 0 0 1-1.3-19.3 12.8 12.8 0 0 1 24.3-2.9 11.2 11.2 0 0 1-1.2 22.2z" ${B}/><path d="M18 21.5a7 7 0 0 1 5.5-5.3" />`,
  lan: `<rect x="3.5" y="14.5" width="41" height="19" rx="3.5" ${B}/>${[8.5, 16.5, 24.5, 32.5].map((x) => `<path ${S} d="M${x} 28.5v-6h1.8v-2.2h3.4v2.2H${x + 7}v6z"/>`).join("")}`,
  wifi: `<rect x="5" y="30" width="38" height="11.5" rx="3.5" ${B}/><path d="M17.3 20.7a9.5 9.5 0 0 1 13.4 0M11.7 14.6a17.4 17.4 0 0 1 24.6 0M24 30v-3.5M31 35.7h6.5"/>${dots([24, 25.3, 2.2], [11.5, 35.7, 1.4], [16.3, 35.7, 1.4])}`,
  loadbalancer: `<rect x="4.5" y="4.5" width="39" height="39" rx="4" ${B}/><path d="M16 24h3c6 0 3.5-11.5 9.5-11.5h4M16 24h16M19 24c6 0 3.5 11.5 9.5 11.5h4"/><circle cx="13" cy="24" r="3.5" fill="var(--sym-tone)"/><path ${S} d="M38 12.5l-6 3.7V8.8zM38 24l-6 3.7v-7.4zM38 35.5l-6 3.7v-7.4z"/>`,
  ip_phone: `<rect x="9" y="9.5" width="36" height="31" rx="3.5" ${B}/><rect x="3.5" y="5" width="12" height="38" rx="4.5" ${B}/><path d="M3.5 14.5h12M3.5 33.5h12"/><rect x="21" y="14.5" width="18.5" height="8.5" rx="1.5" fill="var(--sym-tone)"/>${dots([22.8, 29], [30.2, 29], [37.6, 29], [22.8, 35], [30.2, 35], [37.6, 35])}`,
  printer: `<path d="M12.5 16V7a2.5 2.5 0 0 1 2.5-2.5h18A2.5 2.5 0 0 1 35.5 7v9" ${B}/><rect x="3.5" y="16" width="41" height="19" rx="3.5" ${B}/><path ${T} d="M12.5 27h23v7h-23z"/><path d="M12.5 27h23v15a1.5 1.5 0 0 1-1.5 1.5H14a1.5 1.5 0 0 1-1.5-1.5z" ${B}/><path d="M17.5 33h13M17.5 38h8M9.5 27h29"/>${dots([37.5, 21.5, 1.5])}`,
  storage: `<path d="M7 10v28c0 3.3 7.6 6 17 6s17-2.7 17-6V10" ${B}/><ellipse cx="24" cy="10" rx="17" ry="6" fill="var(--sym-tone)"/><path d="M7 19.5c0 3.3 7.6 6 17 6s17-2.7 17-6M7 28.8c0 3.3 7.6 6 17 6s17-2.7 17-6"/>${dots([35, 21.3, 1.3], [35, 30.6, 1.3], [35, 39.8, 1.3])}`,
};
// where a drawing's own top right corner is, for the mark that says the state (a switch is flat: at the square's corner it floated)
export const CORNER = { router: [38.5, 9.5], switch: [44.5, 12.5], switch_multilayer: [42.5, 5.5], firewall: [43.5, 9.5], server: [36.5, 4], vm: [44, 7], container: [38.5, 11],
  client: [43.5, 7], laptop: [39, 9], cloud: [35, 14.5], lan: [42, 15.5], wifi: [42, 31], loadbalancer: [42.5, 5.5], ip_phone: [44, 10.5], printer: [43.5, 17], storage: [40, 8] };
// the drawing of an icon's name, or null when the name is a picture's (another set, an uploaded one)
export function glyphOf(name) {
  const m = /^twinax-affinity-square-blue-(.+)\.svg$/.exec(iconName(name));
  return m && GLYPHS[m[1]] ? m[1] : null;
}
// A network that leads out of the lab: every kind but the lab's own (twinax's bridge and Open vSwitch, another tool's internal ones).
export const isOutside = (w) => !/^(bridge|ovs|internal)/.test(w?.type || "bridge");
// the word for it: it is a switch that needs no setting, or a cloud (owner 12-20: "its stupid to be called network")
export const netWord = (w) => (netGlyph(w) === "cloud" ? "cloud" : "switch");
// its picture: a cloud where it leads out, or where its maker gave it one; an Open vSwitch gets cloud.png by itself, from the compatible API (12-20: "Internet" on a tap and two clouds of the owner's were drawn as a LAN)
export const netGlyph = (w) => (isOutside(w) || (w?.type !== "ovs" && /cloud|internet/i.test(w?.icon || "")) ? "cloud" : "lan");
// The drawing of an image's kind (store.py's categories), and the icon name that stands for a drawing.
export const KIND_GLYPH = { Routers: "router", "SD-WAN and WAN": "router", Switches: "switch", Firewalls: "firewall", "Load balancers": "loadbalancer", Wireless: "wifi", Hosts: "client", Containers: "container", Servers: "server", Management: "server", Voice: "server", "Security tools": "server" };
export const glyphIcon = (g) => `twinax-affinity-square-blue-${g || "vm"}.svg`;
