// The activity log in words (F26): one sentence per kind of event, devices by their names, never a raw key or "node 3".
// nameOf(id) -> the device's name, or "" when the lab no longer has it.
import { failShort } from "./devstate.js";
const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);
const ifname = (nodes, end) => {                       // "3:0" -> "R1 e0/0"
  const [n, i] = String(end || "").split(":");
  const node = nodes?.[n];
  return node ? `${node.name} ${node.interfaces?.[i]?.name || `port ${i}`}` : "";
};

export function eventText(e, nodes = {}) {
  const k = e?.kind || "", d = e?.detail || {};
  const dev = (e?.node != null && nodes?.[String(e.node)]?.name) || (e?.node != null ? "A device" : "");
  const end = e?.link ? ifname(nodes, String(e.link).split("-")[0]) : "";
  const at = (s) => (dev ? `${dev}: ${s}` : cap(s));
  const T = {
    // a device's power events (device.* since 2026-12-02, F16); the experiment.* names below are lines stored before that
    "device.start": () => `${dev} started`, "device.stop": () => `${dev} stopped`, "device.wipe": () => `${dev} wiped`,
    "device.add": () => `${dev} added`, "device.delete": () => `${dev} deleted`, "device.rename": () => `${dev} renamed${d.name && d.name !== dev ? ` to ${d.name}` : ""}`,
    "device.reload": () => `${dev} reloaded`, "device.crashed": () => `${dev} stopped unexpectedly`,
    "device.failed": () => `${dev} failed to ${d.action || "start"}${d.reason ? `: ${failShort(d.reason)}` : ""}`,
    "experiment.start": () => `${dev} started`, "experiment.stop": () => `${dev} stopped`, "experiment.wipe": () => `${dev} wiped`,
    "experiment.reload": () => `${dev} reloaded`, "experiment.failed": () => `${dev} failed to ${d.action || "start"}`,
    "experiment.crashed": () => `${dev} stopped unexpectedly`,
    "experiment.savepoint_taken": () => `Save point${d.label ? ` "${d.label}"` : ""} taken`,
    "experiment.savepoint_restored": () => `Save point${d.label ? ` "${d.label}"` : ""} restored`,
    "experiment.link_up": () => at(`traffic resumed on ${end || "a cable"}`), "experiment.link_down": () => at(`traffic stopped on ${end || "a cable"}`),
    "experiment.link_quality": () => at(`cable quality changed on ${end || "a cable"}`),
    "experiment.impairment_apply": () => `Profile${d.profile ? ` "${d.profile}"` : ""} applied to ${(d.links || []).length || "the chosen"} cable${(d.links || []).length === 1 ? "" : "s"}`,
    "experiment.impairment_clear": () => `Cable quality cleared on ${(d.links || []).length || "the chosen"} cable${(d.links || []).length === 1 ? "" : "s"}`,
    "experiment.checks": () => (d.total != null ? `Checks run: ${d.passed ?? 0} of ${d.total} passed` : "Checks run"),
    "experiment.day0_apply": () => `Starting configs applied to ${(d.nodes || []).length || "the chosen"} device${(d.nodes || []).length === 1 ? "" : "s"}`,
    "experiment.run": () => "Experiment started", "experiment.done": () => ({ failed: "Experiment failed", cancelled: "Experiment cancelled" })[d.status] || "Experiment finished",
    "experiment.fault": () => "Fault put in place", "experiment.restore": () => (d.ok === false ? `The fault could not be undone${d.errors?.[0] ? `: ${d.errors[0]}` : ""}` : "Fault undone"),
    "link.add": () => `Cable added${end ? ` at ${end}` : ""}`, "link.delete": () => `Cable removed${end ? ` at ${end}` : ""}`,
    "link.rewire": () => at(`cable moved${end ? ` (${end})` : ""}`),
    "alarm.start": () => at(`alarm${d.resource ? `: ${d.resource}` : ""}`), "alarm.end": () => at("alarm cleared"),
    "console.share": () => at(`console shared${d.to ? ` with ${d.to}` : ""}`), "console.join": () => at("console joined"),
    "console.revoke": () => at("console share ended"),
  };
  if (T[k]) return T[k]();
  const cfg = /^experiment\.config_(\w+)$/.exec(k);
  if (cfg) return `Config set${d.name ? ` "${d.name}"` : ""}: ${cfg[1]}`;
  const words = k.split(".").pop().replace(/_/g, " ");              // an unknown kind: readable words, never the raw key
  return words ? at(words) : "Something changed";
}

// The live activity log (App): one sentence for every lab operation the server sends (F26, review: nothing is dropped and
// no key is shown). nameOf(id) / netOf(id) -> a name or undefined. Moves are not news; an operation this list does not
// know reads "changed the lab".
const ATTR = { name: "name", name_at: "name's place", icon: "symbol", firstmac: "MAC address", locked: "position lock", left: "position", top: "position", z: "stacking order",
  cpu: "CPUs", ram: "memory", ethernet: "ports", image: "image", console: "console", config: "startup config", delay: "start delay" };
const attrWords = (attrs) => [...new Set(Object.keys(attrs || {}).map((k) => ATTR[k] || "settings"))].join(", ") || "settings";
export function opText(op, nameOf = () => undefined, netOf = () => undefined, prev = null) {
  const o = op || {}, nm = (id) => nameOf(id) || "a device", nw = (id) => netOf(id) || "a switch";
  switch (o.op) {
    case "move": case "move_many": case "position": return null;
    case "state": return o.node !== undefined ? `${nm(o.node)} ${o.state}` : `${(o.nodes || []).length} devices ${o.state}`;
    case "start": case "stop": case "wipe": case "reload": {
      const verb = { start: "started", stop: "stopped", wipe: "wiped", reload: "reloaded" }[o.op];
      return o.all ? `${verb} every device` : o.nodes ? `${verb} ${o.nodes.length} devices` : `${verb} ${nm(o.node)}`;
    }
    case "add_node": return `added ${(o.ids || []).map(nm).join(", ") || "a device"}`;
    case "duplicate": return `duplicated ${nm(o.node ?? o.id)}`;
    case "delete_node": return `deleted ${nm(o.id)}`;
    case "set_node": return `changed ${nm(o.id)}: ${attrWords(o.attrs)}`;
    case "add_network": return `added ${o.name || nw(o.id)}`;
    case "delete_network": return `deleted ${nw(o.id)}`;
    case "set_network": return `changed ${nw(o.id)}`;
    case "link": return `cabled ${nm(o.a?.node)} ${o.a?.iface_name || ""} to ${nm(o.b?.node)} ${o.b?.iface_name || ""}`.replace(/\s+/g, " ").trim();
    case "unlink": return "removed a cable";
    case "attach": return `connected ${nm(o.node)} ${o.iface_name || ""}`.trim();
    case "detach": return `disconnected ${nm(o.node)} ${o.iface_name || "from its switch"}`;
    case "link_style": return "changed a cable's style";
    case "link_state": {
      if (!o.now) return null;                                    // a machine confirming its values: nobody did anything
      const was = prev || { stopped: false, disconnected: { a: false, b: false } }, same = (k) => JSON.stringify(o.now[k]) === JSON.stringify(was[k]);
      if (!same("disconnected")) return Object.values(o.now.disconnected || {}).some(Boolean) ? "pulled a cable" : "plugged a cable back in";
      if (!same("stopped")) return o.now.stopped ? "stopped traffic on a cable" : "resumed traffic on a cable";
      return "changed the quality of a cable";
    }
    case "add_text": return "added a drawing";
    case "set_text": return "changed a drawing";
    case "delete_text": return "deleted a drawing";
    case "placement": return `chose the machine of ${nm(o.node)}`;
    case "frozen": return `${nm(o.node)} ${o.frozen === false ? "resumed" : "paused"}`;
    // engine step 7: what became of a device's day-0 files at its start (from its machine), and a file changed or given
    // back in its popup (review 3, item 8: these read "changed the lab", also when they failed)
    case "serial_late": return o.said;
    case "unsaved": return o.said ? `changes to this lab are not saved: ${o.said}` : "changes to this lab are saved again";
    case "boot_delay": return `${nm(o.node)} starts in ${o.seconds} s (its boot delay)`;
    case "cloud_wait": return o.said ? `${nm(o.node)}: ${o.said}` : `every port of ${nm(o.node)} is connected now`;
    case "config_push": return `${nm(o.node)}: its saved config was not pushed. ${o.said}`;
    case "disk_wait": return o.said ? `${nm(o.node)}: ${o.said}` : `${nm(o.node)} runs on: the disk of its machine has room again`;
    case "machine_type": return `${nm(o.node)} runs on machine type ${o.runs}: its saved ${o.asked} is not in the QEMU it started on`;
    case "day0": return o.result === "applied" ? `day-0 files given to ${nm(o.node)}`
      : o.result === "partial" ? `day-0 files of ${nm(o.node)} given in part${o.reason ? `: ${o.reason}` : ""}`
      : o.result === "failed" ? `day-0 files of ${nm(o.node)} failed${o.reason ? `: ${o.reason}` : ""}`
      : `day-0 files of ${nm(o.node)} not given${o.reason ? `: ${o.reason}` : ""}`;
    // G step 5: a switch that stopped at its boot loader (NX-OS 9000v) was booted from the one system image on its flash
    case "boot_loader": return o.result === "booted" ? `${nm(o.node)} stopped at its boot loader: booted ${o.file}`
      : `${nm(o.node)} stopped at its boot loader${o.reason ? `: ${o.reason}` : ""}`;
    case "day0_files": return `day-0 file ${o.name || ""} of ${nm(o.node)} ${o.altered === false ? "given back to its type" : "changed"}`.replace(/\s+/g, " ");
    case "snapshot": return o.action === "taken" ? `save point "${o.label}" taken` : o.action === "restored" ? `save point "${o.label}" restored` : "used a save point";
    case "timer": return o.reason ? `the lab timer ran out; configs not saved: ${o.reason}`
      : `the lab timer ran out; ${o.saved || 0} configs saved${o.missed ? `, ${o.missed} not` : ""}; the lab stops`;
    default: return o.op ? "changed the lab" : null;
  }
}
