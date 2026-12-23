// Numbers as people read them (F26): a load of 1.39013671875 is 1.39; nothing else changes (text stays text).
export function num(x, digits = 2) {
  const n = typeof x === "string" && x.trim() !== "" ? Number(x) : x;
  if (typeof n !== "number" || !Number.isFinite(n)) return x ?? "–";
  return String(Math.round(n * 10 ** digits) / 10 ** digits);
}

// A count in words (F18): "0 ports", "1 port", "2 ports". One helper for every count, never "1 ports".
export const count = (n, one, many = `${one}s`) => `${n} ${Number(n) === 1 ? one : many}`;

// Nothing to show (row 64): a number not measured is one dash, a word not known is "Unknown"; the same two on every screen.
export const NONE = "–", UNKNOWN = "Unknown";

// A popup's title names its thing; without a name it is the action alone, never "undefined" (row 33).
export const titled = (what, thing) => (thing?.name ? `${what}: ${thing.name}` : what);
// A server's phrase as a sentence: a capital first (never on a card's own name, "enp3s0") and its full stop.
export function sentence(text) {
  const t = String(text || "").trim();
  return t && (/^\S*\d/.test(t) ? t : t[0].toUpperCase() + t.slice(1)) + (/[.!?]$/.test(t) ? "" : ".");
}

// A measured value with its unit (F18): zero is a value ("0 %"); no measurement is the dash, with no unit.
export const measured = (v, unit = "") => (v == null || v === "" || !Number.isFinite(Number(v)) ? NONE : `${v}${unit === "%" ? " %" : unit}`);

// A machine's state in one word set for every screen (B8: three screens had three lists; "Healthy" beside "Online").
// A state this list does not know reads "Unknown", never the server's own key.
export const MACHINE_STATE = { healthy: "Online", degraded: "Slow connection", unreachable: "Not answering", offline: "Offline",
  sleeping: "Asleep", rebooting: "Restarting", powered_off: "Powered off", draining: "No new devices", connecting: "Connecting" };
export const machineState = (s) => MACHINE_STATE[s] || (s ? "Unknown" : "–");

// A machine's name for a person: the one whose page this is says so, wherever it is named (row 59)
export const machineName = (m) => (!m ? "" : m.id === "master" ? "This server" : m.name);

// A confirmation is titled by its question (F36): "Wipe PC1? Its disk goes back to the image." becomes the title
// "Wipe PC1?" and the body "Its disk goes back to the image."; the consequence is kept. The question ends at the first "?"
// outside quotes (a save point named "works?" stays whole). A caller that gives its own title keeps its whole text as the
// body. No question: the action's name.
export function confirmParts(text, ok = "", title = "") {
  const t = String(text || "").trim();
  if (title) return { title, body: t };
  let q = -1, quote = null;
  for (let i = 0; i < t.length; i++) {
    const c = t[i];
    if (quote) { if (c === quote || (quote === "“" && c === "”")) quote = null; }
    else if (c === '"' || c === "“") quote = c;
    else if (c === "?") { q = i; break; }
  }
  if (q > 0) return { title: t.slice(0, q + 1), body: t.slice(q + 1).trim() };
  return { title: ok ? `${ok}?` : t || "Continue?", body: ok ? t : "" };
}

// What runs a device, in words (F69 review): one list for every screen (Home, Server status, Store, Inspector).
// Row 20: the names the device list already uses (Devices.svelte), never the program's own (QEMU, VPCS, Docker).
export const KIND_LABEL = { qemu: "Virtual machine", iol: "IOL", dynamips: "Dynamips", docker: "Container", vpcs: "PC simulator" };
export const kindLabel = (k) => KIND_LABEL[String(k || "").toLowerCase()] || (k ? "Other" : "Unknown");
// "3 virtual machines", "1 container": a count of devices of one kind, through count()
const KIND_NOUN = { qemu: "virtual machine", iol: "IOL device", dynamips: "Dynamips device", docker: "container", vpcs: "PC simulator" };
export const kindCount = (k, n) => count(n, KIND_NOUN[k] || "device", KIND_NOUN[k] ? `${KIND_NOUN[k]}s` : "devices");

// A template's name as the device list gives it (/devices: {template, name}); a template the server did not name reads
// "Unknown", never its file id; while the list is not loaded, a dash (review 2).
// IOL is one type for two machines: what it is, a router or a switch, is in its image's name (L2 = switch, L3 = router)
const iolLabel = (image) => `Cisco IOL${/l2(?=[-_.])/i.test(image) ? " switch" : /l3(?=[-_.])|adventerprise/i.test(image) ? " router" : ""}`;
export const templateLabel = (tid, devices = [], image = "") => {
  if (tid === "iol") return iolLabel(String(image || ""));
  if (tid === "vpcs") return "PC simulator";                    // one name for it on every screen
  if (!tid || !devices?.length) return "–";                     // the list has not answered (or failed): not yet known
  return devices.find((d) => d.template === tid)?.name || "Unknown";
};

// The button of a confirmation that names no button (review 2): the question's own verb when it destroys or undoes
// something (Delete, Remove, Stop, Restore, Reset, Wipe, Empty), in the danger style; otherwise "Continue".
const RISKY = ["delete", "remove", "stop", "restore", "reset", "wipe", "empty", "revoke", "drain", "discard"];
export function confirmButton(title) {
  const w = String(title || "").trim().split(/[\s?]+/)[0].toLowerCase();
  return RISKY.includes(w) ? { ok: w[0].toUpperCase() + w.slice(1), danger: true } : { ok: "Continue", danger: false };
}

// The "Account ends" day: stored as local midnight (seconds), shown as that same day.
export const dayOf = (t) => {
  if (!t) return "";
  const d = new Date(t * 1000), p = (n) => String(n).padStart(2, "0");   // the local date: toISOString is the UTC one
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
};
export const epochOf = (d) => (d ? Math.floor(new Date(d + "T00:00:00").getTime() / 1000) : "");

// A workbook task's text as runs of plain text and `code` (A26: the backticks were printed). A lone backtick stays text.
export function codeSpans(text) {
  const parts = String(text ?? "").split("`");
  if (parts.length % 2 === 0) parts[parts.length - 2] += "`" + parts.pop();   // an odd backtick: the last one is text
  return parts.map((s, i) => ({ code: i % 2 === 1, s })).filter((p) => p.s !== "");
}
