import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const src = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "src");
const RUNES = ["state", "derived", "effect", "props"];

// `$state` beside a variable called `state` means "the store in state": it builds, and the page breaks at run time.
export function clashes(text) {
  const script = text.split("</script>")[0];
  const taken = script.match(/let \{([^]*?)\} = \$props\(\)/)?.[1] || "";
  return RUNES.filter((r) => {
    const own = new RegExp("^\\s{0,2}(let|const|function) " + r + "\\b", "m").test(script);
    const prop = new RegExp("(^|[,:])\\s*" + r + "\\s*(=|,|$)", "m").test(taken);
    return (own || prop) && script.includes("$" + r + "(");
  });
}

test("no component names a variable like the rune it uses", () => {
  assert.deepEqual(clashes("<script>\n  let { name, state, x = 1 } = $props();\n  let a = $state(0);\n</script>"), ["state"]);
  assert.deepEqual(clashes("<script>\n  let { name, state: how } = $props();\n  let a = $state(0);\n</script>"), []);
  const files = fs.readdirSync(src, { recursive: true }).filter((f) => f.endsWith(".svelte"));
  assert.ok(files.length > 50);
  assert.deepEqual(files.filter((f) => clashes(fs.readFileSync(path.join(src, f), "utf8")).length), []);
});
