import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { svgString, bounds, inlineIcons } from "../src/lib/exporter.js";
import { links } from "../src/lib/model.js";

const LAB = JSON.parse(readFileSync(new URL("./sample.json", import.meta.url)));

test("bounds cover every node and visible network with a margin", () => {
  const b = bounds(LAB, 40);
  assert.ok(b.x <= 220 - 40 && b.y <= 120 - 40 && b.x + b.w >= 620 + 60 + 40 && b.y + b.h >= 300 + 70, JSON.stringify(b));
});

test("svg export contains every node name, a line per link and each device drawn", () => {
  const icons = { "/images/icons/twinax-affinity-square-blue-client.svg": "data:image/png;base64,AAA", "/images/icons/twinax-affinity-square-blue-firewall.svg": "data:image/png;base64,BBB", "/images/icons/twinax-affinity-square-blue-lan.svg": "data:image/png;base64,CCC" };
  const s = svgString(LAB, links(LAB), { icons, running: new Set([1]) });
  assert.ok(s.startsWith("<svg"), s.slice(0, 40));
  for (const n of ["PC1", "PC2", "FW1", "LAN"]) assert.ok(s.includes(`>${n}<`), n);
  assert.equal((s.match(/<path data-cable="" /g) || []).length, links(LAB).length);      // one path per cable
  assert.equal((s.match(/<g data-device=/g) || []).length, Object.keys(LAB.nodes).length);                 // each device drawn, in its state
  assert.ok(!s.includes("/images/"), "a picture that needs the server");
  assert.match(s, /viewBox="-?\d+ -?\d+ \d+ \d+"/);
});

test("names are escaped", () => {
  const lab = structuredClone(LAB);
  lab.nodes["1"].name = "<x&y>";
  const s = svgString(lab, links(lab), { icons: {} });
  assert.ok(s.includes("&lt;x&amp;y&gt;"));
});

test("the picture draws what the canvas draws: cable styles and drawings (review 2026-12-02)", async () => {
  const { writeItem, newItem, ABOVE } = await import("../src/lib/texts.js");
  const { styleKey } = await import("../src/lib/linkstyles.js");
  const lab = structuredClone(LAB), ls = links(lab), l = ls[0];
  lab.texts = { 1: { id: 1, type: "square", data: writeItem(1, { ...newItem("ellipse", { left: 10, top: 10, width: 100, height: 60 }), stroke: "#e11d48", dash: "dashed", rotation: 30 }) },
                2: { id: 2, type: "text", data: writeItem(2, { ...newItem("text", { left: 0, top: 0, width: 200, height: 40 }, ABOVE), text: "Site A\n10.0.0.0/24", bold: true }) } };
  const s = svgString(lab, ls, { icons: {}, styles: { [styleKey(l)]: { color: "#b42318", width: 4, dash: "dashed", shape: "curved", bend: 30, label: "uplink" } } });
  assert.match(s, /<path data-cable="" d="M[^"]* Q[^"]*" fill="none" stroke="#b42318" stroke-width="4"[^>]*stroke-dasharray="8 5"/);
  assert.ok(s.includes(">uplink<"));
  assert.match(s, /rotate\(30 50 30\)[^>]*><ellipse data-drawing="ellipse"[^>]*stroke="#e11d48"[^>]*stroke-dasharray="8 5"/);
  assert.ok(s.indexOf('data-drawing="text"') > s.lastIndexOf("<image"), "a drawing in front of the devices is drawn after them");
  assert.ok(s.indexOf('data-drawing="ellipse"') < s.indexOf("data-cable"), "a drawing behind is drawn first");
  assert.ok(s.includes(">Site A<") && s.includes(">10.0.0.0/24<") && s.includes('font-weight="700"'));
  const ortho = svgString(lab, ls, { icons: {}, styles: { [styleKey(l)]: { shape: "orthogonal" } } });
  assert.match(ortho, /<path data-cable="" d="M[^"]* [HV][^"]*"/);
});

// curved cables (owner 12-02): the export draws every cable with the canvas's own layout (a ring and a parallel pair)
import { cablePath, cableLayout, shapeOf } from "../src/lib/geometry.js";
import { styleFor, labShapeOf } from "../src/lib/linkstyles.js";
test("the export's cable paths are the canvas's: the same cablePath with the same layout, single cables straight and pairs curved by default, all straight when the lab says so", () => {
  const node = (id, left, top, ifs) => ({ id, name: `R${id}`, template: "vios", left, top, interfaces: ifs });
  const lab = { nodes: {
      1: node(1, 0, 0, { 0: { name: "Gi0/0", network_id: 11 }, 1: { name: "Gi0/1", network_id: 14 }, 2: { name: "Gi0/2", network_id: 15 }, 3: { name: "Gi0/3", network_id: 16 } }),
      2: node(2, 300, 0, { 0: { name: "Gi0/0", network_id: 11 }, 1: { name: "Gi0/1", network_id: 12 }, 2: { name: "Gi0/2", network_id: 15 }, 3: { name: "Gi0/3", network_id: 16 } }),
      3: node(3, 300, 300, { 0: { name: "Gi0/0", network_id: 12 }, 1: { name: "Gi0/1", network_id: 13 } }),
      4: node(4, 0, 300, { 0: { name: "Gi0/0", network_id: 13 }, 1: { name: "Gi0/1", network_id: 14 } }) },
    networks: Object.fromEntries([11, 12, 13, 14, 15, 16].map((id) => [id, { id, name: `p${id}`, visibility: 0, left: 0, top: 0 }])), texts: {} };
  const L = links(lab), center = (e) => ({ x: lab.nodes[e.node].left + 48, y: lab.nodes[e.node].top + 32 });
  for (const styles of [{}, { lab: { shape: "straight" } }]) {
    const lays = cableLayout(L, center, (l) => styleFor(styles, l), labShapeOf(styles));
    const want = L.map((l) => cablePath(center(l.a), center(l.b), shapeOf(styleFor(styles, l), labShapeOf(styles)), 0, lays.get(l.id)).d);
    const got = [...svgString(lab, L, { icons: {}, styles }).matchAll(/<path data-cable="" d="([^"]+)"/g)].map((m) => m[1]);
    assert.deepEqual(got, want);
    assert.equal(new Set(got).size, got.length, "two cables share a path");                // the pairs 1-2 do not overlap
    assert.equal(got.filter((d) => /Q/.test(d)).length, styles.lab ? 0 : 3, got.join(" | "));                      // the three between 1 and 2
  }
});

test("a symbol this server has no file for is exported as its kind's, never a blank (recheck 8)", async () => {
  const asked = [], old = [globalThis.fetch, globalThis.FileReader];
  globalThis.fetch = async (u) => { asked.push(u); return { ok: !u.includes("gone"), status: 404, blob: async () => u }; };
  globalThis.FileReader = class { readAsDataURL(b) { this.result = "data:" + b; this.onload(); } };
  try {
    const got = await inlineIcons(["/images/icons/uploaded/acme/gone-switch.svg", "/images/icons/uploaded/gone-firewalls/a.svg", "/images/icons/there.svg"]);
    assert.match(JSON.stringify(got), /data:\/images\/icons\/twinax-affinity-square-blue-switch\.svg/);
    assert.match(JSON.stringify(got), /data:\/images\/icons\/twinax-affinity-square-blue-firewall\.svg/);   // the pack's name counts, as on the canvas
    assert.match(JSON.stringify(got), /data:\/images\/icons\/there\.svg/);
  } finally { [globalThis.fetch, globalThis.FileReader] = old; }
});

// Found 2026-12-19: a cable's mark without a value (<path data-cable d=...>) is fine in a page and not in a file: no PNG could be
// made, and other programs refused the SVG. Every tag of the file is read as XML reads it.
function xmlFault(s) {
  const open = [];
  for (const [tag, close, name, attrs, self] of s.matchAll(/<(\/?)([\w:-]+)((?:[^<>"]|"[^"]*")*?)(\/?)>/g)) {
    if (close) { if (open.pop() !== name) return `${tag} closes nothing`; continue; }
    if (!/^(?:\s+[\w:-]+="[^"<]*")*\s*$/.test(attrs)) return tag;
    if (!self) open.push(name);
  }
  return open.length ? `<${open.at(-1)}> is never closed` : "";
}
test("the exported file is XML any program reads: styled cables, drawings, every kind of device, a networks' own names", async () => {
  const { writeItem, newItem } = await import("../src/lib/texts.js"), { GLYPHS } = await import("../src/lib/glyphs.js"), { styleKey } = await import("../src/lib/linkstyles.js");
  assert.notEqual(xmlFault("<svg><path data-cable d=\"M0\"/></svg>"), "");
  const lab = structuredClone(LAB), ls = links(lab);
  Object.keys(GLYPHS).forEach((k, i) => { lab.nodes[100 + i] = { id: 100 + i, name: `a "${k}" <&>`, left: i * 100, top: 600, icon: `twinax-affinity-square-blue-${k}.svg`, template: "x", interfaces: {} }; });
  lab.texts = { 1: { id: 1, type: "text", data: writeItem(1, { ...newItem("text", { left: 0, top: 0, width: 200, height: 40 }), text: 'a "b" <c> & d' }) }, 2: { id: 2, type: "line", data: writeItem(2, newItem("line", { left: 0, top: 0, width: 90, height: 10 })) } };
  const s = svgString(lab, ls, { icons: {}, running: new Set([1, 101]), styles: { [styleKey(ls[0])]: { dash: "dashed", label: 'x "y" <z>' } }, colors: { fill: "#123456" } });
  assert.equal(xmlFault(s), "");
  assert.ok(!s.includes("var("), "a colour only the page knows");
  assert.equal((s.match(/data-state="running"/g) || []).length, 2);
});

test("a note in the picture: on its lines, with its ground, and made elsewhere a line per paragraph (example labs, 12-20)", () => {
  const b64 = (t) => Buffer.from(t).toString("base64"), lab = { nodes: {}, networks: {}, texts: {
    1: { id: 1, data: b64('<div style="left:0px;top:0px;width:400px;height:40px"><p style="color:#000000;font-size:20px">Core</p></div>') },
    2: { id: 2, data: b64('<div style="left:0px;top:90px;width:400px;height:60px"><div>\n<b>First</b>\n</div><div>Second &amp; last</div></div>') } } };
  const dark = svgString(lab, [], { colors: { bg: "#101b21", text: "#eeeeee" } }), light = svgString(lab, [], { colors: { bg: "#f3f5f7" } });
  assert.match(dark, /<rect [^>]*fill="#e8edf0"\/><text data-drawing="text"/);
  assert.doesNotMatch(light, /#e8edf0|#17262e/);
  assert.match(light, />First<\/tspan><tspan [^>]*>Second &amp; last<\/tspan>/);
});

test("the picture holds every line of a note that takes more room than its box", () => {
  const words = "a long sentence of the lab's author that goes on and on ".repeat(5).trim(), note = (inner, st = "") => Buffer.from(`<div class="customShape customText" style="left:0px;top:300px;width:200px;height:40px${st}">${inner}</div>`).toString("base64");
  for (const data of [note(`<p style="font-size:14px">${words}</p>`), note(`<h2>${words}</h2><ul><li>x</li></ul>`)]) {
    const s = svgString({ nodes: {}, networks: {}, texts: { 1: { id: 1, data } } }, [], {}), [, y, , h] = /viewBox="(-?\d+) (-?\d+) (\d+) (\d+)"/.exec(s).slice(1).map(Number);
    const rows = [...s.matchAll(/<tspan/g)].length, plain = /<tspan x="[^"]+" y="/.test(s);
    assert.ok(rows >= 7, `${rows} lines`);
    assert.ok(y + h >= 300 + rows * (plain ? 18 : 1.3 * 14), `${rows} lines end under ${y + h}`);
  }
  const b = /viewBox="(-?\d+) (-?\d+) (\d+) (\d+)"/.exec(svgString({ nodes: {}, networks: {}, texts: { 1: { id: 1, data: note(`<p style="font-size:14px">${words}</p>`, ";transform:rotate(90deg)") } } }, [], {})).slice(1).map(Number);
  assert.ok(b[0] < -40, `turned, its lines reach past the left of its box: ${b[0]}`);
});

test("words without a colour are written in an ink that reads on their own background", () => {
  const data = Buffer.from('<div class="customShape customText" style="left:0px;top:0px;width:90px;height:40px"><p style="background-color:#ffffff;font-size:20px">VTP</p></div>').toString("base64");
  assert.match(svgString({ nodes: {}, networks: {}, texts: { 1: { id: 1, data } } }, [], { colors: { bg: "#101b21", text: "#eeeeee" } }), /fill="#17262e"><tspan/);
});

test("the state's mark of a device with a picture of its own is where the drawing puts it (review, 12-20)", async () => {
  const { ART_EDGES } = await import("../src/lib/sizes.js"), canvas = readFileSync(new URL("../src/Canvas.svelte", import.meta.url), "utf8");
  assert.ok(canvas.includes("${b.x1 - 7} ${b.y0 + 9}"), "the drawing's own place");
  const s = svgString({ nodes: { 1: { id: 1, name: "X", left: 100, top: 200, icon: "uploaded/my-own.png", template: "nothing" } }, networks: {} }, []);
  assert.ok(s.includes(`cx="${100 + ART_EDGES.x1 - 7}" cy="${200 + ART_EDGES.y0 + 9}"`), s.match(/<circle data-state[^>]*>/)?.[0]);
});
