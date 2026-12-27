// The words and small rules of the administrator's pages (Machines, People, Backups, Logs, NAT cloud), tested without a page.
import { count, kindLabel } from "./format.js";

const day = (d, now = new Date()) => `${d.toLocaleString([], { day: "numeric", month: "short", ...(d.getFullYear() === now.getFullYear() ? {} : { year: "numeric" }) })}, ${d.toLocaleString([], { hour: "2-digit", minute: "2-digit" })}`;
export const dayTime = (t) => day(new Date(t * 1000));

// A page list whose page changed from outside it (a menu, a link): a focus left on the old item belongs on the current
// one, so the ring never sits on a page that is not shown (rows 10, 22); a focus lost with the old page (its field went)
// starts there too. Focus elsewhere is left alone.
export const staleFocus = (list, active) => (list && (!active || active === active.ownerDocument?.body || (list.contains(active) && !active.hasAttribute("aria-current"))) ? list.querySelector("[aria-current]") : null);

// How long ago a machine was last heard: hours become days after two days (row 24)
export const since = (s) => (s < 120 ? "a moment ago" : s < 7200 ? `${Math.round(s / 60)} min ago` : s < 172800 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} days ago`);

// ---- backups (row 27): a file name is never shown; a backup is named by its day, and why it was made by words
const WHY = { daily: "Daily", "before-restore": "Before a restore", "before-update": "Before an update" };
export const backupWhy = (r) => (!r || r === "manual" ? "" : WHY[r] || r[0].toUpperCase() + r.slice(1).replace(/-/g, " "));
const FILE = /\S*backup-(\d{4})(\d\d)(\d\d)-(\d\d)(\d\d)(\d\d)(?:-([a-z-]+?))?(?:-\d+)?\.tar\.gz/g;
export function backupWords(text) {
  let t = String(text || "").replace(/^(restore|backup)( failed)?: /, (_, what, bad) => (bad ? `The ${what} failed: ` : what === "backup" ? "Backed up: " : ""));
  t = t.replace(FILE, (_, y, mo, d, h, mi, s, why) => `the backup of ${day(new Date(+y, mo - 1, +d, +h, +mi, +s))}${why && WHY[why] ? ` (${WHY[why].toLowerCase()})` : ""}`);
  t = t.replace("Backed up: the backup of ", "Backed up: ").replace("; the state before was saved as ", ". The state before it is kept as ");
  const [head, ...notes] = t.split("; ");
  const say = head ? head[0].toUpperCase() + head.slice(1) : "";
  return { text: say && !/[.!?]$/.test(say) ? `${say}.` : say, notes: notes.map((n) => n[0].toUpperCase() + n.slice(1)) };
}
export const jobWords = (job) => ({ backup: "Backing up", restore: "Restoring", "off-server backup": "Copying" }[job] || (job ? job[0].toUpperCase() + job.slice(1) : ""));

// ---- logs (row 88): what a log is, in words; one image's download says which image
const LOG = { service: "twinax service", agent: "Machine software", devices: "Devices", updates: "Updates and setup" };
export function logName(s) {
  if (LOG[s.id]) return LOG[s.id];
  const m = /^pull-(\d+)-([a-z]+)-(.+?)\.log(\.gz)?$/.exec(s.name);
  const at = s.at ? `, ${dayTime(s.at)}` : "";
  // a disk image's download is named by its number in the image index (core.store_pull): the kind is said, never the number
  if (m) return m[2] === "lab" && m[3] === "images" ? `Images for a lab${at}` : /^\d+$/.test(m[3]) ? `Image download, ${kindLabel(m[2])}${at}`
    : `Image download: ${m[2] === "docker" ? m[3].replace(/_([^_]*)$/, ":$1") : m[3]}${at}`;
  return /^update\.log/.test(s.name) ? "Last update" : /^[0-9a-f-]{20,}\.log/.test(s.name) ? `Image upload${at}` : s.name.replace(/\.log(\.gz)?$/, "");
}

// ---- NAT cloud (row 10): each address it gave, with the device of the open lab that holds it
export function leaseRows(leases, addrs, nodes) {
  const by = {};
  for (const [id, ports] of Object.entries(addrs || {})) for (const p of Object.values(ports || {})) if (p?.mac) by[p.mac.toLowerCase()] = nodes?.[id]?.name;
  return (leases || []).map((l) => ({ ip: l.ip, name: by[String(l.mac).toLowerCase()] || (l.host && l.host !== "*" ? l.host : "A device in another lab") }));
}

// ---- people (rows 23, 86)
export const ROLES = [["admin", "Admin", "Everything, this server's settings too"], ["editor", "Editor", "Builds and runs labs"], ["user", "User", "Runs labs, cannot change them"]];
export const roleName = (r) => ROLES.find(([id]) => id === r)?.[1] || "Unknown";
export const peopleSift = (list, q) => { const w = q.trim().toLowerCase(); return w ? list.filter((u) => `${u.user} ${u.name || ""} ${roleName(u.rule?.role)}`.toLowerCase().includes(w)) : list; };
export const runningWords = (u) => (u.running_nodes ? `${count(u.running_nodes, "device")}, ${u.running_mb} MB` : "–");
// A new account's request: only what was typed (the server fills the rest)
export const newAccount = (a) => ({ username: a.username.trim(), name: a.name.trim(), password: a.password, role: a.role, ...(a.email.trim() ? { email: a.email.trim() } : {}) });
// What an edit of one account sends; `over`: what an action on several accounts changes, the rest kept as it is
export const ruleOf = (u, over = {}) => ({ user: u.user, role: u.rule.role || "admin", folder_lock: !!u.rule.folder_lock, home: u.rule.home || "", ram_mb: u.rule.ram_mb || "", cpus: u.rule.cpus || "", valid_from: u.rule.valid_from || "", valid_to: u.rule.valid_to || "", ...over });

// ---- machines (row 24)
export const machineKind = (m) => (m.id !== "master" && !m.seq && m.state === "unreachable" ? "connecting" : m.state);
export const answers = (m) => m.id === "master" || ["healthy", "degraded", "draining"].includes(m.state);
// The second machine software of this server (host_agent) is not a machine of its own: what it runs is this server's
const on = (m) => (m?.running || []).filter((d) => d.state !== "stopped").length;
export const devicesOn = (m, all) => on(m) + (m.id === "master" ? on(all.find((x) => x.host_agent)) : 0);
// The dot of a machine's state, the same on Machines and Updates (row 25)
export const STATE_TONE = { healthy: "run", degraded: "warn", draining: "off", connecting: "boot", rebooting: "boot", sleeping: "off", powered_off: "off", offline: "off", unreachable: "fail" };
// A machine's note on Updates as [sentence, how]: the command to type on that machine (l6g_update.agent_note) is kept
// behind a disclosure, never in the sentence; a note always ends as a sentence does
export function noteParts(note) {
  const s = String(note || "").trim(), m = /^(.*?): (on that machine, .*)$/s.exec(s);
  const end = (t) => (t && !/[.!?)]$/.test(t) ? `${t}.` : t);
  return m ? [end(m[1]), m[2][0].toUpperCase() + m[2].slice(1)] : [end(s), ""];
}
// What is wrong or worth knowing about a machine that answers, in sentences
export function machineNotes(m) {
  const out = [];
  if (!answers(m)) return out;
  if (m.state === "degraded") out.push(`It answers in ${Math.round(m.latency_ms)} ms${m.loss_pct ? ` and loses ${m.loss_pct} % of what is sent` : ""}. Devices may lag.`);
  if (m.caps?.kvm === false) out.push("It cannot run virtual machines: turn on virtualisation in its BIOS or VM settings.");
  if (m.other_qemu) out.push(`It runs QEMU ${m.other_qemu.has}, not the cluster's ${m.other_qemu.want}: a running device may have to restart to move between the two.`);
  if (m.skew_flag) out.push(`Its clock is off by ${Math.round(Math.abs(m.skew_s))} s.`);
  if (m.no_path?.length) out.push(`It cannot reach ${m.no_path.join(", ")}.`);
  return [...out, ...(m.res?.notes || [])];
}
// Under a machine's memory meter: what sits in swap and what sharing identical memory saves; nothing when there is none.
const size = (mb) => (mb < 1024 ? `${Math.round(mb)} MB` : `${(mb / 1024).toFixed(1)} GB`);
export const memoryWords = (m) => [m.res?.swap_used_mb >= 1 && `${size(m.res.swap_used_mb)} in swap`, m.res?.ksm_shared_mb >= 1 && `Sharing saves ${size(m.res.ksm_shared_mb)}`].filter(Boolean);
// How fresh the copies of its devices' disks are (cluster.last_copy); nothing for this server, or where nothing runs
export const copyWords = (m, now = Date.now() / 1000) => (!m.copied ? "" : m.copied.at == null ? "Not copied yet" : `Copied ${since(Math.max(0, now - m.copied.at))}${m.copied.missing ? `, ${m.copied.missing} not yet` : ""}`);
// What a machine that is gone was running, one line per lab: [["Branch office", ["R1", "R2"]]]
export function heldByLab(held) {
  const by = new Map();
  for (const h of held || []) { const l = String(h.path || "").replace(/^\//, "").replace(/\.yaml$/, "") || "A deleted lab"; by.set(l, [...(by.get(l) || []), h.name]); }
  return [...by];
}
// What "Start them on another machine" did
export function awaySaid(r, name) {
  const out = [];
  if (r.started) out.push(`${count(r.started, "device")} ${r.started === 1 ? "is" : "are"} being started on another machine. One that cannot start says why in its lab.`);
  if (r.fresh?.length) out.push(`${r.fresh.join(", ")} ${r.fresh.length === 1 ? "starts" : "start"} from the image: the disk stayed on ${name}.`);
  for (const f of r.failed || []) out.push(`${f.name} was not started: ${f.why}.`);
  return { tone: r.failed?.length ? "warn" : "ok", text: out.join(" ") || `${name} held no device.` };
}

// ---- images: a product's versions as a person chooses among them. The image index lists some files twice under one name, and
// a name is one place on the server: one line each (the one that is here, else the index's latest). What is installed first.
export function oneEach(versions) {
  const by = new Map();
  for (const v of versions || []) { const was = by.get(v.name); if (!was || (!was.installed && (v.installed || (v.id ?? -1) > (was.id ?? -1)))) by.set(v.name, v); }
  return [...by.values()].sort((a, b) => !!b.installed - !!a.installed);
}
