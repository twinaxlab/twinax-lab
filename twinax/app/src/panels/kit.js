// Shared helpers for the native toolbar panels: calls that carry the open lab, and small formatters.
import { get, post, readable } from "../lib/api.js";

// Every GET is remembered, so a popup shows its last data the instant it opens and refreshes underneath (no empty flash).
const memo = new Map();
const mkey = (lab, p) => `${lab || ""}|${p}`;
export const peek = (lab, p) => memo.get(mkey(lab, p));
export const forget = (lab, p) => memo.delete(mkey(lab, p));
export const lget = (lab, p) => get(p + (lab ? `${p.includes("?") ? "&" : "?"}lab=${encodeURIComponent(lab)}` : "")).then((d) => { memo.set(mkey(lab, p), d); return d; });

// What each toolbar popup reads first; fetched when the pointer reaches its button, so the first open is already filled.
const NEEDS = { configs: ["/configsets"], history: ["/git/log", "/git/remote"], schedule: ["/lab", "/groups", "/schedule"],
                checks: ["/workbook", "/lab", "/checks", "/experiments"], automation: ["/lab", "/web/nodes"], web: ["/web/nodes", "/web/browser", "/lab"], status: ["/status"],
                settings: ["/manage/backups", "/manage/l6g/logs/sources", "/manage/l6g/update", "/manage/l6g/proxy", "/status"],
                machines: ["/manage/cluster"], people: ["/manage/users", "/labs/overview?folder=/&deep=1"],
                store: ["/store/catalogue?q=&vendor=", "/store/jobs", "/images"] };
const recent = new Map();
export function prefetch(lab, group) {
  for (const p of NEEDS[group] || []) {
    const global = p === "/status" || p === "/capture" || p === "/images" || p.startsWith("/manage/") || p.startsWith("/store/") || p.startsWith("/labs/overview");
    const k = mkey(global ? null : lab, p);
    if (Date.now() - (recent.get(k) || 0) < 2000) continue;
    recent.set(k, Date.now());
    lget(global ? null : lab, p).catch(() => {});
  }
}
export const lpost = (lab, p, b = {}) => post(p, lab ? { ...b, lab } : b);
export const lurl = (lab, p) => `/api/twinax${p}${lab ? `${p.includes("?") ? "&" : "?"}lab=${encodeURIComponent(lab)}` : ""}`;

export const when = (t) => new Date(t * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
export const ago = (t) => {
  const d = Math.floor(Date.now() / 1000) - t;
  return d < 60 ? "just now" : d < 3600 ? `${Math.floor(d / 60)} min ago` : d < 86400 ? `${Math.floor(d / 3600)} h ago` : when(t);
};
export const dur = (s) => (s == null ? "–" : s < 60 ? `${Math.floor(s)} s` : s < 3600 ? `${Math.floor(s / 60)} min` : s < 86400 ? `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min` : `${Math.floor(s / 86400)} d ${Math.floor((s % 86400) / 3600)} h`);
export const kb = (b) => (b > 1048576 ? `${(b / 1048576).toFixed(1)} MB` : `${(b / 1024).toFixed(1)} KB`);

// Runs an action and reports the outcome in the panel's message line: act(setMsg, fn, okText | (result) => text)
export async function act(setMsg, fn, ok) {
  try { const r = await fn(), t = ok && (typeof ok === "function" ? ok(r) : ok); if (t) setMsg(typeof t === "object" ? t : { text: t }); return r; }
  catch (e) { setMsg({ bad: true, text: e.message }); return null; }
}

// What a restore of a version's configs did, the ones left out by name (Duet C-420)
export function restoredSaid({ restored, no_device = [], refused = [] }) {
  const names = (l) => l.map((n) => n.replace(/\.cfg$/, "")).join(", ");
  return { bad: !!refused.length || (!restored.length && !!no_device.length), text: [`Restored ${restored.length === 1 ? "1 config" : `${restored.length} configs`}`,
    no_device.length && `No device here for ${names(no_device)}`, refused.length && `Not taken by ${names(refused)}`].filter(Boolean).join(". ") + "." };
}
// Why an image was not installed, from the job's last line: the server's own sentence ("Failed: ...") as it is; only what
// is no sentence is guessed at (Duet C-412: an upload refused for its backing file was "The image source did not answer")
export function jobReason(last) {
  const t = last || "", said = t.replace(/^Failed:\s*/, "");
  if (/no space left|disk full|not enough free/i.test(t)) return "The disk is full. Free some space and try again.";
  if (/^Failed:/.test(t) && readable(said) && !/^(HTTP Error|The read operation|timed out|\[)/i.test(said)) return said[0].toUpperCase() + said.slice(1).replace(/\.?$/, ".");
  if (/conversion failed|qemu-img/i.test(t)) return "The disk file could not be converted. Check that the file is whole.";   // the program's own line is in Details
  if (/urlopen|resolve|connection|connect|timed out|timeout|unreachable|network|refused|404|403|503|ssl|download|registry|pull access/i.test(t)) return "The image source did not answer. Try again later.";
  return said || "The job stopped without a message.";
}

// A panel's repeated read: a missed answer is said, and taken away again by the next good one, never what an action said.
export async function look(setMsg, fn) {
  try { await fn(); setMsg({ back: true }); } catch (e) { setMsg({ bad: true, text: e.message, missed: true }); }
}
export const next = (msg, m) => (m?.back ? (msg?.missed ? null : msg) : m);

// Repeats fn every ms while the panel is open; returns the cleanup for $effect / onMount.
export function poll(fn, ms) { fn(); const t = setInterval(fn, ms); return () => clearInterval(t); }

// Image store data, fetched when the pointer reaches its button.
export const prefetchStore = () => prefetch(null, "store");

// Escape in the image store closes the innermost layer it draws itself. The upload and import sheets are popups of their
// own (ds/Dialog): they get Escape themselves and refuse it while an upload or import runs (review: a capture listener
// here used to cancel a running upload first). -> "add" | "product" | null
export function escapeLayer({ asking, toolOpen, uploadOpen, addOpen, open }) {
  if (asking || toolOpen || uploadOpen) return null;
  return addOpen ? "add" : open ? "product" : null;
}
