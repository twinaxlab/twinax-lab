// Brief L6g: the plain logic of the Logs, Updates and System admin pages and of the helper downloads (tested without a page).

export const LINES = [200, 1000, 2000];
export const CHUNK = 6 * 1024 * 1024;                 // a release file goes up in 6 MB pieces (base64 in JSON stays under 16 MB)
export const HELPERS = [["windows", "Windows", "PuTTY, SecureCRT, VNC viewers, Remote Desktop, Wireshark"],
                        ["linux", "Linux", "your terminal, TigerVNC or Remmina, FreeRDP, Wireshark"]];

// In the desktop app (twinax/desktop) links open in this computer's programs by themselves: no helper to download.
export const inDesktop = (w = globalThis) => !!w.__TWINAX_DESKTOP__;
export const helperUrl = (os) => `/api/twinax/l6g/helpers?os=${encodeURIComponent(os)}`;
export const reportUrl = "/api/twinax/manage/l6g/sysinfo";

// The log request: only what is set goes in the query
export function logQuery({ node = "master", source, lines = 200, q = "", after = "" }) {
  const p = new URLSearchParams({ node, source: source || "", lines: String(lines) });
  if (q) p.set("q", q);
  if (after) p.set("after", after);
  return `/manage/l6g/logs?${p}`;
}

// New lines of a followed log go under the old ones; the view keeps the newest `max`
export function mergeTail(have, add, max = 2000) {
  const all = [...(have || []), ...(add || [])];
  return all.length > max ? all.slice(all.length - max) : all;
}

// journald priorities: 0-3 errors, 4 warnings
export const prioClass = (p) => (p <= 3 ? "bad" : p === 4 ? "warn" : "");

export function stamp(t) {
  if (!t) return "";
  const d = new Date(t * 1000);
  const two = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())} ${two(d.getHours())}:${two(d.getMinutes())}:${two(d.getSeconds())}`;
}

// The offsets a file of `size` bytes is sent at
export function pieces(size, chunk = CHUNK) {
  const out = [];
  for (let o = 0; o < size; o += chunk) out.push([o, Math.min(size, o + chunk)]);
  return out;
}

// Bytes -> base64 without building one giant string argument (a 6 MB piece)
// Move labs here: the source a list was made from, without the password; Bring brings that one, and the list shows only
// while the page's fields still name it (a changed address or path never brings what was not listed)
const SOURCE_KEYS = ["server", "user", "project", "upload", "path"];
export const bareSource = (s) => Object.fromEntries(SOURCE_KEYS.filter((k) => s?.[k]).map((k) => [k, s[k]]));
export const sameSource = (a, b, keys = SOURCE_KEYS) => !!a && keys.every((k) => (a[k] || "") === (b?.[k] || ""));

export function toBase64(bytes) {
  let s = "";
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  return btoa(s);
}

// The same rule the server applies (l6g_proxy.check): http(s), an optional account, a name or address, a port
// a user and password without spaces, quotes, backslashes, %, #, ? or control characters; a host never starting with "-"
const PROXY = /^https?:\/\/([^\s/@:"\\%#?\x00-\x1f\x7f]+(:[^\s/@"\\%#?\x00-\x1f\x7f]*)?@)?(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9][A-Za-z0-9.-]{0,252}):(\d{1,5})\/?$/;
export function proxyProblem(url) {
  const u = (url || "").trim();
  if (!u) return "";
  const m = PROXY.exec(u);
  if (!m) return "Write the proxy as http://proxy.example:3128";
  const port = Number(m[4]);
  return port >= 1 && port <= 65535 ? "" : "The port must be 1 to 65535";
}

// One line about an update run, for the history list
export function historyLine(h) {
  const what = h.mode === "fallback" ? `Back to ${h.to}` : `${h.from ? `${h.from} to ` : "To "}${h.to}`;
  return `${what}: ${h.result === "ok" ? "done" : "did not finish"}`;
}

// The order of two release names, the same as the server's (l6g_update.vkey): the numbers first (2.0 = 2.0.0), then a
// pre-release (2.0~rc1) before its release, and a build (2.0+1) after it (Codex part 3, E23).
export function vkey(v) {
  const m = /^(\d+(?:\.\d+)*)(.*)$/.exec(String(v || "").trim());
  if (!m) return { core: [], rank: 1, rest: [] };
  const core = m[1].split(".").map(Number);
  while (core.length < 4) core.push(0);
  const tail = m[2];
  const rank = !tail ? 1 : "~-".includes(tail[0]) && /[A-Za-z]/.test(tail) ? 0 : 2;
  const rest = (tail.match(/\d+|[A-Za-z]+/g) || []).map((t) => (/^\d+$/.test(t) ? [0, Number(t), ""] : [1, 0, t.toLowerCase()]));
  return { core, rank, rest };
}
function cmp(a, b) {
  for (let i = 0; i < Math.max(a.length, b.length); i++) {
    const x = a[i], y = b[i];
    if (x === undefined) return -1;
    if (y === undefined) return 1;
    if (Array.isArray(x)) { const c = cmp(x, y); if (c) return c; } else if (x !== y) return x > y ? 1 : -1;
  }
  return 0;
}
export function newer(a, b) {
  const x = vkey(a), y = vkey(b);
  return (cmp(x.core, y.core) || x.rank - y.rank || cmp(x.rest, y.rest)) > 0;
}
