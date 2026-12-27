import { textWidth } from "./labels.js";

// Text objects and shapes, stored the way a `.unl` stores them: base64 of an HTML <div> whose inline style holds
// its position and size. twinax reads and writes that format so the legacy UI keeps showing the same objects.
const b64e = (s) => (typeof Buffer !== "undefined" ? Buffer.from(s, "utf8").toString("base64") : btoa(unescape(encodeURIComponent(s))));
const b64raw = (s) => (typeof Buffer !== "undefined" ? Buffer.from(s || "", "base64").toString("utf8") : new TextDecoder().decode(Uint8Array.from(atob(s || ""), (c) => c.charCodeAt(0))));

// Older pages saved a note percent-encoded under its base64 (the example labs of 12-20, drawn as "%3B%20…"): undone when the whole note
// is. A note that only holds "%20" in its words starts with a tag and stays as it is.
const b64d = (s) => { let t; try { t = b64raw(s); } catch (e) { return ""; }     // not base64: an empty note, never a lab without its drawing (C-03)
  if (!/^\s*%3C/i.test(t)) return t; try { return decodeURIComponent(t); } catch (e) { return t; } };

const px = (style, k) => { const m = new RegExp(`(?:^|;)\\s*${k}\\s*:\\s*(-?[\\d.]+)px`, "i").exec(style || ""); const v = m ? Math.round(Number(m[1])) : NaN; return Number.isFinite(v) ? v : null; };

// the words of a page, a line per paragraph
export const paragraphs = (html) => unesc(String(html || "").replace(/\s+/g, " ").replace(/<\/(p|div|li|tr|h\d)>/gi, "\n").replace(/<br\s*\/?>/gi, "\n").replace(/<[^<>]*>/g, "")).split("\n").map((l) => l.trim()).filter(Boolean);
// a text as the lines it takes in a width (1.12: bold); a word wider than that stays whole
export function wrapped(text, width, size) {
  const fits = (l) => (textWidth(l) * size * 1.12) / 11 <= width;
  return String(text || "").split("\n").flatMap((l) => l.split(" ").reduce((out, w) => { const n = out.length ? `${out.at(-1)} ${w}` : w; if (!out.length || !fits(n)) out.push(w); else out[out.length - 1] = n; return out; }, []));
}

// the notes' boxes a name keeps off (namesPlaced); a page as large as a card is not one line to keep readable, but its words are
export const noteBoxes = (list) => list.map(({ it, d }) => (it ? it.kind === "text" && it : d.kind === "text" && d)).filter(Boolean).map((b) => ({ x0: b.left, x1: b.left + b.width, y0: b.top, y1: b.top + b.height }));

// A note saved without its size is as large as its words (a browser did that for the program it was made in; drawn in a made-up
// box of 160 x 40 its title was cut to "LAB:", 12-20). given: the width it was saved with, its words wrap there.
function natural(inner, given) {
  const svg = /^\s*<svg([^>]*)>/i.exec(inner);
  if (svg) return { width: num(attr(svg[1], "width"), 160), height: num(attr(svg[1], "height"), 40) };
  const size = Math.max(0, ...[...inner.matchAll(/font-size\s*:\s*([\d.]+)px/gi)].map((m) => Number(m[1]))) || 14;
  const lines = paragraphs(inner), width = given ?? Math.ceil(Math.max(size, ...lines.map((l) => (textWidth(l) * size * 1.12) / 11))) + 4;
  return { width, height: Math.ceil(Math.max(1, wrapped(lines.join("\n"), width, size).length) * size * 1.3) };
}

export function decode(data) {
  const html = b64d(data);
  const outer = /^\s*<div([^>]*)>([\s\S]*)<\/div>\s*$/i.exec(html);
  const attrs = outer ? outer[1] : "";
  const style = (/style="([^"]*)"/i.exec(attrs) || [])[1] || "";
  const inner = (outer ? outer[2] : html).replace(/<div class="ui-resizable-handle[\s\S]*$/i, "");      // the old page's own handles, saved with it
  const w = px(style, "width"), h = px(style, "height"), own = w == null || h == null ? natural(inner, w) : null;
  const kind = /<circle|ellipse/i.test(inner) ? "circle" : /<line/i.test(inner) ? "line" : /<rect/i.test(inner) && /customShape(?!.*customText)/.test(attrs) ? "square" : "text";
  return { html, inner, style, kind, left: px(style, "left") ?? 0, top: px(style, "top") ?? 0, width: w ?? own.width, height: h ?? own.height, bare: w == null, foreign: /ui-resizable|jtk-/.test(attrs) };
}

export const encode = (html) => b64e(html);

// Only a text object opens the text editor: a box, ellipse or line given to it came back as plain text and lost its
// shape on Enter (design audit 2026-11-30, F5). Shapes get their own style editor.
export const isText = (data) => decode(data).kind === "text";

export function moveData(data, left, top) {
  const html = b64d(data).replace(/(style="[^"]*?)\btop\s*:\s*-?[\d.]+px/i, `$1top:${Math.round(top)}px`)
    .replace(/(style="[^"]*?)\bleft\s*:\s*-?[\d.]+px/i, `$1left:${Math.round(left)}px`);
  return b64e(html);
}

const esc = (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

export function makeText(id, text, left, top) {
  return b64e(`<div id="customText${id}" class="customShape customText context-menu" data-path="${id}" style="position:absolute;top:${Math.round(top)}px;left:${Math.round(left)}px;width:180px;height:36px;z-index:1001"><p align="center" style="vertical-align:top;color:#1e293b;font-size:14px">${esc(text)}</p></div>`);
}

export function makeShape(id, type, color, left, top) {
  const w = type === "line" ? 160 : 120, h = type === "line" ? 10 : 90;
  const body = type === "circle" ? `<ellipse cx="${w / 2}" cy="${h / 2}" rx="${w / 2 - 2}" ry="${h / 2 - 2}" stroke="${color}" stroke-width="2" fill="${color}" fill-opacity="0.08"></ellipse>`
    : type === "line" ? `<line x1="0" y1="${h / 2}" x2="${w}" y2="${h / 2}" stroke="${color}" stroke-width="3"></line>`
    : `<rect x="1" y="1" width="${w - 2}" height="${h - 2}" rx="6" stroke="${color}" stroke-width="2" fill="${color}" fill-opacity="0.08"></rect>`;
  return b64e(`<div id="customShape${id}" class="customShape context-menu" data-path="${id}" style="position:absolute;top:${Math.round(top)}px;left:${Math.round(left)}px;width:${w}px;height:${h}px;z-index:1000"><svg width="${w}" height="${h}">${body}</svg></div>`);
}

// A drawing made elsewhere, as safe HTML. Written again from the tags and attributes a drawing needs: a list of what to remove
// always misses one form (final audit: `<img/onerror=...>` in a downloaded lab file passed the old one).
const TAGS = new Set(("p,div,span,br,b,i,u,s,em,strong,small,sub,sup,h1,h2,h3,h4,h5,h6,ul,ol,li,a,hr,blockquote,pre,code,font,center,table,thead,tbody,tr,td,th,img," +
  "svg,g,defs,marker,rect,ellipse,circle,line,path,polygon,polyline,text,tspan").split(","));
const ATTRS = new Set(("style,align,valign,href,target,title,alt,src,width,height,color,size,face,border,colspan,rowspan,cellpadding,cellspacing," +
  "x,y,x1,y1,x2,y2,dx,dy,cx,cy,r,rx,ry,d,points,transform,viewbox,preserveaspectratio,fill,opacity,text-anchor,dominant-baseline," +
  "marker-start,marker-mid,marker-end,markerwidth,markerheight,refx,refy,orient").split(","));
const LINK = /^(https?:|mailto:|tel:|telnet:|ssh:|vnc:|rdp:|#|\/(?![\/\\]))/i, PICTURE = /^(https?:|data:image\/(png|jpe?g|gif|webp);|\/(?![\/\\]))/i;
const BAD_STYLE = /url\(|expression|javascript|@import|\\|&|position\s*:\s*(fixed|sticky)/i;
export function sanitize(html) {
  const text = (s) => s.replace(/</g, "&lt;").replace(/>/g, "&gt;");
  const src = String(html || "").replace(/<!--[\s\S]*?(-->|$)/g, "").replace(/<(script|style|iframe|object|embed|noscript|template)\b[\s\S]*?(<\/\1\s*>|$)/gi, "")
    .replace(/<div class="ui-resizable[\s\S]*$/i, "");
  let out = "", at = 0;
  for (const m of src.matchAll(/<(\/?)([a-z][^\s\/<>]*)(?=[\s\/>])((?:=\s*(?:"[^"]*"|'[^']*')|=(?!\s*["'])|[^=<>])*)>/gi)) {      // a quote counts after "=" only, as in a browser (V-38: a stray one made text of the tag); no "<" in a tag: a run of "<a <a" was read to its end from each one (V-8)
    out += text(src.slice(at, m.index));
    at = m.index + m[0].length;
    const tag = m[2].toLowerCase();
    if (!TAGS.has(tag)) continue;
    if (m[1]) { out += `</${tag}>`; continue; }
    out += `<${tag}`;
    for (const a of m[3].matchAll(/([^\s"'>\/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+)))?/g)) {
      const name = a[1].toLowerCase(), v = (a[2] ?? a[3] ?? a[4] ?? "").trim();
      if (!ATTRS.has(name) && !/^(font|stroke|fill)-[a-z]+$/.test(name) && !/^stroke$/.test(name) && !(name === "id" && tag === "marker")) continue;
      if (name === "href" && !LINK.test(v) || name === "src" && !PICTURE.test(v)) continue;
      const kept = name === "style" ? v.replace(/&quot;/g, "'").split(";").filter((x) => !BAD_STYLE.test(x)).join(";") : v;
      out += ` ${name}="${text(kept).replace(/"/g, "&quot;")}"`;
    }
    out += /\/\s*$/.test(m[3]) ? "/>" : ">";
  }
  return out + text(src.slice(at));
}

export const plain = (html) => String(html || "").replace(/<[^<>]*>/g, "").replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&amp;/g, "&").trim();

// ---------------------------------------------------------------- drawings as GNS3 edits them (F8, U35)
// A text or a shape read into plain values the Style dialog edits, and written back in the same stored format (so imported
// labs, and labs made before this, load as before). An item this code cannot read exactly (rich HTML, several shapes in
// one, an unknown element) reads as null: it can be moved and deleted, never rewritten (the F5 lesson).
// Colours: "" = the theme's own colour (follows Light and Dark); "#rrggbb" = the user's colour, kept in every theme.
export const FONTS = { "": "var(--font-ui)", serif: "Georgia, 'Times New Roman', serif", mono: "var(--font-mono)" };
const FONT_CSS = { serif: "Georgia, serif", mono: "monospace" };
export const DASHES = { "": "", dashed: "8 5", dotted: "2 4", none: "" };
export const MIN_SIZE = 12;
export const ABOVE = 2000;          // a z-index at or above this draws the item in front of the devices; below, behind them

const attr = (s, k) => { const m = new RegExp(`\\s${k}\\s*=\\s*"([^"]*)"`, "i").exec(s || ""); return m ? m[1] : null; };
const css = (s, k) => { const m = new RegExp(`(?:^|;)\\s*${k}\\s*:\\s*([^;]+)`, "i").exec(s || ""); return m ? m[1].trim() : null; };
const num = (v, d) => { const n = parseFloat(v); return Number.isFinite(n) ? n : d; };
const unesc = (s) => s.replace(/<br\s*\/?>/gi, "\n").replace(/&nbsp;/g, " ").replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, "&");
function hex(c) {
  if (c == null) return null;
  const s = String(c).trim().toLowerCase();
  if (s === "" || s === "currentcolor" || s === "inherit") return "";
  if (/^#[0-9a-f]{6}$/.test(s)) return s;
  if (/^#[0-9a-f]{3}$/.test(s)) return "#" + [...s.slice(1)].map((x) => x + x).join("");
  const m = /^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)/.exec(s);
  if (m) return "#" + m.slice(1, 4).map((x) => Math.min(255, Number(x)).toString(16).padStart(2, "0")).join("");
  return s;                                      // a named colour stays as written
}
const dashOf = (d) => (!d || d === "none" ? "" : Number(String(d).split(/[\s,]+/)[0]) <= 3 ? "dotted" : "dashed");

export function readItem(data) {
  let d;
  try { d = decode(data); } catch (e) { return null; }
  if (!/^\s*<div[^>]*>[\s\S]*<\/div>\s*$/i.test(d.html)) return null;        // not a stored drawing at all
  const st = d.style, rot = /rotate\(\s*(-?[\d.]+)deg\s*\)/i.exec(css(st, "transform") || "");
  const base = { left: d.left, top: d.top, width: d.width, height: d.height, rotation: rot ? num(rot[1], 0) : 0, z: Math.round(num(css(st, "z-index"), 1000)) };
  if (d.kind === "text") {
    const p = /^\s*<p([^>]*)>([\s\S]*?)<\/p>\s*$/i.exec(d.inner);
    const body = p ? p[2] : d.inner, pa = p ? p[1] : "";
    if (/<(?!br\b)[a-z!/]/i.test(body)) return null;            // rich text made elsewhere: not rewritten here
    const ps = attr(pa, "style") || "", fam = (css(ps, "font-family") || "").toLowerCase(), fw = css(ps, "font-weight") || "", bg = css(ps, "background-color"), back = !bg || /transparent|rgba\([^)]*,\s*0(\.0+)?\s*\)/i.test(bg) ? "" : hex(bg);
    if (d.foreign && !d.bare) { base.left -= Math.round(d.width * 0.06); base.width = Math.round(d.width * 1.12); }      // sized for narrower letters than ours: its lines stay its lines
    // spaces that pushed a centred line of the old page about broke it in two here
    const align = (css(ps, "text-align") || attr(pa, "align") || "center").toLowerCase().replace(/^(?!left|right|center).*/, "center"), words = unesc(body).replace(/^\s+|\s+$/g, "");
    return { ...base, kind: "text", ...(back && { back }), ...(d.bare && { bare: true }), text: d.foreign && align === "center" ? words.replace(/[ \t]*\n[ \t]*/g, "\n") : words, color: hex(css(ps, "color")) ?? "",
      size: Math.round(num(css(ps, "font-size"), 14)), bold: /bold|[6-9]00/.test(fw), italic: /italic/i.test(css(ps, "font-style") || ""),
      font: /mono|courier|consol/.test(fam) ? "mono" : /serif/.test(fam) && !/sans/.test(fam) ? "serif" : "",
      align };
  }
  const svg = /^\s*<svg([^>]*)>\s*<(rect|ellipse|circle|line)\b([^>]*?)\/?>\s*(?:<\/\2>)?\s*<\/svg>\s*$/i.exec(d.inner);
  if (!svg) return null;
  const [, , tag, a] = svg, el = tag.toLowerCase();
  const shape = { ...base, stroke: hex(attr(a, "stroke")) ?? "", strokeWidth: num(attr(a, "stroke-width"), el === "line" ? 3 : 2),
    dash: attr(a, "stroke") === "none" ? "none" : dashOf(attr(a, "stroke-dasharray")), opacity: num(css(st, "opacity"), 1) };
  if (el === "line") {
    return { ...shape, kind: "line", ax: num(attr(a, "x1"), 0), ay: num(attr(a, "y1"), 0), bx: num(attr(a, "x2"), d.width), by: num(attr(a, "y2"), 0) };
  }
  const fill = attr(a, "fill");
  // the shape's own geometry inside its box, exactly as stored (review 2026-12-02: a legacy ellipse cx=20 cy=15 rx=10 ry=8
  // was redrawn and saved filling its box). It stays as it is; a resize scales it with the box.
  const n = (k, d) => num(attr(a, k), d);
  const geo = el === "rect" ? { x: n("x", 0), y: n("y", 0), w: n("width", d.width), h: n("height", d.height) }
    : el === "circle" ? { cx: n("cx", d.width / 2), cy: n("cy", d.height / 2), rx: n("r", d.width / 2), ry: n("r", d.height / 2) }
    : { cx: n("cx", d.width / 2), cy: n("cy", d.height / 2), rx: n("rx", d.width / 2), ry: n("ry", d.height / 2) };
  if (el === "circle" && (attr(a, "rx") || attr(a, "ry"))) return null;
  return { ...shape, kind: el === "rect" ? "rect" : "ellipse", fill: !fill || fill === "none" ? "" : hex(fill),
    fillOpacity: !fill || fill === "none" ? 0 : num(attr(a, "fill-opacity"), 1), radius: el === "rect" ? num(attr(a, "rx"), 0) : 0,
    geo: { ...geo, bw: d.width, bh: d.height } };
}

// A shape's geometry for its box now: the stored one, scaled if the box was resized; the box filled (inset by half the
// border) for a new shape. -> rect {x, y, w, h} or ellipse {cx, cy, rx, ry}
export function shapeGeom(it) {
  const sw = it.dash === "none" ? 0 : Number(it.strokeWidth) || 0, g = it.geo;
  if (g) {
    const kx = g.bw ? it.width / g.bw : 1, ky = g.bh ? it.height / g.bh : 1;
    return it.kind === "rect" ? { x: g.x * kx, y: g.y * ky, w: g.w * kx, h: g.h * ky } : { cx: g.cx * kx, cy: g.cy * ky, rx: g.rx * kx, ry: g.ry * ky };
  }
  return it.kind === "rect" ? { x: sw / 2, y: sw / 2, w: Math.max(1, it.width - sw), h: Math.max(1, it.height - sw) }
    : { cx: it.width / 2, cy: it.height / 2, rx: Math.max(1, it.width / 2 - sw / 2), ry: Math.max(1, it.height / 2 - sw / 2) };
}

const r1 = (n) => Math.round(n * 10) / 10, r2 = (n) => Math.round(n * 100) / 100;
function boxStyle(it) {            // a note saved without a size stays without: it is as large as its words, the new ones too
  return `position:absolute;top:${Math.round(it.top)}px;left:${Math.round(it.left)}px;${it.bare ? "" : `width:${Math.round(it.width)}px;height:${Math.round(it.height)}px;`}z-index:${Math.round(it.z)}`
    + (it.rotation ? `;transform:rotate(${r1(it.rotation)}deg)` : "") + (it.opacity != null && it.opacity < 1 ? `;opacity:${r2(it.opacity)}` : "");
}

// The item back in the stored format. id: the text object's id (the stored markup carries it).
export function writeItem(id, it) {
  if (it.kind === "text") {
    const s = [it.color ? `color:${it.color}` : "", it.back ? `background-color:${it.back}` : "", `font-size:${Math.round(it.size || 14)}px`, it.bold ? "font-weight:700" : "",
      it.italic ? "font-style:italic" : "", it.font ? `font-family:${FONT_CSS[it.font] || it.font}` : "", `text-align:${it.align || "center"}`, "margin:0"].filter(Boolean).join(";");
    const body = esc(it.text || "").replace(/\n/g, "<br>");
    return b64e(`<div id="customText${id}" class="customShape customText context-menu" data-path="${id}" style="${boxStyle(it)}"><p align="${it.align || "center"}" style="${s}">${body}</p></div>`);
  }
  const w = Math.round(it.width), h = Math.round(it.height), sw = Math.max(0, Number(it.strokeWidth) || 0);
  const stroke = it.dash === "none" ? 'stroke="none"' : `stroke="${it.stroke || "currentColor"}" stroke-width="${sw}"${DASHES[it.dash] ? ` stroke-dasharray="${DASHES[it.dash]}"` : ""}`;
  let body;
  if (it.kind === "line") body = `<line x1="${r1(it.ax)}" y1="${r1(it.ay)}" x2="${r1(it.bx)}" y2="${r1(it.by)}" ${stroke} stroke-linecap="round"></line>`;
  else {
    const fill = it.fill ? `fill="${it.fill}" fill-opacity="${r2(it.fillOpacity ?? 1)}"` : 'fill="none"', g = shapeGeom(it);
    body = it.kind === "ellipse"
      ? `<ellipse cx="${r2(g.cx)}" cy="${r2(g.cy)}" rx="${r2(g.rx)}" ry="${r2(g.ry)}" ${stroke} ${fill}></ellipse>`
      : `<rect x="${r2(g.x)}" y="${r2(g.y)}" width="${r2(g.w)}" height="${r2(g.h)}" rx="${Math.round(it.radius || 0)}" ${stroke} ${fill}></rect>`;
  }
  return b64e(`<div id="customShape${id}" class="customShape context-menu" data-path="${id}" style="${boxStyle(it)}"><svg width="${w}" height="${h}">${body}</svg></div>`);
}

// What stands behind a note's words: its own background; or, for words of the author's colour that would vanish on this theme's ground (dark
// blue or black in Dark, white in Light; example labs, 12-20), a plate of the other theme's ground. None on a filled shape: that is its ground.
const NAMED = { black: "#000000", navy: "#000080", darkblue: "#00008b", mediumblue: "#0000cd", blue: "#0000ff", midnightblue: "#191970", maroon: "#800000", darkred: "#8b0000", purple: "#800080", indigo: "#4b0082", darkgreen: "#006400", darkslategray: "#2f4f4f", white: "#ffffff", snow: "#fffafa", ivory: "#fffff0", whitesmoke: "#f5f5f5", yellow: "#ffff00",
  lightyellow: "#ffffe0", lightblue: "#add8e6", lightgreen: "#90ee90", lightgray: "#d3d3d3", lightgrey: "#d3d3d3", lightcyan: "#e0ffff", silver: "#c0c0c0", pink: "#ffc0cb", orange: "#ffa500", cyan: "#00ffff", aqua: "#00ffff", lime: "#00ff00", beige: "#f5f5dc", gray: "#808080", grey: "#808080", red: "#ff0000", green: "#008000" };
const lum = (c) => { const m = /^#(..)(..)(..)$/.exec(NAMED[c] || c || ""); if (!m) return null; const [r, g, b] = m.slice(1).map((x) => { const v = parseInt(x, 16) / 255; return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
// the ink for words without a colour of their own on a ground that is not the theme's ("" = the theme's ink)
export const inkOn = (ground) => { const l = lum(ground); return l === null ? "" : l > 0.2 ? "#17262e" : "#e8edf0"; };
export const isDark = (ground) => (lum(ground) ?? 1) < 0.2;
export function backOf(it, all, dark) {
  if (it.back || it.kind !== "text") return it.back || "";
  const l = lum(it.color), x = it.left + it.width / 2, y = it.top + it.height / 2;
  if (l === null || (dark ? (l + 0.05) / 0.06 >= 2.5 : 1 / (l + 0.05) >= 1.1)) return "";
  const on = (s) => s && (s.kind === "rect" || s.kind === "ellipse") && s.fill && s.fillOpacity * (s.opacity ?? 1) >= 0.4 && x > s.left && x < s.left + s.width && y > s.top && y < s.top + s.height;
  return all.some(on) ? "" : dark ? "#e8edf0" : "#17262e";
}

// The same for a note this app does not rewrite: one that brings no ground of its own and whose every colour would vanish.
export function pageBack(d, all, dark) {
  if (d.kind !== "text" || /background|bgcolor/i.test(d.inner)) return "";
  const backs = [...d.inner.matchAll(/(?:[;"'\s]color\s*:|\scolor\s*=)\s*["']?([^;"'>]+)/gi)].map((m) => backOf({ ...d, color: hex(m[1]) }, all, dark));
  return backs.length && backs.every(Boolean) ? backs[0] : "";
}

// The stored `type` of a text object : "text", "circle" or "square" (a line is stored as a square).
export const storedType = (kind) => (kind === "text" ? "text" : kind === "ellipse" ? "circle" : "square");

// A new item of a kind at a box, with the defaults GNS3 uses (no fill, theme border, 2 px), placed behind the devices.
export function newItem(kind, box, z = 1000) {
  const b = { left: Math.round(box.left), top: Math.round(box.top), width: Math.round(Math.max(MIN_SIZE, box.width)), height: Math.round(Math.max(MIN_SIZE, box.height)), rotation: 0, z };
  if (kind === "text") return { ...b, kind, text: "", color: "", size: 14, bold: false, italic: false, font: "", align: "left" };
  if (kind === "line") return { ...b, kind, stroke: "", strokeWidth: 2, dash: "", opacity: 1, ax: box.ax ?? 0, ay: box.ay ?? b.height / 2, bx: box.bx ?? b.width, by: box.by ?? b.height / 2 };
  return { ...b, kind, stroke: "", strokeWidth: 2, dash: "", opacity: 1, fill: "", fillOpacity: 0.15, radius: 0 };
}
