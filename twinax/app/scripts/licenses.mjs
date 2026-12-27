// THIRD-PARTY-LICENSES.txt for the served app (audit CB-06, LG-07): every npm package whose code ends up in the bundle, with
// its name, version and its own LICENSE text, read from node_modules at build time; then the fonts shipped beside it.
// Used by vite.config.js (a plugin that writes the file into www/app/) and by test/licenses.test.js.
import fs from "node:fs";
import path from "node:path";

// the package folder of a bundled module id, or null for our own sources and Vite's virtual modules
export function packageDir(id) {
  const p = String(id).replace(/\\/g, "/").replace(/^\0/, "").split("?")[0];
  const i = p.lastIndexOf("/node_modules/");
  if (i < 0) return null;
  const rest = p.slice(i + "/node_modules/".length).split("/");
  const n = rest[0].startsWith("@") ? 2 : 1;
  if (rest.length < n) return null;
  return p.slice(0, i) + "/node_modules/" + rest.slice(0, n).join("/");
}

const LICENCE_FILE = /^(licen[cs]e|copying|notice)(\.(md|txt|markdown))?$/i;

// one entry per package: {name, version, license, files: [[file name, text]]}; a bundled package without a licence file throws
export function collect(ids) {
  const dirs = [...new Set([...ids].map(packageDir).filter(Boolean))];
  const out = [];
  for (const d of dirs) {
    const pj = JSON.parse(fs.readFileSync(path.join(d, "package.json"), "utf8"));
    const files = fs.readdirSync(d).filter((f) => LICENCE_FILE.test(f)).sort()
      .map((f) => [f, fs.readFileSync(path.join(d, f), "utf8").trim()]);
    if (!files.length) throw new Error(`bundled package ${pj.name} has no licence file in ${d}`);
    out.push({ name: pj.name, version: pj.version, license: typeof pj.license === "string" ? pj.license : JSON.stringify(pj.license || ""), files });
  }
  return out.sort((a, b) => a.name.localeCompare(b.name));
}

export function render(pkgs, fonts = []) {
  const line = "-".repeat(78);
  const parts = [
    "twinax lab: third-party software in this web app",
    "",
    "The app's own code is Apache-2.0 (see LICENSE and NOTICE in the package). It bundles the packages below, each under its",
    "own licence, whose full text follows. Generated at build time from the packages themselves (scripts/licenses.mjs).",
    "",
    ...pkgs.map((p) => `- ${p.name} ${p.version} (${p.license})`),
    ...fonts.map((f) => `- font: ${f.name} (${f.license}, text in ${f.file})`),
    "- xterm.js and its fit add-on, and IronRDP's web client with the Rust crates inside it: their texts are in",
    "  /static/vendor/ (LICENSE-xterm.txt, LICENSE-xterm-addon-fit.txt, LICENSE-ironrdp-MIT.txt, LICENSE-ironrdp-APACHE.txt,",
    "  THIRD-PARTY-ironrdp-crates.txt)",
  ];
  for (const p of pkgs) {
    parts.push("", line, `${p.name} ${p.version}: ${p.license}`, line);
    for (const [f, t] of p.files) parts.push(`[${f}]`, t, "");
  }
  return parts.join("\n").trimEnd() + "\n";
}

// the fonts in public/fonts with their OFL texts (served beside them under /fonts/)
export function fonts(publicDir) {
  const d = path.join(publicDir, "fonts");
  if (!fs.existsSync(d)) return [];
  const names = { redhattext: "Red Hat Text", redhatdisplay: "Red Hat Display", jetbrainsmono: "JetBrains Mono" };
  return fs.readdirSync(d).filter((f) => /^OFL-.*\.txt$/.test(f)).sort()
    .map((f) => ({ name: names[f.slice(4, -4)] || f.slice(4, -4), license: "SIL Open Font License 1.1", file: `/fonts/${f}` }));
}

// the Vite plugin: emits THIRD-PARTY-LICENSES.txt next to index.html from the modules that are really in the bundle
export function thirdPartyLicenses(publicDir) {
  return {
    name: "twinax-third-party-licenses",
    apply: "build",
    generateBundle(_, bundle) {
      const ids = new Set();
      for (const c of Object.values(bundle)) if (c.type === "chunk") for (const id of Object.keys(c.modules)) ids.add(id);
      this.emitFile({ type: "asset", fileName: "THIRD-PARTY-LICENSES.txt", source: render(collect(ids), fonts(publicDir)) });
    },
  };
}
