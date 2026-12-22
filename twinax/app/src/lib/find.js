// The one search of a lab (look work 2026-12-19): its devices by name and type, then every command by its words, so no
// command is further than its name. Plain logic, tested without a page.
import { MENUS, PLACES, aimed } from "./commands.js";
// where a command lives, said beside it
export const PLACE = { ...Object.fromEntries(MENUS.map((m) => [m, `${m} menu`])), ...PLACES };
export const FIRST = ["insert.device", "lab.configs", "lab.history", "lab.checks", "view.fit"];   // what an empty search offers
const norm = (s) => String(s || "").toLowerCase();
// 0 = the words start the name, 1 = a word of it starts so, 2 = somewhere in it, -1 = no
export function rank(text, q) {
  const t = norm(text), w = norm(q).trim();
  if (!w) return 0;
  if (t.startsWith(w)) return 0;
  if (t.split(/[^a-z0-9]+/).some((x) => x.startsWith(w))) return 1;
  return w.split(/\s+/).every((x) => t.includes(x)) ? 2 : -1;
}
export function find(q, { nodes = [], typeOf = () => "", commands = [], ctx = {} } = {}, most = 12) {
  const devices = nodes.map((n) => ({ kind: "device", id: `n:${n.id}`, label: n.name, note: typeOf(n), node: n, r: Math.min(...[rank(n.name, q), rank(typeOf(n), q)].map((x) => (x < 0 ? 9 : x))) }))
    .filter((x) => x.r < 9 && norm(q).trim()).sort((a, b) => a.r - b.r || a.label.localeCompare(b.label, undefined, { numeric: true }));
  const asked = !!norm(q).trim(), named = (t) => t?.name || "This cable";
  // a device's own commands too, aimed at what is selected; a row that a visible twin replaces (Start beside Stop) is left out
  const cmds = commands.filter((c) => (c.scope ? asked : !c.visible || c.visible(ctx))).map((c) => ({ c, ...aimed(c, ctx) })).filter(({ c, target }) => !c.scope || !target || !c.visible || c.hiddenWhy || c.visible(ctx, target)).map(({ c, why, target }) => {
    const label = c.title?.(ctx) || c.label;
    return { kind: "command", id: c.id, label, note: c.scope ? (target ? named(target) : c.scope === "node" ? "Device" : "Cable") : PLACE[c.menu] || "", why, target, c, r: asked ? rank(c.label, q) : FIRST.indexOf(c.id) };
  }).filter((x) => x.r >= 0).sort((a, b) => a.r - b.r || Number(!!a.why) - Number(!!b.why) || a.label.localeCompare(b.label));
  const d = devices.slice(0, Math.max(most - Math.min(cmds.length, 5), 1));
  return [...d, ...cmds.slice(0, most - d.length)];
}
