import { test } from "node:test";
import assert from "node:assert/strict";
import { decode, encode, moveData, makeText, makeShape, sanitize, plain, isText, readItem, writeItem, wrapped, backOf, pageBack, inkOn } from "../src/lib/texts.js";

const SAMPLE = '<div id="customText1" class="customShape customText context-menu" data-path="1" style="position:absolute;top:150px;left:120px;width:200px;height:40px;z-index:1001"><p align="center" style="color:#000;font-size:14px">plain</p></div>';
const b64 = (s) => Buffer.from(s, "utf8").toString("base64");

test("decode reads a stored text object: box and inner html", () => {
  const d = decode(b64(SAMPLE));
  assert.deepEqual([d.left, d.top, d.width, d.height], [120, 150, 200, 40]);
  assert.match(d.inner, /plain/);
  assert.equal(d.kind, "text");
});

test("a note that is not base64 is empty, and the page can still draw the lab (final audit C-03)", () => {
  const B = globalThis.Buffer;
  try {
    globalThis.Buffer = undefined;                                             // as in a browser
    for (const bad of ["%%%", "not base64!", "/w=="]) { const d = decode(bad); assert.equal(typeof d.html, "string"); assert.equal(readItem(bad), null); }
    assert.equal(decode(btoa(unescape(encodeURIComponent("<div>caf\u00e9</div>")))).inner, "caf\u00e9");
  } finally { globalThis.Buffer = B; }
});

test("encode is the inverse of decode, with unicode", () => {
  assert.equal(decode(encode("<div style=\"left:1px;top:2px\">été ✓</div>")).inner.includes("été ✓"), true);
});

test("moveData changes only left/top", () => {
  const d = decode(moveData(b64(SAMPLE), 300, 40));
  assert.deepEqual([d.left, d.top, d.width], [300, 40, 200]);
  assert.match(d.inner, /plain/);
});

test("makeText and makeShape produce the stored format", () => {
  const t = decode(makeText(7, "Hello <b>", 10, 20));
  assert.equal(t.kind, "text");
  assert.equal(plain(t.inner), "Hello <b>");
  const s = decode(makeShape(8, "circle", "#0891b2", 50, 60));
  assert.equal(s.kind, "circle");
  assert.deepEqual([s.left, s.top], [50, 60]);
});

test("sanitize strips scripts, handlers and javascript: links", () => {
  const out = sanitize('<p onclick="x()">a<script>x()</script><a href="javascript:x()">b</a><a href="https://e.org">c</a></p>');
  assert.ok(!/onclick|<script|javascript:/i.test(out), out);
  assert.match(out, /https:\/\/e\.org/);
});

test("only a text object is a text: shapes never go to the text editor (F5)", () => {
  assert.equal(isText(makeText(1, "Core site", 0, 0)), true);
  for (const t of ["square", "circle", "line"]) assert.equal(isText(makeShape(2, t, "#0891b2", 0, 0)), false, t);
});

test("a note saved percent-encoded by an older page reads as its text; a note that only holds %20 keeps it", () => {
  const old = b64(encodeURIComponent(SAMPLE));                            // the labfabric example labs (12-20): drawn as "%3B%20..."
  assert.deepEqual(decode(old), decode(b64(SAMPLE)));
  assert.equal(decode(moveData(old, 300, 40)).left, 300, "moved, it is written back plain");
  assert.ok(decode(encode('<div style="left:1px;top:2px">GET /a%20b</div>')).inner.includes("a%20b"));
  assert.ok(decode(b64("%3Cdiv%ZZ")).html.startsWith("%3Cdiv"), "not readable: as it is, never an error");
});

test("a note saved without its size is as large as its words, on one line (the example labs, 12-20)", () => {
  const raw = '<div id="customText4" class="customShape customText" style="display: inline; position: absolute; left: 291px; top: 51px; z-index: 1001;"><p align="center" style="font-size: 35px; font-weight: bold;">Cisco Discovery Protocol   </p>'
    + '<div class="ui-resizable-handle ui-resizable-e" style="z-index: 90;"></div><div class="ui-resizable-handle ui-resizable-s"></div></div>';
  const d = decode(b64(raw)), it = readItem(b64(raw));
  assert.ok(d.bare && d.width > 24 * 6.5 * 35 / 11 && d.height >= 45 && d.height < 60, `${d.width} x ${d.height}`);
  assert.equal(it?.text, "Cisco Discovery Protocol", "the old page's handles make it no foreign drawing");
  assert.deepEqual(wrapped("Cisco Discovery Protocol", it.width, it.size), ["Cisco Discovery Protocol"]);
  const two = decode(b64('<div style="left:0px;top:0px;width:120px"><p style="font-size:14px">one two three four five six</p></div>'));
  assert.ok(two.width === 120 && two.height > 19, "its width is kept, its height follows the words");
  const shape = decode(b64('<div class="customShape" style="left:1px;top:1px"><svg width="300" height="90"><rect x="0" y="0" width="300" height="90"></rect></svg></div>'));
  assert.deepEqual([shape.width, shape.height], [300, 90]);
});

test("wrapped text loses no word", () => {
  const t = "a wonderfully-long-word-that-fits-nowhere and the rest\n\nnext";
  assert.equal(wrapped(t, 60, 14).join(" ").replace(/\s+/g, " "), t.replace(/\s+/g, " "));
});

test("a note another program saved with a width has a little more room: its letters were narrower than ours", () => {
  const raw = (cls) => b64(`<div class="customShape customText ${cls}" style="left:1px;top:1px;width:58px;height:40px"><p align="center" style="font-size:20px">Trunk</p></div>`);
  const it = readItem(raw("jtk-draggable"));
  assert.deepEqual([it.left, it.width, readItem(raw("")).width], [-2, 65, 58]);
  assert.equal(readItem(writeItem(1, it)).width, 65, "once, not at every edit");
});

test("a note keeps its own background, through an edit too", () => {
  const raw = (bg) => b64(`<div class="customShape customText" style="left:1px;top:1px;width:90px;height:40px"><p style="color:#000000;background-color:${bg};font-size:20px">VTP</p></div>`);
  const it = readItem(raw("#ffffff"));
  assert.equal(it.back, "#ffffff");
  assert.equal(readItem(writeItem(1, { ...it, text: "VTP Client" })).back, "#ffffff");
  assert.equal(backOf(it, [it], true), "#ffffff");
  assert.equal(readItem(raw("rgba(255, 255, 255, 0)")).back, undefined);
});

test("words that would vanish on the theme's ground get a plate, those that can be read do not", () => {
  const note = (color) => ({ kind: "text", left: 100, top: 100, width: 100, height: 30, color }), box = (fill, o = 1) => ({ kind: "rect", left: 50, top: 50, width: 300, height: 200, fill, fillOpacity: o });
  for (const [color, dark, light] of [["#0000ff", true, false], ["#000000", true, false], ["#ffffff", false, true], ["#ff0000", false, false], ["#00ff00", false, false], ["", false, false], ["tomato", false, false]]) {
    const n = note(color);
    assert.deepEqual([!!backOf(n, [n], true), !!backOf(n, [n], false)], [dark, light], color);
  }
  const n = note("#000000");
  assert.equal(backOf(n, [box("#ffffff"), n], true), "", "a filled box is its ground");
  assert.ok(backOf(n, [box("#ffffff", 0.1), n], true), "a box one sees through is not");
});

test("a note saved without a size is as large as its new words after an edit", () => {
  const d = readItem(b64(`<div class="customShape customText" style="left:5px;top:6px"><p style="font-size:35px">LAB:</p></div>`));
  const w = readItem(writeItem(1, { ...d, text: "LAB: a much longer title than before" }));
  assert.ok(w.bare && w.width > d.width * 4, `${d.width} -> ${w.width}`);
  assert.equal(wrapped(w.text, w.width, w.size).length, 1);
  assert.equal(readItem(writeItem(1, { ...d, width: 90, height: 40, bare: false })).width, 90, "resized by hand: that size");
});

test("a size that is no number is no size", () => {
  const d = decode(b64(`<div class="customShape customText" style="left:1.2.3px;top:1px;width:${"9".repeat(400)}px;height:40px"><p>x</p></div>`));
  assert.ok([d.left, d.top, d.width, d.height].every(Number.isFinite), JSON.stringify([d.left, d.width]));
});

test("dark words of a page without a ground of its own get one; a page with its own, or with light words too, is left", () => {
  const note = (inner) => decode(b64(`<div class="customShape customText" style="left:1px;top:1px;width:90px;height:40px">${inner}</div>`));
  assert.ok(pageBack(note('<p><b style="color:black">A</b> <i style="color:#000080">B</i></p>'), [], true));
  assert.equal(pageBack(note('<p><b style="color:black">A</b></p>'), [], false), "");
  assert.equal(pageBack(note('<p style="background:#fff"><b style="color:black">A</b></p>'), [], true), "");
  assert.equal(pageBack(note('<p><b style="color:black">A</b> <i style="color:#ffffff">B</i></p>'), [], true), "");
});

test("a centred note of the old page keeps its lines: the spaces that pushed one about go, its colour and size stay", () => {
  const raw = (cls, align = "center") => b64(`<div class="customShape customText${cls}" style="left:1px;top:1px;width:160px;height:60px"><p align="${align}" style="color:#000000;font-size:15px">sub-interface<br>&nbsp;&nbsp;0/0.1<br>      0/0.2 -  10.2.2.100</p></div>`);
  const it = readItem(raw(" ui-resizable"));
  assert.deepEqual([it.text, it.color, it.size, it.align], ["sub-interface\n0/0.1\n0/0.2 -  10.2.2.100", "#000000", 15, "center"]);
  assert.match(readItem(raw("")).text, /\n {6}0\/0\.2/, "a note written here keeps its spaces");
  assert.match(readItem(raw(" ui-resizable", "left")).text, /\n {6}0\/0\.2/, "so does an indented list");
});

test("words without a colour read on the ground drawn behind them", () => {
  const raw = (bg) => b64(`<div class="customShape customText" style="left:1px;top:1px;width:90px;height:40px"><p style="background-color:${bg};font-size:20px">VTP</p></div>`);
  for (const [bg, ink] of [["#ffffff", "#17262e"], ["#000000", "#e8edf0"], ["white", "#17262e"], ["lightyellow", "#17262e"], ["#909090", "#17262e"], ["", ""]]) {
    const it = readItem(raw(bg));
    assert.deepEqual([it.color, inkOn(backOf(it, [it], true))], ["", ink], bg);
  }
  const page = decode(b64('<div class="customShape customText" style="left:1px;top:1px;width:90px;height:40px"><p>Title</p><p style="color:#000">body</p></div>'));
  assert.equal(inkOn(pageBack(page, [], true)), "#17262e", "its title has no colour: it stands on the plate too");
});

test("a drawing from a downloaded lab file runs nothing, however its handler is written (final audit C-01)", () => {
  for (const bad of ['<img/src=x/onerror=x()>', '<svg/onload=x()>', '<svg\n/onload="x()"/>', "<img src='x'onerror='x()'>", '<a href="java&#115;cript:x()">a</a>', '<a href=" javascript:x()">a</a>',
    '<svg><style><img src=x onerror=x()></style></svg>', '<svg><animate onbegin=x() /></svg>', '<img src="x" title="a>b" onerror=x()>', '<p title="</p><img src=x onerror=x()>">t</p>', '<script>x()', '<iframe srcdoc="<p>a">',
    '<foreignObject><body onload=x()>', '<!--><img src=x onerror=x()>-->', '<img src=x onerror="x()"', '<math><mtext><img src=x onerror=x()></math>']) {
    const out = sanitize(bad), tags = out.match(/<[^>]*>/g) || [];
    assert.ok(!tags.some((t) => /[\s"'\/]on[a-z]+\s*=/i.test(t.replace(/"[^"]*"/g, '""')) || /script:|srcdoc|<(script|style|iframe|math|animate|foreignobject)/i.test(t)), `${bad} -> ${out}`);
  }
});

test("what a drawing really uses stays: text styles, tables, pictures, svg shapes with arrows", () => {
  const same = ['<p align="center" style="color:#000;font-size:14px">Core <b>site</b><br>2 &lt; 3 &amp; 4</p>', '<table border="1"><tr><td colspan="2">a</td></tr></table>', '<img src="data:image/png;base64,AAAA" width="20">',
    '<svg width="9" height="9" viewbox="0 0 9 9"><defs><marker id="a" orient="auto"><path d="M0,0 L9,3"/></marker></defs><line x1="0" y1="1" x2="9" y2="1" stroke="#f00" stroke-width="3" stroke-dasharray="5,5" marker-end="url(#a)"/></svg>'];
  for (const s of same) assert.equal(sanitize(s), s);
  assert.equal(sanitize("1 < 2"), "1 &lt; 2");
});
