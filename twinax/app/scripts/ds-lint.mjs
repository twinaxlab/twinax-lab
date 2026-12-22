// Design-system ratchet (B3): counts raw values that should come from src/ds/tokens.css. A count may only go down;
// test/ds-lint.test.js fails when a file has more than ds-baseline.json allows. `node scripts/ds-lint.mjs --write`
// records the new, lower counts after a screen is converted. At zero everywhere the rule becomes absolute.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const app = path.join(path.dirname(fileURLToPath(import.meta.url)), "..");
const SKIP = new Set(["src/ds/tokens.css"]);     // the one place raw values belong
export const RULES = {
  colour: /#[0-9a-fA-F]{3,8}\b(?![\w-])/g,
  fontSize: /font-size:\s*[\d.]+px|font:\s*(?:[^;}"\n]*?\s)?[\d.]+px/g,   // also the font: shorthand (review F54)
  radius: /border-radius:\s*[\d.]+px/g,
  gradient: /(?:linear|radial|conic)-gradient\(/g,
  // rows 14, 21, 65, 66 of the look list (2026-12-19): each may only go down, to zero
  button: /<button\b(?![^<]{0,400}?class="[^"]*\bds-)/g,                       // a hand-made button
  oldKit: /\bad-(?:btn|sw|seg|chip|field|card|msg)\b/g,                          // the first admin kit
  spacing: /(?:padding|margin|gap)(?:-[a-z]+)?:[^;}"]*?\b(?:[3-9]|\d{2,})px/g,   // spacing outside the tokens
  errClass: /class="(?:err|msg|ad-msg)\b|\.err \{|\.msg \{/g,                  // a message drawn by hand
  stripe: /border-left:\s*[2-9]px/g,
  forever: /animation:[^;}]*\binfinite\b/g,
  keyframes: /@keyframes/g,
  cutText: /text-overflow:|line-clamp:/g,                                        // text cut with dots: it wraps instead (owner, 2026-12-19)
  rawTime: /(?:transition|animation)(?:-duration)?:[^;}]*?\b\d*\.?\d+m?s\b/g,
  iconSize: /<(?!DeviceIcon)[A-Z]\w*\b[^<>]*?\bsize=\{(?!16\}|20\}|32\})\d+\}/g,
};
// the kit itself is where buttons are made and keyframes live
const KIT = new Set(["button", "oldKit", "keyframes", "forever", "rawTime", "spacing"]), HOME = (rel) => rel === "src/theme.css" || rel.startsWith("src/ds/");

export function count() {
  const out = {};
  const walk = (dir) => {
    for (const f of fs.readdirSync(dir, { withFileTypes: true })) {
      const p = path.join(dir, f.name), rel = path.relative(app, p).split(path.sep).join("/");
      if (f.isDirectory()) walk(p);
      else if (/\.(svelte|css)$/.test(f.name) && !SKIP.has(rel)) {
        const text = fs.readFileSync(p, "utf8"), row = {};
        for (const [k, re] of Object.entries(RULES)) { if (KIT.has(k) && HOME(rel)) continue; const n = (text.match(re) || []).length; if (n) row[k] = n; }
        if (Object.keys(row).length) out[rel] = row;
      }
    }
  };
  walk(path.join(app, "src"));
  return out;
}

if (process.argv.includes("--write")) {
  const c = count(), file = path.join(app, "ds-baseline.json");
  fs.writeFileSync(file, JSON.stringify(c, Object.keys(c).sort().flatMap((k) => [k, ...Object.keys(RULES)]).filter((v, i, a) => a.indexOf(v) === i), 1) + "\n");
  const tot = {}; for (const r of Object.values(c)) for (const [k, n] of Object.entries(r)) tot[k] = (tot[k] || 0) + n;
  console.log("ds-baseline.json written:", tot);
}
