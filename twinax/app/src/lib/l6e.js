// Lane L6e: the pure parts of "Save as image", "Shrink" and "Disk files" (paths inside a disk, text in and out of base64,
// the job line the popups show). No DOM here: tested with node:test.

export const EDIT_MAX = 512 * 1024;                 // the server's limit for one file read or written (agent/l6e_disks.py)

export function joinPath(dir, name) {
  return (dir === "/" ? "" : dir.replace(/\/+$/, "")) + "/" + name;
}

export function parentOf(path) {
  const p = path.replace(/\/+$/, "");
  const i = p.lastIndexOf("/");
  return i <= 0 ? "/" : p.slice(0, i);
}

// "/etc/ssh" -> [{name: "/", path: "/"}, {name: "etc", path: "/etc"}, {name: "ssh", path: "/etc/ssh"}]
export function crumbs(path) {
  const out = [{ name: "/", path: "/" }];
  let at = "";
  for (const part of path.split("/").filter(Boolean)) { at += "/" + part; out.push({ name: part, path: at }); }
  return out;
}

// A file name the server takes: no slash, no quote or backslash, no control characters, not "." or ".."
export function nameOk(name) {
  return typeof name === "string" && name.length > 0 && name.length <= 255 && !/[\/"\\\x00-\x1f]/.test(name) && name !== "." && name !== "..";
}

function toBinary(bytes) { let s = ""; for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000)); return s; }

export function bytesToB64(bytes) { return btoa(toBinary(bytes)); }

export function b64ToBytes(b64) { const s = atob(b64 || ""); const out = new Uint8Array(s.length); for (let i = 0; i < s.length; i++) out[i] = s.charCodeAt(i); return out; }

// A file is shown as text when it decodes as UTF-8 and holds no NUL; anything else is binary (download only).
export function decodeText(b64) {
  const bytes = b64ToBytes(b64);
  if (bytes.includes(0)) return { binary: true, size: bytes.length, bytes };
  // `bom`: the file began with UTF-8's byte-order mark; the decoder takes it off, and Save puts it back (Codex part 3, C18)
  const bom = bytes[0] === 0xef && bytes[1] === 0xbb && bytes[2] === 0xbf;
  let text;
  try { text = new TextDecoder("utf-8", { fatal: true }).decode(bytes); }
  catch (e) { return { binary: true, size: bytes.length, bytes }; }
  // `crlf`: every line ends in CR LF (a Windows file); the editor's text box keeps LF only, and Save puts the CRs back
  // (audit 12-13, C2-07: a CR LF file was saved with LF). A file that mixes both is saved with LF.
  const crlf = text.includes("\r\n") && !/(^|[^\r])\n/.test(text);
  return { binary: false, size: bytes.length, text, bytes, bom, crlf };
}

export const encodeText = (text, bom = false, crlf = false) =>
  bytesToB64(new Uint8Array([...(bom ? [0xef, 0xbb, 0xbf] : []),
    ...new TextEncoder().encode(crlf ? text.replace(/\r\n/g, "\n").replace(/\n/g, "\r\n") : text)]));

export function fmtBytes(n) {
  if (n == null) return "";
  if (n >= 1073741824) return `${(n / 1073741824).toFixed(1)} GB`;
  if (n >= 1048576) return `${(n / 1048576).toFixed(1)} MB`;
  if (n >= 1024) return `${Math.round(n / 1024)} KB`;
  return `${n} B`;
}

// The new image's full name, as the server forms it: <device type>-<the name typed>
export const imageName = (template, version) => `${template}-${(version || "").trim()}`;
export const versionOk = (v) => /^[A-Za-z0-9][A-Za-z0-9._+-]*$/.test((v || "").trim()) && (v || "").trim().length <= 100;

// One line for a job's state as GET /l6e/jobs gives it: {running, step, last: {ok, message}}
export function jobLine(st) {
  if (!st) return { state: "idle", text: "" };
  if (st.running) {
    const m = /(\d+)\s*%/.exec(st.step || "");
    return { state: "running", text: st.step || "Starting", pct: m ? Number(m[1]) : null };
  }
  if (st.last) return { state: st.last.ok ? "done" : "failed", text: st.last.message || "" };
  return { state: "idle", text: "" };
}

// The key a device's job is followed under: device 7 of one lab is never device 7 of another (C2-N3)
export const nodeJobKey = (labPath, nodeId) => `node:${labPath}:${nodeId}`;

// What a shrink says on the image's own row while its popup is closed ("" = nothing): its progress, its end, its failure (C1-N4)
export function shrinkSaid(line) {
  if (!line || line.state === "idle") return "";
  if (line.state === "failed") return `Shrink failed: ${line.text}`;
  if (line.state === "done") return line.text || "Shrunk";
  return `Shrinking${line.pct == null ? "" : ` ${line.pct} %`}`;
}

// Jobs that outlive their popup (audit C2-11): followed here, one per device or image, until they end. A closed popup
// loses nothing: the end is said in the app's status line (onJobEnd, set by App.svelte), and the popup opened again shows
// the job where it is (jobOf + watch). ask(key) reads the job (/l6e/jobs).
const jobs = new Map();                 // "node:<lab>:<id>" | "image:<name>" -> { key, job, seen }
let tell = () => {};
export const onJobEnd = (fn) => { tell = fn; };
export const jobOf = (id) => jobs.get(id) || null;
export function follow(id, key, what, ask, every = 1000) {
  const f = { key, job: { running: true, step: "Starting" }, seen: new Set() };
  jobs.set(id, f);
  let misses = 0;
  const poll = async () => {
    try { f.job = await ask(key); misses = 0; } catch (e) { if (++misses >= 60) f.job = { running: false, last: { ok: false, message: `its progress could not be read (${e.message})` } }; }
    if (f.job && !f.job.running && !f.job.last) f.job = { running: false, last: { ok: false, message: "The server restarted before it was done. Start it again." } };   // its list of jobs began anew
    for (const fn of f.seen) fn(f.job);
    if (f.job?.running) { setTimeout(poll, every); return; }
    if (jobs.get(id) === f) jobs.delete(id);
    const l = f.job?.last;
    if (l) tell(l.ok ? l.message || `${what}: done` : `${what} failed: ${l.message}`, !l.ok);
  };
  poll();
  return f;
}
// fn(job) at once and at every look; returns the call that stops it (a popup that closes)
export function watch(id, fn) {
  const f = jobs.get(id);
  if (!f) return () => {};
  f.seen.add(fn); fn(f.job);
  return () => f.seen.delete(fn);
}

// Entries of a folder for the list: folders first (the server sorts), each with its full path inside the disk
export const rows = (dir, entries) => (entries || []).map((e) => ({ ...e, path: joinPath(dir, e.name) }));

// A filesystem of a device's disk in words (row 46): "Part 1, Linux files (ext4)"; its place in the list tells two apart.
const FS_WORDS = [[/^(ext\d|xfs|btrfs|f2fs|jfs|reiserfs)/i, "Linux files"], [/^(ntfs|refs)/i, "Windows files"], [/^(v?fat|msdos|exfat)/i, "Startup files"], [/^(ufs|zfs|ffs)/i, "BSD files"], [/^(iso9660|udf)/i, "CD files"]];
export const fsWord = (f, list = []) => `Part ${list.findIndex((x) => x.fs === f.fs) + 1}, ${(FS_WORDS.find(([re]) => re.test(f.type || "")) || [0, "Files"])[1]}${f.type ? ` (${f.type})` : ""}`;
