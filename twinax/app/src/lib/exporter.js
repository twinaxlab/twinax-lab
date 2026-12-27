import { iconUrl, kindIcon } from "./devicons.js";
import { NODE_W, ICON, NET, TILE, ART, NET_ART, NAME_PX, SMALL_PX, CABLE, TILE_EDGES, ART_EDGES } from "./sizes.js";
import { GLYPHS, BOX, CORNER, glyphOf, netGlyph } from "./glyphs.js";
import { cablePath, cableLayout, shapeOf, polyOf } from "./geometry.js";
import { readItem, decode, paragraphs, wrapped, noteBoxes, backOf, inkOn, isDark, shapeGeom, DASHES, ABOVE } from "./texts.js";
import { styleFor, labShapeOf } from "./linkstyles.js";
import { namesPlaced, nameSpot, nameBox, plate, textWidth, deviceItem, netItem, wordsTake, NAMED } from "./labels.js";
// The topology as a standalone picture: an SVG (icons inlined, so the file works anywhere) or a PNG rendered from it.
// Used by the Lab menu's Export picture. It draws what the canvas draws (review 2026-12-02): the same
// device and network sizes, each cable's own style (colour, width, line, straight, curved or right angles, label) and
// the drawings (texts and shapes with their style, rotation and layer). SVG <text>, never HTML: a PNG renders it too.
// a control character a note was pasted with (a soft line end is 0x0B) makes a file no program opens (Duet C-418)
const esc = (s) => String(s ?? "").replace(/[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]/g, "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const iconOf = (n) => iconUrl(n.icon || n.template);
const visibleNets = (lab) => Object.values(lab.networks || {}).filter((w) => Number(w.visibility) !== 0);
const DASH = { dashed: "8 5", dotted: "2 5", dashdot: "10 4 2 4" };
const FONT = { "": "system-ui, sans-serif", serif: "Georgia, serif", mono: "ui-monospace, monospace" };
const drawings = (lab) => Object.values(lab.texts || {}).map((t) => ({ t, it: readItem(t.data), d: decode(t.data) }))
  .sort((p, q) => (p.it?.z ?? 1000) - (q.it?.z ?? 1000));

// extra: more [x, y, w, h] boxes to keep in the picture (each cable's path and middle label: a long bow or a bend of its
// own reaches past the devices; Fable round 2, item 5b)
export function bounds(lab, pad = 40, extra = []) {
  const boxes = [...extra, ...Object.values(lab.nodes || {}).map((n) => [n.left, n.top, NODE_W, ICON + 30]), ...visibleNets(lab).map((w) => [w.left, w.top, NET, NET + 24]),
    ...Object.values(lab.texts || {}).map((t) => { const d = decode(t.data); return [d.left, d.top, d.width, d.height]; })];
  if (!boxes.length) return { x: 0, y: 0, w: 400, h: 300 };
  const x0 = Math.min(...boxes.map((b) => b[0])) - pad, y0 = Math.min(...boxes.map((b) => b[1])) - pad;
  const x1 = Math.max(...boxes.map((b) => b[0] + b[2])) + pad, y1 = Math.max(...boxes.map((b) => b[1] + b[3])) + pad;
  return { x: x0, y: y0, w: x1 - x0, h: y1 - y0 };
}

export function iconUrls(lab) {
  return [...new Set(Object.values(lab.nodes || {}).filter((n) => !glyphOf(n.icon || n.template)).map(iconOf))];      // the rest is drawn
}

// one drawing as SVG: its own style; the theme's colours where none was chosen
function drawing({ it, d }, c, all) {
  if (!it) {                                            // made with another tool: its words, where it is
    const lines = wrapped(paragraphs(d.inner).join("\n"), d.width, 14);
    return lines.length ? `<text font-size="14" fill="${c.text}">${lines.map((l, i) => `<tspan x="${d.left}" y="${d.top + 14 + i * 18}">${esc(l)}</tspan>`).join("")}</text>` : "";
  }
  const tf = `translate(${it.left} ${it.top}) rotate(${it.rotation || 0} ${it.width / 2} ${it.height / 2})`;
  const op = it.opacity != null && it.opacity < 1 ? ` opacity="${it.opacity}"` : "";
  if (it.kind === "text") {
    const anchor = { left: "start", center: "middle", right: "end" }[it.align] || "middle", x = { start: 0, middle: it.width / 2, end: it.width }[anchor];
    const rows = wrapped(it.text, it.width, it.size), back = backOf(it, all.map((x) => x.it), isDark(c.bg)), wide = (l) => (textWidth(l) * it.size * 1.12) / 11 + 8;
    const plates = back ? rows.map((l, i) => (l.trim() ? `<rect x="${x - { start: 4, middle: wide(l) / 2, end: wide(l) - 4 }[anchor]}" y="${i * 1.3 * it.size}" width="${wide(l)}" height="${1.3 * it.size}" rx="3" fill="${back}"/>` : "")).join("") : "";
    const lines = rows.map((l, i) => `<tspan x="${x}" dy="${i ? 1.3 : 1}em">${esc(l)}</tspan>`).join("");
    return `<g transform="${tf}"${op}>${plates}<text data-drawing="text" text-anchor="${anchor}" font-family="${FONT[it.font] || FONT[""]}" font-size="${it.size}" font-weight="${it.bold ? 700 : 400}"`
      + `${it.italic ? ' font-style="italic"' : ""} fill="${it.color || inkOn(back) || c.text}">${lines}</text></g>`;
  }
  const sw = it.dash === "none" ? 0 : it.strokeWidth, stroke = it.dash === "none" ? "none" : it.stroke || c.muted;
  const dash = DASHES[it.dash] ? ` stroke-dasharray="${DASHES[it.dash]}"` : "";
  const fill = it.fill ? `fill="${it.fill}" fill-opacity="${it.fillOpacity}"` : 'fill="none"';
  let body;
  if (it.kind === "line") body = `<line data-drawing="line" x1="${it.ax}" y1="${it.ay}" x2="${it.bx}" y2="${it.by}" stroke="${stroke}" stroke-width="${sw}"${dash} stroke-linecap="round"/>`;
  else {
    const g = shapeGeom(it);
    body = it.kind === "rect"
      ? `<rect data-drawing="rect" x="${g.x}" y="${g.y}" width="${g.w}" height="${g.h}" rx="${it.radius || 0}" ${fill} stroke="${stroke}" stroke-width="${sw}"${dash}/>`
      : `<ellipse data-drawing="ellipse" cx="${g.cx}" cy="${g.cy}" rx="${g.rx}" ry="${g.ry}" ${fill} stroke="${stroke}" stroke-width="${sw}"${dash}/>`;
  }
  return `<g transform="${tf}"${op}>${body}</g>`;
}

// Each cable as the canvas draws it (the same layout from the same stored positions, curved cables 12-02), with the box
// its path and its middle label take: [{ l, st, geo, label: {x, y, anchor} | null, box: [x, y, w, h] }]
export function cableShapes(lab, links, styles = {}) {
  const center = (end) => {
    if (end.node !== undefined) { const n = lab.nodes[String(end.node)]; return n && { x: n.left + NODE_W / 2, y: n.top + ICON / 2 }; }
    const w = lab.networks[String(end.network)]; return w && { x: w.left + NET / 2, y: w.top + NET / 2 };
  };
  const labShape = labShapeOf(styles), others = [...Object.values(lab.nodes || {}).map((n) => ({ k: `n:${n.id}`, ...center({ node: n.id }) })), ...visibleNets(lab).map((w) => ({ k: `w:${w.id}`, ...center({ network: w.id }) }))],
    lays = cableLayout(links, center, (l) => styleFor(styles, l), labShape, others), out = [];
  for (const l of links) {
    const p = center(l.a), q = center(l.b);
    if (!p || !q) continue;
    const st = styleFor(styles, l), geo = cablePath(p, q, shapeOf(st, labShape), st.bend || 0, lays.get(l.id));
    // the middle label at the apex, on the outer side, anchored away from the curve (as the canvas does)
    const label = st.label ? { x: geo.mid.x + geo.out.x * 12, y: geo.mid.y + geo.out.y * 12 + 4 + (geo.out.y > 0.5 ? 6 : geo.out.y < -0.5 ? -2 : 0),
                               anchor: geo.out.x > 0.5 ? "start" : geo.out.x < -0.5 ? "end" : "middle" } : null;
    // a quadratic stays inside the box of its two ends and its apex (its control point sits on the chord's normal)
    const xs = [p.x, q.x, geo.mid.x], ys = [p.y, q.y, geo.mid.y];
    if (label) { const w = st.label.length * 0.6 * SMALL_PX; const x0 = label.anchor === "start" ? label.x : label.anchor === "end" ? label.x - w : label.x - w / 2;
      xs.push(x0, x0 + w); ys.push(label.y - SMALL_PX - 1, label.y + 4); }
    const x0 = Math.min(...xs) - 4, y0 = Math.min(...ys) - 4;
    out.push({ l, st, geo, label, box: [x0, y0, Math.max(...xs) + 4 - x0, Math.max(...ys) + 4 - y0] });
  }
  return out;
}

export function svgString(lab, links, { icons = {}, running = new Set(), box = null, colors = {}, styles = {} } = {}) {
  const cables = cableShapes(lab, links, styles);
  // each name at the side the drawing gives it: no cable through it, on a plate in the background's colour
  const items = [...Object.values(lab.nodes || {}).map((n) => deviceItem(n, glyphOf(n.icon || n.template) ? TILE_EDGES : ART_EDGES)), ...visibleNets(lab).map((w) => netItem(w))];
  const at = namesPlaced(items, NAMED, items.map((i) => i.key), cables.map((x) => polyOf(x.geo)), noteBoxes(drawings(lab))), name = new Map();
  const b = box || bounds(lab, 40, [...cables.map((x) => x.box), ...drawings(lab).map(wordsTake).filter(Boolean), ...items.map((i) => { const n = nameBox(i, at.get(i.key), NAMED); return [n.x0, n.y0, n.x1 - n.x0, n.y1 - n.y0]; })]);
  const c = { bg: "#ffffff", text: "#1e293b", link: "#475569", muted: "#64748b", ok: "#16a34a", off: "#94a3b8", device: "#1d3b4b", deviceOff: "#74838f", fill: "#e2edf3", tone: "#bcd3df", ...colors };
  const glyph = (k, x, y, size, color) => `<g transform="translate(${x} ${y}) scale(${size / BOX})" fill="none" stroke="${color}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">${GLYPHS[k].replaceAll("var(--sym-fill)", c.fill).replaceAll("var(--sym-tone)", c.tone).replaceAll("currentColor", color)}</g>`;
  const out = [`<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="${Math.round(b.x)} ${Math.round(b.y)} ${Math.round(b.w)} ${Math.round(b.h)}" width="${Math.round(b.w)}" height="${Math.round(b.h)}" font-family="system-ui, sans-serif">`,
    `<rect x="${b.x}" y="${b.y}" width="${b.w}" height="${b.h}" fill="${c.bg}"/>`];
  const all = drawings(lab);
  for (const x of all.filter((x) => (x.it?.z ?? 0) < ABOVE)) out.push(drawing(x, c, all));      // behind the devices
  for (const { st, geo, label } of cables) {
    const color = st.color || c.link;
    out.push(`<path data-cable="" d="${geo.d}" fill="none" stroke="${color}" stroke-width="${st.width || CABLE}" stroke-linecap="round" stroke-linejoin="round"${DASH[st.dash] ? ` stroke-dasharray="${DASH[st.dash]}"` : ""}/>`);
    if (label) out.push(`<text x="${label.x}" y="${label.y}" text-anchor="${label.anchor}" font-size="${SMALL_PX}" font-weight="600" fill="${st.color || c.text}" stroke="${c.bg}" stroke-width="4" paint-order="stroke">${esc(st.label)}</text>`);
  }
  for (const i of items) {
    const s = nameSpot(i, at.get(i.key), NAMED), p = plate(i.name, s, NAME_PX);
    name.set(i.key, `<rect x="${p.x}" y="${p.y}" width="${p.width}" height="${p.height}" rx="3" fill="${c.bg}"/><text x="${s.x}" y="${s.y}" text-anchor="${s.a}" font-size="${NAME_PX}" font-weight="600" fill="${c.text}">${esc(i.name)}</text>`);
  }
  for (const w of visibleNets(lab)) {
    out.push(glyph(netGlyph(w), w.left + (NET - NET_ART) / 2, w.top + (NET - NET_ART) / 2, NET_ART, c.muted), name.get(`w:${w.id}`));
  }
  for (const n of Object.values(lab.nodes || {})) {
    const k = glyphOf(n.icon || n.template), on = running.has(Number(n.id)), x = n.left + (NODE_W - TILE) / 2, y = n.top + (ICON - TILE) / 2,
      at = k ? [x + (CORNER[k][0] * TILE) / BOX, y + (CORNER[k][1] * TILE) / BOX] : [n.left + ART_EDGES.x1 - 7, n.top + ART_EDGES.y0 + 9];      // as Canvas cornerOf
    // its picture, the mark that says the state at the corner (filled = runs, hollow = stopped), its name: as on the drawing
    out.push(k ? `<g data-device="${n.id}">${glyph(k, x, y, TILE, on ? c.device : c.deviceOff)}</g>` : `<image x="${n.left + (NODE_W - ART) / 2}" y="${n.top + (ICON - ART) / 2}" width="${ART}" height="${ART}" href="${esc(icons[iconOf(n)] || "")}"/>`,
      `<circle data-state="${on ? "running" : "stopped"}" cx="${at[0]}" cy="${at[1]}" r="5" ${on ? `fill="${c.ok}" stroke="${c.bg}" stroke-width="1.5"` : `fill="${c.bg}" stroke="${c.deviceOff}" stroke-width="1.8"`}/>`,
      name.get(`n:${n.id}`));
  }
  for (const x of all.filter((x) => (x.it?.z ?? 0) >= ABOVE)) out.push(drawing(x, c, all));     // in front of the devices
  out.push("</svg>");
  return out.join("");
}

// a symbol this server has no file for: the one of its kind, as the canvas draws it (recheck 8: a blank in the picture)
async function iconBlob(u) {
  const load = async (x) => { const r = await fetch(x); if (!r.ok) throw new Error(`${x}: ${r.status}`); return r.blob(); };
  return load(u).catch(() => load(`/images/icons/${kindIcon(u.slice("/images/icons/".length))}`));
}

export async function inlineIcons(urls) {
  const pairs = await Promise.all(urls.map(async (u) => {
    try {
      const blob = await iconBlob(u);
      return [u, await new Promise((ok) => { const r = new FileReader(); r.onload = () => ok(r.result); r.readAsDataURL(blob); })];
    } catch (e) { return [u, ""]; }
  }));
  return Object.fromEntries(pairs);
}

export function pngFromSvg(svg, scale = 2) {
  return new Promise((ok, fail) => {
    const img = new Image();
    img.onload = () => {
      const cv = document.createElement("canvas");
      cv.width = img.width * scale; cv.height = img.height * scale;
      const g = cv.getContext("2d");
      g.scale(scale, scale); g.drawImage(img, 0, 0);
      cv.toBlob((b) => (b ? ok(b) : fail(new Error("PNG failed"))), "image/png");
    };
    img.onerror = () => fail(new Error("could not render the picture"));
    img.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(svg);
  });
}

export function download(name, blobOrText, type = "application/octet-stream") {
  const blob = blobOrText instanceof Blob ? blobOrText : new Blob([blobOrText], { type });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob); a.download = name;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}
