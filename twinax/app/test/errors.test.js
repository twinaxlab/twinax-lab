import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { humanize, readable, SENTENCE } from "../src/lib/api.js";

test("F25: technical server text becomes a sentence, the raw text goes to details", () => {
  const h = humanize(500, "Traceback (most recent call last):\n  File \"/opt/twinax/core.py\", line 3\nKeyError: 'x'");
  assert.equal(h.text, SENTENCE[500]);
  assert.match(h.details, /KeyError/);
  for (const raw of ["console port 35715 is in use: python3 (pid 759329) listens on it", "HTTP 500", "[Errno 13] Permission denied: '/opt/twinax'", "<html>bad gateway</html>"])
    assert.ok(!readable(raw), raw);
});

test("F25: a readable server sentence is shown as it is", () => {
  assert.deepEqual(humanize(409, "The lab is locked: unlock it in Lab, Lock lab."), { text: "The lab is locked: unlock it in Lab, Lock lab.", details: "" });
});

test("F25: every kind of failure has a sentence; no answer is never an empty message", () => {
  for (const code of [0, 401, 403, 404, 409, 413, 429, 500, 502, 503, 418]) {
    const h = humanize(code, "");
    assert.ok(h.text && h.text.length > 10, `${code}: "${h.text}"`);
  }
  assert.equal(humanize(0, "Failed to fetch").text, SENTENCE[0]);          // the browser's words mean nothing to a user
  assert.equal(humanize(401, "not logged in").text, SENTENCE[401]);
  assert.equal(humanize(418, "").text, SENTENCE.other);
});

test("F25: one request layer: no other request helper, raw fetch only where a session cannot exist yet", () => {
  const src = fileURLToPath(new URL("../src/", import.meta.url));        // a path with spaces stays one path
  const files = [];
  (function walk(d) { for (const f of readdirSync(d)) { const p = join(d, f); statSync(p).isDirectory() ? walk(p) : /\.(svelte|js)$/.test(f) && files.push(p); } })(src);
  const ALLOWED = { "Login.svelte": "sign-in, before a session",
                    "App.svelte": "sign-out", "exporter.js": "picture files, not service calls", "api.js": "the layer itself" };
  const bad = [];
  for (const p of files) {
    const text = readFileSync(p, "utf8"), name = p.split("/").pop();
    if (/async function fetchJson|function uploadRequest\(/.test(text)) bad.push(`${name}: a request helper of its own`);
    const raw = (text.match(/[^a-zA-Z.]fetch\(/g) || []).length;
    if (raw && !ALLOWED[name]) bad.push(`${name}: ${raw} raw fetch()`);
  }
  assert.deepEqual(bad, []);
});

test("audit 12-02: a 200 without a readable envelope is never taken as done", async () => {
  const { request } = await import("../src/lib/api.js");
  const answer = (status, body) => async () => ({ ok: status < 400, status, json: async () => { if (body === undefined) throw new Error("no json"); return body; } });
  const was = globalThis.fetch;
  try {
    globalThis.fetch = answer(200, { status: "success", data: 7 });
    assert.equal(await request("/api/twinax/x"), 7);
    globalThis.fetch = answer(204, undefined);
    assert.equal(await request("/api/twinax/x"), null);
    for (const body of [undefined, {}, { data: 1 }, "ok", null]) {
      globalThis.fetch = answer(200, body);
      await assert.rejects(request("/api/twinax/x"), /could not be read|server/i, JSON.stringify(body));
    }
    globalThis.fetch = answer(200, { status: "fail", message: "Lab is locked." });
    await assert.rejects(request("/api/twinax/x"), /locked/);
  } finally { globalThis.fetch = was; }
});

test("12-10: every service call names the lab its own page shows, never the one another tab opened last", async () => {
  const { get, post, setLab, labUrl } = await import("../src/lib/api.js");
  const was = globalThis.fetch, sent = [];
  globalThis.fetch = async (url, o) => { sent.push(o.headers["X-Twinax-Lab"]); return { ok: true, status: 200, json: async () => ({ status: "success", data: 1 }) }; };
  try {
    await get("/status");
    setLab("/Cours/été 1.yaml");
    await get("/snap/points"); await post("/lab/reset", {});
    assert.equal(labUrl("/lab/picture?id=1"), "/api/twinax/lab/picture?id=1&lab=%2FCours%2F%C3%A9t%C3%A9%201.yaml");
    setLab(null);
    await get("/status");
    assert.deepEqual(sent, [undefined, "%2FCours%2F%C3%A9t%C3%A9%201.yaml", "%2FCours%2F%C3%A9t%C3%A9%201.yaml", undefined]);
  } finally { globalThis.fetch = was; setLab(null); }
  const src = (f) => readFileSync(fileURLToPath(new URL(`../src/${f}`, import.meta.url)), "utf8");
  assert.match(src("App.svelte"), /setLab\(labPath = r\.lab\)/);
  assert.match(src("ConsolePage.svelte"), /setLab\(lab\)/);                         // the pop-out window
  assert.match(src("Side.svelte"), /labPath \? \{ lab: labPath \}/);
});

test("row 4: the server's own sentences never reach a person as they are; the raw text is kept for Details", () => {
  const raw = [[400, "node, nodes or all is required"], [400, "Request not valid."], [400, "node: a number"], [500, "Something went wrong on the server (error c9037fe6)"], [404, "Cannot find node in the selected lab."],
    [400, "Cannot find node in the selected lab."], [502, "urlopen error [Errno 111] Connection refused"], [500, "qemu-img: Could not open '/opt/x.qcow2': No such file"], [409, "the node is running: stop it first"]];
  for (const [code, t] of raw) {
    const h = humanize(code, t);
    assert.ok(!/\bnodes?\b|Errno|urlopen|error [0-9a-f]{6}|\brequired\b|qemu-img|not valid/i.test(h.text), `${t} -> ${h.text}`);
    assert.match(h.text, /^[A-Z]/);
    if (!readable(t)) assert.equal(h.details, t);
  }
  assert.equal(humanize(404, "Cannot find node in the selected lab.").text, "The device is no longer in the lab.");
  assert.equal(humanize(400, "node: a number").text, "The server did not accept this: check the device.");
  assert.equal(humanize(409, "the node is running: stop it first").text, "The device is running: stop it first");
  assert.equal(humanize(409, 'A lab called "my node" is here already.').text, 'A lab called "my node" is here already.');   // a name is never rewritten
});

test("a sentence starts with a capital, a name in it keeps its own letters", async () => {
  const { humanize } = await import("../src/lib/api.js");
  assert.equal(humanize(409, "lab-two has no room for HOST1: it needs 1 GB").text.slice(0, 11), "lab-two has");
  assert.equal(humanize(409, "the lab is being moved").text.slice(0, 7), "The lab");
});
