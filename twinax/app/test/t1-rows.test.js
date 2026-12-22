// Rows 13, 17, 20, 21, 22, 23 of the design judge's report: the rules that can be read from the sources and the pure names.
// T1_SRC points the sources at another copy (used once to see each test fail on the old tree).
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";

const ROOT = process.env.T1_SRC ? `file://${process.env.T1_SRC}/` : new URL("../src/", import.meta.url).href;
const src = (name) => fs.readFileSync(new URL(name, ROOT), "utf8");
const lib = async (name) => import(process.env.T1_SRC ? `${ROOT}lib/${name}` : `../src/lib/${name}`);

test("13: a lab's row opens it; its commands show on hover and keyboard focus; Move labs here is the admin's alone; no side panel", () => {
  const h = src("Home.svelte");
  assert.match(h, /const openLab = async \(l\) => \{ if \(opening \|\| l\.unreadable\) return;/, "the row opens the lab, once");
  assert.match(h, /\.live:focus-within \[data-more\]/, "keyboard focus shows the row's commands");
  assert.match(h, /\{#if role === "admin"\}<Button data-home-movein/, "Move labs here is the admin's");
  assert.doesNotMatch(h, /<HomeStatus[^>]*side|class="side"/, "no side panel beside the list");
});

test("17: one vector mark in currentColor serves the rail and the sign-in; no raster logo is drawn there", () => {
  const m = src("Mark.svelte");
  assert.equal((m.match(/<path\b/g) || []).length, 1, "one path");
  assert.match(m, /fill="currentColor"/);
  for (const f of ["Rail.svelte", "Login.svelte"]) {
    const s = src(f);
    assert.match(s, /<Mark\b/, `${f} draws the mark`);
    assert.doesNotMatch(s, /<img[^>]*brand/, `${f} draws no raster brand image`);
  }
});

test("17: the account menu holds Change password, About twinax lab and Sign out, in that order", () => {
  const r = src("Rail.svelte");
  assert.match(r, /ORDER = \["file\.password", "help\.about", "file\.signout"\]/);
});

test("20: a product, a type and a lab have plain names (no cEOS slug, no QEMU, no VPCS, no file path)", async () => {
  const { productName } = await lib("catalog.js");
  assert.equal(productName("ceos"), "cEOS");
  assert.equal(productName("nat-node"), "NAT gateway");
  assert.equal(productName("Any other QEMU image"), "Any other virtual machine image");
  assert.equal(productName("Juniper vMX control plane (VCP), paired with a VFP node"), "Juniper vMX control plane (VCP), paired with a VFP device");
  assert.equal(productName("Cisco Context Directory Agent, user-to-address mapping"), "Cisco Context Directory service, user-to-address mapping");
  const { kindLabel, kindCount } = await lib("format.js");
  assert.equal(kindLabel("qemu"), "Virtual machine");
  assert.equal(kindLabel("vpcs"), "PC simulator");
  assert.equal(kindCount("qemu", 1), "1 virtual machine");
  assert.equal(kindCount("docker", 3), "3 containers");
  const { labTitle } = await lib("homedata.js");
  assert.equal(labTitle("/Class/week 1/Core.yaml"), "Core");
});

test("20: Server status, People and Move in say a lab by its title and a type by its word", () => {
  assert.match(src("panels/Status.svelte"), /kindCount\(/);
  assert.match(src("panels/Status.svelte"), /labTitle\(r\.lab\)/);
  assert.match(src("admin/Users.svelte"), /labTitle\(u\.joined\.lab\)/);
  assert.match(src("admin/MoveIn.svelte"), /labTitle\(res\.open\)/);
});

test("21: the device list gives the type whole, as a second muted line under the name, not in a column of its own", () => {
  const l = src("LabList.svelte");
  assert.match(l, /<small>\{r\.type\}<\/small>/);
  assert.doesNotMatch(l, /<th[^>]*>\s*Type\s*<\/th>/, "no Type column");
});

test("22: the store speaks on the shared toast queue; it has no message and no timer of its own", () => {
  const s = src("panels/Store.svelte");
  assert.match(s, /say: tell/);
  assert.doesNotMatch(s, /\bmsg\b\s*=|<Message[^>]*\{msg|setTimeout\([^)]*4500/, "no own message or 4.5 s timer");
  assert.match(src("Pages.svelte"), /<Store [^>]*say=\{\(t, bad\) => act\("say", t, bad\)\}/);
});

test("23: a person who is not an admin is offered only the machines that are on, and a screen console has the monitor icon", async () => {
  const i = src("Inspector.svelte");
  assert.match(i, /const seen = \$derived\(ctx\?\.role === "admin" \? members : members\.filter\(/);
  const { build } = await import("../src/lib/commands.js"), c = build({}).find((x) => x.id === "node.console");
  assert.equal(c.iconFor({ console: "vnc" }), "monitor"); assert.equal(c.iconFor({ console: "telnet" }) || c.icon, c.icon);
  for (const f of ["Inspector", "Menu"]) assert.match(fs.readFileSync(new URL(`../src/${f}.svelte`, import.meta.url), "utf8"), /ICONS\[c\.iconFor\?\.\(target\) \|\| c\.icon\]/);      // at the side and in its menu
});
