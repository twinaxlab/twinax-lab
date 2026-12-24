import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const src = (f) => fs.readFileSync(path.resolve(import.meta.dirname, "..", "src", f), "utf8");

// owner 12-24: the arch cut from the logo read as a stray shape on the sign-in page; where the logo is shown big, it is the
// whole logo (light and dark pictures, one per theme), never the arch alone; the rail too (it is dark in both themes).
for (const [file, from] of [["Login.svelte", "<form"], ["Dialogs.svelte", 'kind === "about"']]) {
  test(`the ${file === "Login.svelte" ? "sign-in page" : "About window"} shows the owner's whole logo, not the arch alone`, () => {
    const s = src(file), part = s.slice(s.indexOf(from), s.indexOf(from) + 1200);
    assert.match(part, /src="\/brand\/lockup-light\.png"/);
    assert.match(part, /src="\/brand\/lockup-dark\.png"/);
    assert.doesNotMatch(part, /<Mark\b/);
    assert.match(s, /:root\[data-theme="dark"\]\) \.lockup\.l \{ display: none; \}/);
  });
}

test("the rail shows the owner's whole logo, and the arch cut from it exists nowhere", () => {
  const r = src("Rail.svelte"), part = r.slice(r.indexOf('class="logo"'), r.indexOf('class="logo"') + 200);
  assert.match(part, /<img src="\/brand\/lockup-dark\.png"/);
  assert.ok(!fs.existsSync(path.resolve(import.meta.dirname, "..", "src", "Mark.svelte")), "Mark.svelte is gone");
  for (const f of fs.readdirSync(path.resolve(import.meta.dirname, "..", "src"), { recursive: true }).filter((f) => /\.(svelte|js)$/.test(f)))
    assert.doesNotMatch(src(f), /import Mark from/, f);
});
