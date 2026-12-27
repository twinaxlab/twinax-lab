// Device icons: twinax's own sets only (user, 2026-11-30). A name of one of twinax's sets (or an
// icon uploaded in the Image store, uploaded/...) is shown as it is; any other name, from an imported lab file or a template
// (Router.png, Firewall-2D-FGT-S.svg...), is shown as twinax's symbol for that kind of device. The lab keeps its name.
// The whole name is judged: a lab file's "uploaded/../../../api/..." was asked for as a picture (final audit, Duet C-509).
const OWN = /^(twinax-(affinity|carbon|redhat)-[\w-]+\.svg|uploaded\/([\w-]+\/)?[\w+][\w+ .-]*\.(svg|png|jpg))$/;
const BASE = "twinax-affinity-square-blue-";
// read-only alias (audit CB-18, 12-04): the Affinity symbols were named gns3-affinity-*; a lab, an imported lab file or a saved
// choice that names the old file is drawn with the renamed one (the lab keeps its name; new choices are stored with the new)
export const LEGACY_PREFIX = /^gns3-affinity-/;
export const unalias = (name) => (typeof name === "string" ? name.replace(LEGACY_PREFIX, "twinax-affinity-") : name);
const KINDS = [
  [/docker|container/, "docker"],
  [/firewall|asa|fgt|forti|palo|pa-|checkpoint|sophos|sonicwall|ips|ftd/, "firewall"],
  [/l3|multilayer|layer.?3/, "switch_multilayer"],
  [/switch|nexus|cat9k|sw-|-sw/, "switch"],
  [/access.?point|wifi|wlc|wireless|wlan|\bap\b/, "wifi"],
  [/laptop|notebook/, "laptop"],
  [/load.?balanc|\blb\b|f5|kemp/, "loadbalancer"],
  [/phone/, "ip_phone"],
  [/printer/, "printer"],
  [/storage|nas|san\b|disk/, "storage"],
  [/server|srv|apic|ise|vcenter/, "server"],
  [/vm|esx|vmware|hypervisor/, "vm"],
  [/cloud|internet|nat|isp/, "cloud"],
  [/desktop|pc|linux|win|client|host|vpcs|user/, "client"],
  [/router|rtr|csr|xr|vyos|mikrotik|junos|srx|vios/, "router"],
];

// the kind's file: a container is twinax's own neutral tile (owner 12-04: the Docker, VMware and VirtualBox logos are gone)
const FILE_OF = { docker: "container" };
export function kindIcon(name) {
  const s = String(name || "").toLowerCase();
  const k = KINDS.find(([re]) => re.test(s));
  const kind = k ? k[1] : "router";
  return `${BASE}${FILE_OF[kind] || kind}.svg`;
}

// a lab saved with one of the removed logo symbols is drawn with the neutral one in the same set (the lab keeps its name)
const REMOVED = /^(twinax-affinity-(?:square|circle)-blue-)(docker|vmware|virtualbox)(\.svg)$/;
export function iconName(name) {
  name = unalias(name);
  const gone = name && REMOVED.exec(name);
  if (gone) return `${gone[1]}${gone[2] === "docker" ? "container" : "vm"}${gone[3]}`;
  return name && OWN.test(name) ? name : kindIcon(name);
}

export function iconUrl(name) {
  return `/images/icons/${iconName(name)}`;
}

// ---- icon packs (user 2026-12-01): "pack:<name>" draws each device with the pack's icon for its kind, matched on the
// words in the pack's cleaned file names (iconpacks.py does the same on the server); no match: the default icon.
export const kindOf = (name) => { const s = String(name || "").toLowerCase(); const k = KINDS.find(([re]) => re.test(s)); return k ? k[1] : "router"; };
const WORDS = { router: ["router", "rtr"], switch_multilayer: ["multilayer", "l3", "layer3"], switch: ["switch", "sw"],
  firewall: ["firewall", "fw", "asa", "forti", "palo"], server: ["server", "srv"], cloud: ["cloud", "internet"], lan: ["lan", "bridge", "segment", "hub"],
  docker: ["docker", "container"], wifi: ["wifi", "wireless", "ap"], laptop: ["laptop", "notebook"], client: ["client", "pc", "desktop", "host", "workstation"] };
export function packFile(kind, files) {
  const words = WORDS[kind] || [kind], parts = [...files].sort().map((f) => [f, f.replace(/\.(svg|png)$/, "").split("-")]);
  for (const w of words) { const hit = parts.find(([, p]) => p.includes(w)); if (hit) return hit[0]; }
  return null;
}
export function packIconUrl(style, packs, name) {
  const pack = String(style).slice(5), files = packs?.[pack];
  const f = files && packFile(kindOf(name), files);
  return f ? `/images/icons/uploaded/${pack}/${f}` : iconUrl(name);
}

// An icon that does not load (an uploaded pack deleted after a device chose one of its icons) is replaced once by the
// default icon for the device's kind, never left as a broken picture. For <image> (SVG) and <img> alike.
export function iconFallback(e, name) {
  const el = e?.currentTarget;
  if (!el || el.dataset?.fallback) return;
  el.dataset.fallback = "1";
  const url = `/images/icons/${kindIcon(name)}`;
  if (el.tagName?.toLowerCase() === "img") el.src = url; else el.setAttribute("href", url);
}

// The 3D model for a device (F59): the extra models (laptop, access point, storage) by the device's own kind, the rest by
// its category (router, switch, firewall, server, host). `cat` is lib/symbols.js category(node).
const MODEL_OF = { laptop: "laptop", wifi: "ap", storage: "storage" };
export const modelKind = (n, cat) => MODEL_OF[kindOf(n?.icon || n?.template)] || cat;
