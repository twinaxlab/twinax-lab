import { test } from "node:test";
import assert from "node:assert/strict";
import { labUrl, labFromUrl, route, pageOf, pageUrl, PAGES } from "../src/lib/labroute.js";

test("F28: a lab's address round-trips folders, spaces and accented letters", () => {
  for (const p of ["/evp-test.yaml", "/PFE/My lab.yaml", "/Réseau d'été/cœur 1.yaml", "/a/b/c/x+y.yaml", "/50% off.yaml", "/q?a#b.yaml"]) {
    const u = labUrl(p);
    assert.match(u, /^\/lab\/[^ ]+$/, u);
    assert.equal(labFromUrl(new URL(u, "http://h").pathname), p, u);
  }
  assert.equal(labUrl("/PFE/My lab.yaml"), "/lab/PFE/My%20lab");
});

test("a lab's address: no ending, an older link still opens its lab, and a name with an ending in it stays itself", () => {
  for (const u of ["/lab/PFE/a", "/lab/PFE/a.unl", "/lab/PFE/a.yaml"]) assert.equal(labFromUrl(u), "/PFE/a.yaml", u);
  for (const p of ["/x.unl.yaml", "/x.yaml.yaml", "/v1.2.yaml"]) assert.equal(labFromUrl(labUrl(p)), p, p);
});

test("F28: anything that is not a clean lab path is Home, never a guess", () => {
  for (const u of ["/", "/login", "/labx/a.yaml", "/lab/", "/lab/../etc/passwd.yaml", "/lab/a/%2E%2E/b.yaml", "/lab/a%2Fb.yaml", "/lab/%E0%A4%A.yaml", "/lab//a.yaml"])
    assert.equal(labFromUrl(u), null, u);
});

test("F28: the address decides which lab shows; Back to Home closes it; a plain / is the list of labs", () => {
  assert.deepEqual(route("/lab/x.yaml", "/x.yaml"), { lab: "/x.yaml", openFirst: false, close: false, address: "/lab/x" });       // reload
  assert.deepEqual(route("/lab/PFE/y%20z.yaml", "/x.yaml"), { lab: "/PFE/y z.yaml", openFirst: true, close: false, address: "/lab/PFE/y%20z" });   // a link
  assert.deepEqual(route("/", "/x.yaml", true), { lab: null, openFirst: false, close: true, address: "/" });                         // Back
  // a typed or bookmarked / asks for the labs, as sign-in lands there; the lab is left open for the tab that may still show it
  assert.deepEqual(route("/", "/x.yaml"), { lab: null, openFirst: false, close: false, address: "/" });
  assert.deepEqual(route("/", null), { lab: null, openFirst: false, close: false, address: "/" });
});

test("a page keeps the open lab's address, and an unknown one is the lab itself", () => {
  for (const p of PAGES) assert.deepEqual(pageOf(new URL(pageUrl("/PFE/a b.yaml", p), "http://h").hash), { page: p, tab: "" });
  assert.equal(pageUrl("/x.yaml", "settings", "updates"), "/lab/x#settings/updates");
  assert.deepEqual(pageOf("#settings/updates"), { page: "settings", tab: "updates" });
  assert.equal(pageUrl(null, "images"), "/#images");
  assert.equal(pageUrl("/x.yaml"), "/lab/x");
  for (const h of ["", "#", "#nothing", "#../x"]) assert.equal(pageOf(h).page, "", h);
});
