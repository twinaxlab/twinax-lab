import { defineConfig } from "vite";
import { svelte } from "@sveltejs/vite-plugin-svelte";
import { fileURLToPath } from "node:url";
import { thirdPartyLicenses } from "./scripts/licenses.mjs";

export default defineConfig({
  base: "/",
  // THIRD-PARTY-LICENSES.txt (every bundled package's own licence text) is written next to index.html; About links to it
  plugins: [svelte(), thirdPartyLicenses(fileURLToPath(new URL("./public", import.meta.url)))],
  build: { outDir: "../www/app", emptyOutDir: true, assetsInlineLimit: 0 },
});
