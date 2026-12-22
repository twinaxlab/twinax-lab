// The device panel, grouped the way GNS3's device browser groups it, and the icon sets for "Change symbol":
// twinax's own symbol sets, installed in the icon folder (twinax-affinity-*, twinax-carbon-*, twinax-redhat-*; the old
// gns3-affinity-* names are read as their twinax-affinity-* files: devicons.js unalias).
import { unalias } from "./devicons.js";

export const ORDER = ["Routers", "Switches", "End devices", "Security devices"];
const MAP = { Routers: "Routers", Switches: "Switches", Firewalls: "Security devices", Wireless: "Switches" };

export function groupOf(d) {
  return d.type === "docker" ? "End devices" : MAP[d.category] || "End devices";
}

export function group(devices) {
  const by = new Map(ORDER.map((l) => [l, []]));
  for (const d of devices) by.get(groupOf(d)).push(d);
  return ORDER.map((label) => ({ label, items: by.get(label).sort((a, b) => a.name.localeCompare(b.name)) })).filter((g) => g.items.length);
}

export function search(devices, q) {
  const s = (q || "").trim().toLowerCase();
  if (!s) return devices;
  return devices.filter((d) => [d.name, d.template, d.category, groupOf(d)].some((v) => (v || "").toLowerCase().includes(s)));
}

export function iconSetOf(file) {
  const m = /^(twinax-affinity-(?:circle|square)-[a-z]+|twinax-carbon|twinax-redhat)-/.exec(unalias(file));
  return m ? m[1] : file.startsWith("uploaded/") ? "twinax-uploaded" : "other";
}

// Symbol names people read (F26): curated where the file name is a slug, an acronym or a variant number; otherwise the
// file name cleaned (words, sentence case, a trailing number shown as a variant). No symbol is ever nameless.
// row 20: a variant is named by what it shows (firewall3 is a skip arrow, not a firewall), never "Firewall 3"
const SYMBOL_NAMES = { atm: "ATM", dna: "DNA", dna2: "DNA strand", dslam: "DSLAM", isdn: "ISDN", nas: "NAS", nat: "NAT", nat2: "NAT cloud",
  firewall3: "Skip", grid2: "Mesh", inspect2: "Inspect, thin", router2: "Arrows in",
  "network-1": "Ring of circles", "network-2": "Tree", "network-3": "Path", "network-4": "Hub and spokes",
  ldap: "LDAP", lan: "LAN", vrf: "VRF", vpn: "VPN", wlc: "Wireless controller", xml: "XML", vm: "Virtual machine", rj45: "RJ45 port",
  scull: "Skull", "data-base": "Database", ip_phone: "IP phone", "phone-ip": "IP phone", switch_l3: "Layer 3 switch",
  "switch-layer-2": "Layer 2 switch", "switch-layer-3": "Layer 3 switch", switch_multilayer: "Multilayer switch",
  vmware: "VMware", virtualbox: "VirtualBox", kubernetes: "Kubernetes", docker: "Docker", wifi: "Wi-Fi", wifi_ap: "Wi-Fi access point",
  "wifi-bridge": "Wi-Fi bridge", "router-wifi": "Wi-Fi router", "gateway-vpn": "VPN gateway", load_balancer: "Load balancer",
  loadbalancer: "Load balancer", "load-balancer-global": "Global load balancer", "load-balancer-local": "Local load balancer",
  "load-balancer-network": "Network load balancer", "application-web": "Web application", "server-dns": "DNS server",
  "server-proxy": "Proxy server", client_vm: "Client VM", "object-storage": "Object storage", "bare-metal-server": "Bare-metal server",
  "container-software": "Container", container: "Container" };
export function iconLabel(file) {
  const set = iconSetOf(file);
  file = unalias(file);
  const slug = (set === "twinax-uploaded" ? file.slice("uploaded/".length) : set === "other" ? file : file.slice(set.length + 1)).replace(/\.(svg|png|jpe?g)$/i, "");
  if (SYMBOL_NAMES[slug]) return SYMBOL_NAMES[slug];
  const m = /^(.*?)(\d+)$/.exec(slug);                                       // firewall3 -> Firewall 3
  const words = (m && !/[-_ ]$/.test(m[1]) && m[1] ? m[1] : slug).replace(/[-_]+/g, " ").trim();
  const name = words.charAt(0).toUpperCase() + words.slice(1);
  return m && m[1] && !/[-_ ]$/.test(m[1]) ? `${name}, style ${m[2]}` : name;
}

// twinax's own sets (user, 2026-11-30), named by how they look (F30): who drew them is credited
// in NOTICE, never in the interface. The ids stay as they are, so a saved choice and the symbols stored in labs still resolve.
const SET_NAMES = { "twinax-affinity-square-blue": "Square", "twinax-affinity-circle-blue": "Round", "twinax-carbon": "Outline", "twinax-redhat": "Solid",
  "twinax-uploaded": "Uploaded" };
const plainName = (id) => { const w = id.replace(/^(twinax-affinity-|twinax-)/, "").replace(/-/g, " "); return w.charAt(0).toUpperCase() + w.slice(1); };
const RANK = ["twinax-affinity-square-blue", "twinax-affinity-circle-blue", "twinax-carbon", "twinax-redhat", "twinax-uploaded"];
export function iconSets(files) {
  files = files.filter((f) => !/-template\.svg$/.test(f));      // the frame those sets were drawn in: a blank square
  const sets = new Map();
  for (const f of new Set([...files].map(unalias))) {     // a server that still lists the old names gives the renamed files, once
    const id = iconSetOf(f);
    if (id === "other") continue;
    if (!sets.has(id)) sets.set(id, { id, name: SET_NAMES[id] || plainName(id), files: [] });
    sets.get(id).files.push(f);
  }
  const rank = (id) => (RANK.indexOf(id) + 1 || 99);
  return [...sets.values()].sort((a, b) => rank(a.id) - rank(b.id) || a.id.localeCompare(b.id));
}

// An image's name for a person (row 20): a product the store has no words for comes as its file key ("ceos", "nat-node"),
// so it reads as words; the program's own name (QEMU) is the type's word, "virtual machine", everywhere.
const PRODUCT_NAMES = { ceos: "cEOS", "nat-node": "NAT gateway" };
export function productName(name) {
  const k = String(name || "");
  if (PRODUCT_NAMES[k]) return PRODUCT_NAMES[k];
  if (/^[a-z0-9]+(?:[-_.][a-z0-9]+)*$/.test(k)) { const w = k.replace(/[-_.]+/g, " "); return w.charAt(0).toUpperCase() + w.slice(1); }
  return k.replace(/\bQEMU\b/g, "virtual machine").replace(/\bnode\b/g, "device").replace(/\bAgent\b/g, "service");   // "node" and "agent" are no words of ours (glossary)
}

// The palette (engine step 7): the server's groups by kind, each already in its order (fastest to ready on this cluster
// first, unmeasured types in their place). The dock's buttons are kinds; "All devices" is every group in turn.
export const KIND_OF = { Routers: "router", Switches: "switch", "End devices": "host", "Security devices": "firewall", Services: "service" };

// What a tile says under its name: the time to ready measured here, or nothing (row 44); a parked device says so first.
export function tileFacts(t) {
  return t.note || (t.installed && t.measured ? `ready in ${t.ready_s < 10 ? t.ready_s.toFixed(1) : Math.round(t.ready_s)} s` : "");
}

// The get popup's words for a missing image, per way it is got.
export const GET_WORDS = {
  pull: { title: "Pull it", text: "Your server pulls the public image from its registry." },
  build: { title: "Build it", text: "Your server builds it from twinax lab's recipe, with public packages." },
  download: { title: "Download it", text: "Your server downloads it from its publisher and checks its checksum." },
  guide: { title: "Where to get it", text: "" },
};

// What the dock shows when a category opens: the newest reading made in the background, else what it showed; never a wait.
export const paletteAtOpen = (shown, next) => next || shown || null;

// A type whose image has just arrived: only its tile changes (it can be added now); the order waits for the next opening.
export function markInstalled(palette, id) {
  if (!palette?.groups) return palette;
  return { ...palette, groups: palette.groups.map((g) => ({ ...g, types: g.types.map((x) => (x.id === id ? { ...x, installed: true, get: undefined } : x)) })) };
}

// The palette in sections for the device panel and the Add device popup: one kind with no heading; All devices, or
// typed words (which search every kind), as one section per kind, in the server's kind order. null: no palette yet (the
// template list is shown instead).
export const KIND_WORD = { router: "Routers", switch: "Switches", host: "Hosts", firewall: "Security", service: "Services" };
export function paletteSections(palette, open, q = "") {
  if (!palette?.groups) return null;
  const s = (q || "").trim().toLowerCase(), kind = KIND_OF[open];
  const hit = (t) => !s || [t.label, t.id, t.kind].some((v) => (v || "").toLowerCase().includes(s));
  if (!s && open !== "All devices") return [{ g: null, items: (palette.groups.find((g) => g.kind === kind)?.types || []).filter(hit) }];
  return palette.groups.map((g) => ({ g: KIND_WORD[g.kind] || g.kind, items: g.types.filter(hit) })).filter((x) => x.items.length);
}

// The short name a new device type is stored under (its image folders start with it): made from the name a person typed,
// never asked for (look list row 91). "" when nothing in the name can be used; a taken one gets a number.
export function shortName(text, taken = []) {
  const s = String(text || "").normalize("NFD").toLowerCase().replace(/[^a-z0-9]/g, "").replace(/^[0-9]+/, "").slice(0, 24);
  if (s.length < 2) return s ? `${s}type` : "";
  let n = s;
  for (let i = 2; taken.includes(n); i++) n = `${s}${i}`;
  return n;
}
