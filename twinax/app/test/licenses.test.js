import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { packageDir, collect, render, fonts } from "../scripts/licenses.mjs";
import { LICENCES_URL, VENDOR_NOTE } from "../src/lib/about.js";

const app = path.resolve(import.meta.dirname, "..");

test("CB-06: a bundled module maps to its package folder; our own sources and virtual modules do not", () => {
  assert.equal(packageDir("/x/node_modules/three/build/three.module.js"), "/x/node_modules/three");
  assert.equal(packageDir("/x/node_modules/@lucide/svelte/dist/Icon.svelte"), "/x/node_modules/@lucide/svelte");
  assert.equal(packageDir("/x/node_modules/a/node_modules/b/index.js?v=1"), "/x/node_modules/a/node_modules/b");
  assert.equal(packageDir("/x/src/App.svelte"), null);
  assert.equal(packageDir("\0vite/preload-helper"), null);
});

test("CB-06: each bundled package's own licence text goes in; a package without one fails the build", () => {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), "lic-"));
  const mk = (name, files) => {
    fs.mkdirSync(path.join(d, "node_modules", name), { recursive: true });
    fs.writeFileSync(path.join(d, "node_modules", name, "package.json"), JSON.stringify({ name, version: "1.2.3", license: "MIT" }));
    for (const [f, t] of Object.entries(files)) fs.writeFileSync(path.join(d, "node_modules", name, f), t);
  };
  mk("zeta", { "LICENSE.md": "MIT License\nCopyright (c) Zeta" });
  mk("@scope/alpha", { LICENSE: "ISC License\nCopyright (c) Alpha" });
  mk("bare", {});
  const ids = [`${d}/node_modules/zeta/index.js`, `${d}/node_modules/@scope/alpha/a.js`, `${d}/node_modules/zeta/b.js`, "/src/x.js"];
  const pkgs = collect(ids);
  assert.deepEqual(pkgs.map((p) => p.name), ["@scope/alpha", "zeta"]);
  const txt = render(pkgs, [{ name: "Font", license: "SIL Open Font License 1.1", file: "/fonts/OFL-font.txt" }]);
  assert.match(txt, /- zeta 1\.2\.3 \(MIT\)/);
  assert.match(txt, /Copyright \(c\) Zeta/);
  assert.match(txt, /Copyright \(c\) Alpha/);
  assert.match(txt, /font: Font \(SIL Open Font License 1\.1, text in \/fonts\/OFL-font\.txt\)/);
  assert.throws(() => collect([`${d}/node_modules/bare/i.js`]), /bare has no licence file/);
  fs.rmSync(d, { recursive: true, force: true });
});

test("CB-06: the real bundled packages (Svelte, three.js, Lucide) carry licence texts", () => {
  const nm = path.join(app, "node_modules");
  const pkgs = collect([`${nm}/svelte/src/index-client.js`, `${nm}/three/build/three.module.js`, `${nm}/@lucide/svelte/dist/Icon.svelte`]);
  assert.deepEqual(pkgs.map((p) => p.name), ["@lucide/svelte", "svelte", "three"]);
  for (const p of pkgs) assert.ok(p.files[0][1].length > 200, p.name);
  assert.deepEqual(fonts(path.join(app, "public")).map((f) => f.name).sort(), ["JetBrains Mono", "Red Hat Display", "Red Hat Text"]);
});

test("CB-06 / R-8: the build writes the file and About links it, with the vendor-name note", () => {
  assert.match(fs.readFileSync(path.join(app, "vite.config.js"), "utf8"), /thirdPartyLicenses\(/);
  assert.match(fs.readFileSync(path.join(app, "scripts/licenses.mjs"), "utf8"), /fileName: "THIRD-PARTY-LICENSES\.txt"/);
  assert.equal(LICENCES_URL, "/static/app/THIRD-PARTY-LICENSES.txt");          // www/app/ is served under /static/app/
  const dlg = fs.readFileSync(path.join(app, "src/Dialogs.svelte"), "utf8");
  const about = dlg.slice(dlg.indexOf('kind === "about"'));
  assert.match(about, /href=\{LICENCES_URL\}/);
  assert.match(about, /\{VENDOR_NOTE\[0\]\} \{VENDOR_NOTE\[1\]\}/);
  assert.match(VENDOR_NOTE[0], /trademarks of their owners/);
  assert.match(VENDOR_NOTE[1], /not affiliated with or endorsed/);
});
