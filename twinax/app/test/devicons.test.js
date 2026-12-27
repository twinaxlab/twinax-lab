import { test } from "node:test";
import assert from "node:assert/strict";
import { iconName, iconUrl, kindIcon } from "../src/lib/devicons.js";

test("twinax's own icons are shown as they are", () => {
  for (const f of ["twinax-affinity-circle-blue-router.svg", "twinax-carbon-firewall.svg", "twinax-redhat-vpn.svg", "uploaded/up.png"]) {
    assert.equal(iconName(f), f);
  }
});

test("a picture's name never points out of the picture folder (final audit, Duet C-509)", () => {
  for (const f of ["uploaded/../../../api/labs/mine.yaml/nodes/1/wipe", "uploaded/../../../api/auth/logout?a.png", "twinax-affinity-/../../../api/auth/logout",
    "twinax-carbon-x/../../../api/labs/a.yaml/nodes/stop#.svg", "uploaded/a/../../b.png", "uploaded/%2e%2e/%2e%2e/x.png", "uploaded/..\\..\\x.png"]) {
    assert.match(iconUrl(f), /^\/images\/icons\/twinax-affinity-square-blue-[a-z_]+\.svg$/, f);
  }
  for (const f of ["uploaded/up.png", "uploaded/mine/core router+1.svg", "uploaded/photo.jpg"]) assert.equal(iconName(f), f);
});

test("an icon name from an imported lab or a template becomes twinax's symbol for that kind of device", () => {
  const want = {
    "Router.png": "router", "Router-2D-Gen-Grey-S.svg": "router", "Switch.png": "switch", "Switch L3.png": "switch_multilayer",
    "Switch-2D-L3-Generic-S.svg": "switch_multilayer", "Firewall-2D-FGT-S.svg": "firewall", "Desktop.png": "client",
    "Laptop.png": "laptop", "Cloud.png": "cloud", "Access_point.png": "wifi", "Misc-2D-Docker-S.svg": "container",
    "Load Balancer.png": "loadbalancer", "Server-2D-Generic-S.svg": "server", "": "router", undefined: "router",
  };
  for (const [icon, kind] of Object.entries(want)) {
    assert.equal(kindIcon(icon === "undefined" ? undefined : icon), `twinax-affinity-square-blue-${kind}.svg`, icon);
  }
  assert.equal(iconUrl("Router.png"), "/images/icons/twinax-affinity-square-blue-router.svg");
});

import { packFile, packIconUrl } from "../src/lib/devicons.js";
test("icon packs: a device takes the pack's icon for its kind, else the default", () => {
  const files = ["core-router.svg", "access-switch.svg", "fw.svg", "pc.png", "cloud.svg"];
  assert.equal(packFile("router", files), "core-router.svg");
  assert.equal(packFile("client", files), "pc.png");
  assert.equal(packFile("laptop", files), null);
  assert.equal(packIconUrl("pack:mine", { mine: files }, "vios"), "/images/icons/uploaded/mine/core-router.svg");
  assert.equal(packIconUrl("pack:mine", { mine: files }, "Firewall.png"), "/images/icons/uploaded/mine/fw.svg");
  assert.equal(packIconUrl("pack:gone", {}, "vios"), "/images/icons/twinax-affinity-square-blue-router.svg");
});

import { iconFallback } from "../src/lib/devicons.js";
test("a broken device icon is replaced once by its kind's default icon", () => {
  const svgImage = { tagName: "image", dataset: {}, attrs: {}, setAttribute(k, v) { this.attrs[k] = v; } };
  iconFallback({ currentTarget: svgImage }, "uploaded/gone-pack/core-router.svg");
  assert.equal(svgImage.attrs.href, "/images/icons/twinax-affinity-square-blue-router.svg");
  svgImage.attrs.href = "x"; iconFallback({ currentTarget: svgImage }, "uploaded/gone-pack/core-router.svg");
  assert.equal(svgImage.attrs.href, "x");                                    // only once: no loop if the default fails too
  const img = { tagName: "IMG", dataset: {}, src: "" };
  iconFallback({ currentTarget: img }, "Firewall.png");
  assert.equal(img.src, "/images/icons/twinax-affinity-square-blue-firewall.svg");
});

test("the removed logo symbols are drawn with the neutral ones of the same set (owner 12-04)", () => {
  assert.equal(iconName("gns3-affinity-square-blue-docker.svg"), "twinax-affinity-square-blue-container.svg");
  assert.equal(iconName("gns3-affinity-circle-blue-docker.svg"), "twinax-affinity-circle-blue-container.svg");
  assert.equal(iconName("twinax-affinity-square-blue-vmware.svg"), "twinax-affinity-square-blue-vm.svg");
  assert.equal(iconName("gns3-affinity-circle-blue-virtualbox.svg"), "twinax-affinity-circle-blue-vm.svg");
});

test("CB-18: the gns3-affinity-* names of labs and imported lab files are a read-only alias of the twinax-affinity-* files", async () => {
  const fs = await import("node:fs");
  const shipped = new Set(fs.readdirSync(new URL("../../symbols/", import.meta.url)));
  assert.ok(![...shipped].some((f) => f.startsWith("gns3-")), "no symbol file keeps the gns3- prefix");
  for (const old of ["gns3-affinity-circle-blue-router.svg", "gns3-affinity-square-blue-lan.svg", "gns3-affinity-square-blue-dna2.svg"]) {
    const n = iconName(old);
    assert.equal(n, old.replace("gns3-affinity-", "twinax-affinity-"));
    assert.ok(shipped.has(n), n);
    assert.equal(iconUrl(old), `/images/icons/${n}`);
  }
  assert.equal(kindIcon("Router.png").startsWith("twinax-affinity-"), true);            // new choices are stored with the new name
});
