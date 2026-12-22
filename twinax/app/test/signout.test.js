// App audit fault 59: Sign out goes to the sign-in page only when the server ended the session; a 502 (service restarting)
// is said, not taken for a sign-out.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { signOutSays } from "../src/lib/api.js";

test("59: a good answer, or a session already gone (401, 412), leaves for the sign-in page", () => {
  for (const s of [200, 204, 302, 401, 412]) assert.equal(signOutSays(s), null, String(s));
});

test("59: a refused or failed sign out stays on the page and says so", () => {
  assert.match(signOutSays(403), /still signed in/);
  for (const s of [500, 502, 503, 504, 0]) assert.match(signOutSays(s), /^Could not sign out\./, String(s));
});

test("59: App's sign out goes by that answer, a lost connection included", () => {
  const app = fs.readFileSync(new URL("../src/App.svelte", import.meta.url), "utf8");
  const s = app.slice(app.indexOf('case "signout"'), app.indexOf('case "exportlab"'));
  assert.match(s, /signOutSays\(status\)/);
  assert.match(s, /let status = 0/); // a fetch that throws is "no answer", not "signed out"
  assert.match(s, /location\.href = "\/login"/);
  assert.doesNotMatch(s, /gone anyway/);
});
