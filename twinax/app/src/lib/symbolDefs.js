import { GLYPHS, BOX } from "./glyphs.js";
// SVG <symbol> sets: g-<kind> the line symbols, sym-panel-<kind> the front panels, drawn after real rack equipment (F59; bigger and one
// shape per kind, owner 12-20): a branch router with two module slots, a 24-port access switch, a core switch as a chassis of line
// cards, a 1U firewall, a 2U server with its drive bays. Generic, no vendor marks; colours depict the equipment, only its case follows
// the theme (a dark case on a dark drawing could not be seen). The kind's own line symbol is printed at its left end.
// Drawn in a device's own units (96 x 64, the cables end in the middle): PANELS gives each case's edges there.
const rep = (n, f) => Array.from({ length: n }, (_, i) => f(i)).join("");
const PORT = 'fill="#0b1220" stroke="#64748b" stroke-width=".5"', SLOT = 'fill="#13202d" stroke="var(--rack-edge)" stroke-width=".6"', LED = "var(--led, #4ade80)";
const box = (x, y, w, h, look, r = 0.6) => `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="${r}" ${look}/>`;
const rack = (y0, y1, fill = "var(--rack)") => box(4, y0, 88, y1 - y0, `fill="${fill}" stroke="var(--rack-edge)" stroke-width="1"`, 2) + box(4, y0, 3, y1 - y0, 'fill="var(--rack-ear)"', 1) + box(89, y0, 3, y1 - y0, 'fill="var(--rack-ear)"', 1);
const rj = (x, y, n, w = 4.2) => rep(n, (i) => box((x + i * (w + 0.8)).toFixed(1), y, w, 4.2, PORT));
const led = (x, y, color = LED) => `<circle cx="${x}" cy="${y}" r="1.1" fill="${color}"/>`;
const badge = (kind, y) => `<g transform="translate(9 ${y - 8}) scale(${16 / BOX})" style="--sym-fill:transparent;--sym-tone:rgb(255 255 255 / .25);color:#f1f5f9" fill="none" stroke="#f1f5f9" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round">${GLYPHS[kind]}</g>`;
const server = rack(13, 51) + rep(9, (i) => { const x = 30 + (i % 3) * 18, y = 16.5 + Math.floor(i / 3) * 11; return box(x, y, 16.5, 9, 'fill="#0f172a" stroke="var(--rack-edge)" stroke-width=".6"') + led(x + 14, y + 4.5); }) + led(86, 18, "#60a5fa");
const firewall = (fill, stripe) => rack(18, 46, fill) + box(7, 19, 82, 2.4, `fill="${stripe}"`, 0) + box(29, 26, 17, 12, SLOT, 1) + rep(3, (i) => `<rect x="31.5" y="${28.5 + i * 2.8}" width="${12 - i * 3}" height="1.2" fill="#38bdf8"/>`) + rj(50, 25.5, 7) + rj(50, 33, 7) + led(52, 42) + led(57, 42) + led(86, 42, stripe);
const CASE = {
  router: rack(16, 48) + box(29, 19.5, 27, 11, SLOT, 1) + box(59, 19.5, 27, 11, SLOT, 1) + rj(31.5, 23, 2) + rj(62, 23, 4) + led(53, 25) + led(84, 22)
    + rj(30, 37, 4, 5) + box(56, 36.5, 8, 5.5, 'fill="#0b1220" stroke="#94a3b8" stroke-width=".6"') + box(66, 36.5, 8, 5.5, 'fill="#0b1220" stroke="#94a3b8" stroke-width=".6"') + box(78, 37, 5, 4.2, 'fill="#60a5fa"') + led(32, 34) + led(38, 34),
  switch: rack(20, 44) + rj(28.5, 25, 5) + rj(54.5, 25, 5) + rj(28.5, 33, 5) + rj(54.5, 33, 5) + rep(2, (i) => box(81, 25 + i * 8, 6, 4.2, 'fill="#0b1220" stroke="#94a3b8" stroke-width=".6"')) + rep(10, (i) => led(30.6 + i * 5 + (i > 4 ? 1 : 0), 40.8)),
  switch_multilayer: rack(6, 58) + rep(4, (i) => { const y = 9 + i * 11.6, sup = i === 1; return box(29, y, 51, 10, sup ? 'fill="#1d3b4b" stroke="var(--rack-edge)" stroke-width=".6"' : SLOT, 1) + (sup ? rj(31.5, y + 2.9, 2) + box(44, y + 2.9, 14, 4.2, 'fill="#38bdf8" opacity=".8"') : rep(7, (k) => box(31.5 + k * 6, y + 2.9, 5, 4.2, 'fill="#0b1220" stroke="#94a3b8" stroke-width=".5"'))) + led(76.5, y + 5); })
    + rep(12, (i) => box(82.5, 10 + i * 3.8, 4.5, 1.6, 'fill="#0b1220"', 0.8)),
  firewall: firewall("var(--rack-fw)", "#dc2626"),
  loadbalancer: firewall("var(--rack)", "#0891b2"),
  server, storage: server, vm: server, container: server,
  client: box(20, 6, 56, 38, 'fill="var(--rack)" stroke="var(--rack-edge)" stroke-width="1"', 2.5) + box(23.5, 9.5, 49, 31, 'fill="#38bdf8" opacity=".75"', 1) + box(42, 44, 12, 7, 'fill="var(--rack-edge)"', 0) + box(33, 51, 30, 3.5, 'fill="var(--rack-edge)"', 1.7),
  laptop: box(23, 10, 50, 34, 'fill="var(--rack)" stroke="var(--rack-edge)" stroke-width="1"', 2.5) + box(26.5, 13.5, 43, 27, 'fill="#38bdf8" opacity=".75"', 1) + `<path d="M15,45 H81 L85,52 H11 Z" fill="var(--rack)" stroke="var(--rack-edge)" stroke-linejoin="round"/>`,
};
const edges = (y0, y1, x0 = 4, x1 = 92) => ({ x0, x1, y0, y1 }), U2 = edges(13, 51);
export const PANELS = { router: edges(16, 48), switch: edges(20, 44), switch_multilayer: edges(6, 58), firewall: edges(18, 46), loadbalancer: edges(18, 46), server: U2, storage: U2, vm: U2, container: U2, client: edges(6, 55, 20, 76), laptop: { ...edges(10, 52, 11, 85), mark: 73 } };   // mark: where the state goes when the top is narrower than the case

export function symbolsSvg() {
  return Object.entries(GLYPHS).map(([k, body]) => `<symbol id="g-${k}" viewBox="0 0 ${BOX} ${BOX}">${body}</symbol>`).join("")
    + Object.entries(CASE).map(([k, body]) => `<symbol id="sym-panel-${k}" viewBox="0 0 96 64">${body}${k === "client" || k === "laptop" ? "" : badge(k, (PANELS[k].y0 + PANELS[k].y1) / 2)}</symbol>`).join("");
}
