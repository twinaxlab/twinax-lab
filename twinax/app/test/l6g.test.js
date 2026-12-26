import test from "node:test";
import assert from "node:assert/strict";
import { logQuery, mergeTail, prioClass, stamp, pieces, toBase64, proxyProblem, historyLine, newer, helperUrl, HELPERS, inDesktop, bareSource, sameSource } from "../src/lib/l6g.js";

test("Move labs here: what was listed is what is brought, never the password, and a changed field hides the list", () => {
  const listed = bareSource({ server: "http://a:3080", user: "admin", password: "pw", project: "lab1" });
  assert.deepEqual(listed, { server: "http://a:3080", user: "admin", project: "lab1" });
  assert.ok(sameSource(listed, { server: "http://a:3080", user: "admin", password: "other", project: "lab1" }));
  assert.ok(!sameSource(listed, { server: "http://b:3080", user: "admin", password: "pw", project: "lab1" }));   // address changed
  assert.ok(!sameSource(listed, { server: "http://a:3080", user: "admin", project: "" }));                       // project cleared by a new list
  assert.ok(sameSource(bareSource({ server: "http://a:3080", user: "admin" }), { server: "http://a:3080", user: "admin", project: "x" }, ["server", "user"]));
  assert.ok(!sameSource(null, {}));                                                                              // nothing listed yet
  assert.ok(!sameSource(bareSource({ path: "/a" }), { upload: "f" }));
});

test("the log request carries only what is set", () => {
  assert.equal(logQuery({ source: "service" }), "/manage/l6g/logs?node=master&source=service&lines=200");
  assert.equal(logQuery({ node: "m1", source: "file:pull-1.log", lines: 1000, q: "disk full", after: "s=1;i=2" }),
    "/manage/l6g/logs?node=m1&source=file%3Apull-1.log&lines=1000&q=disk+full&after=s%3D1%3Bi%3D2");
});

test("a followed log keeps the newest lines", () => {
  const a = [1, 2, 3].map((n) => ({ text: String(n) }));
  assert.deepEqual(mergeTail(a, [{ text: "4" }], 3).map((r) => r.text), ["2", "3", "4"]);
  assert.deepEqual(mergeTail(null, null), []);
});

test("priorities and times", () => {
  assert.equal(prioClass(3), "bad");
  assert.equal(prioClass(4), "warn");
  assert.equal(prioClass(6), "");
  assert.match(stamp(1700000000), /^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$/);
  assert.equal(stamp(0), "");
});

test("a release file goes up in pieces that cover it once", () => {
  assert.deepEqual(pieces(10, 4), [[0, 4], [4, 8], [8, 10]]);
  assert.deepEqual(pieces(0, 4), []);
  const bytes = new Uint8Array(70000).map((_, i) => i % 256);
  assert.equal(Buffer.from(toBase64(bytes), "base64").equals(Buffer.from(bytes)), true);
});

test("the proxy is checked as the server checks it", () => {
  assert.equal(proxyProblem(""), "");
  assert.equal(proxyProblem("http://proxy.example:3128"), "");
  assert.equal(proxyProblem("https://u:p@[2001:db8::1]:8080/"), "");
  assert.notEqual(proxyProblem("proxy.example:3128"), "");
  assert.notEqual(proxyProblem("socks5://p:1080"), "");
  assert.equal(proxyProblem("http://p:99999"), "The port must be 1 to 65535");
  for (const bad of ['http://u"x:p@p:1', "http://u:p%41@p:1", "http://u:p\\w@p:1", "http://u:p\nw@p:1", "http://-p:1", "http://u:p#w@p:1", "http://u?x:p@p:1"])
    assert.notEqual(proxyProblem(bad), "", bad);
});

test("history lines and versions", () => {
  assert.equal(historyLine({ mode: "update", from: "0.4.0", to: "0.5.0", result: "ok" }), "0.4.0 to 0.5.0: done");
  assert.equal(historyLine({ mode: "fallback", to: "0.4.0", result: "failed: x" }), "Back to 0.4.0: did not finish");
  assert.equal(newer("0.10.0", "0.9.9"), true);
  assert.equal(newer("0.9.9", "0.10.0"), false);
  // Codex part 3, E23: a pre-release comes before its release, a build after it, and the same order as the server's
  const order = ["1.9", "2.0-alpha1", "2.0~beta2", "2.0~rc1", "2.0~rc2", "2.0", "2.0+1", "2.0.1", "2.1", "10.0"];
  for (let i = 1; i < order.length; i++) { assert.equal(newer(order[i], order[i - 1]), true, order[i]); assert.equal(newer(order[i - 1], order[i]), false); }
  assert.equal(newer("2.0", "2.0.0"), false);
  assert.equal(newer("2.0.0", "2.0"), false);
  assert.equal(newer("1.0", "1.0.0"), false);
});

test("helper packs: Windows and Linux only", () => {
  assert.deepEqual(HELPERS.map((h) => h[0]), ["windows", "linux"]);
  assert.equal(helperUrl("linux"), "/api/twinax/l6g/helpers?os=linux");
});

test("the desktop app is known by the mark its window sets, a browser never has it", () => {
  assert.equal(inDesktop({}), false);
  assert.equal(inDesktop({ __TWINAX_DESKTOP__: "1.0" }), true);
});
