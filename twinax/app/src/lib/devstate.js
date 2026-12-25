// One device's state for the screen (F16): the canvas badge, the inspector chip and the lab table all read it from here,
// so a device can never look "failed" in one place and "stopped" in another.
// s = { states, busy, running, booting, failed, failWhy, unavailable } as the app holds them (lib/model.js).
// -> { name: starting | unavailable | booting | running | failed | stopped, reason }
export const LABEL = { starting: "Starting", unavailable: "Unavailable", booting: "Booting", running: "Running", failed: "Failed to start", stopped: "Stopped" };
export const TONE = { starting: "warn", booting: "warn", running: "ok", failed: "bad", unavailable: "neutral", stopped: "neutral" };

const has = (set, n) => !!set && (typeof set.has === "function" ? set.has(n) : false);

export function deviceState(s, id) {
  const n = Number(id), st = s?.states?.[n] || s?.states?.[String(n)], name = st?.name;
  const reason = s?.unavailable?.[n] || s?.failWhy?.[n] || st?.reason || "";
  if (has(s?.busy, n) || name === "queued") return { name: "starting", reason: "" };
  if (name === "unreachable" || s?.unavailable?.[n]) return { name: "unavailable", reason };
  if (name ? name === "started" || name === "ready" : has(s?.running, n))
    return { name: name !== "ready" && has(s?.booting, n) ? "booting" : "running", reason: "" };
  // a failed start or a device that died on its own: kept by the engine until the next start, stop, wipe or delete
  if (has(s?.failed, n) || (name === "stopped" && st?.reason)) return { name: imageMissing(reason) ? "stopped" : "failed", reason };     // no image here: it stays off, nothing broke (owner, 12-20)
  return { name: "stopped", reason: "" };
}

// The engine's reason in one sentence a person can act on; the raw text stays behind "Details". Never empty.
const NO_IMAGE = /could not open .*no such file|image .*(missing|not found)|missing image|cannot find .*image|has no disk files/i;
// The server's own sentences for an image that is not here (live.py without_image, ctrimage.py, clusterspec.py). Only these keep a device "stopped":
// "no such file" is also what a container whose command is wrong prints, and that start did fail.
const ABSENT = /\bimage .+? (?:(?:is missing on|is not on) (?:this server|the master)\b|is not in twinax's image store|has no disk files)/i;
export const imageMissing = (reason) => ABSENT.test(String(reason || ""));
const gb = (v) => (v < 1 ? `${Math.round(v * 1024)} MB` : `${+v.toFixed(1)} GB`);
const inGb = (n, u) => Number(n) / (u.toUpperCase() === "M" ? 1024 : 1);
// "needs 4.0 GB; free now: hp 2.9 GB, mac 1.0 GB" -> the two numbers a person compares (row 75)
function memorySaid(m, r) {
  const need = /needs? ([\d.]+) ?([GM])B/i.exec(r), free = [...(r.split(/free now:/i)[1] || "").split(";")[0].matchAll(/([\d.]+) ?([GM])B/gi)];
  const one = /([\d.]+) ?([GM])B free/i.exec(r), left = free.length ? Math.max(...free.map((f) => inGb(f[1], f[2]))) : one ? inGb(one[1], one[2]) : null;
  if (!need || left == null) return "There is not enough free memory for it.";
  return `It needs ${gb(inGb(need[1], need[2]))} of memory; ${free.length > 1 ? "no machine has more than " : ""}${gb(left)} ${free.length > 1 ? "free" : "is free"} for labs.`;
}
const ROOM = /needs? [\d.]+ ?[GM]i?B|not enough (free )?memory|out of memory|\boom\b/i;
const DISK = /disk space|no space left/i;               // its "needs N MB" is not memory
// The machine's memory did not reach for it (an account's own limit is not that, nor a full disk)
export const noRoom = (reason) => ROOM.test(String(reason || "")) && !/(RAM|CPU) quota/i.test(String(reason)) && !DISK.test(String(reason));
const HELD = /is held by (.+?), a running device of (?:lab (.+?)|another lab): /i;
// The lab (its path without ".yaml") whose running device keeps this one from starting; "" when none is named.
export const heldBy = (reason) => HELD.exec(String(reason || ""))?.[2] || "";
const SAY = [
  [ABSENT, "Its image is missing on this machine.", "image missing"],
  // one person's two labs with the same device number on one machine (row 76)
  // (a device the server knows only by its number, "node 3", is "A device": never "node" on screen)
  [HELD, (m) => `${/^node \d+$/i.test(m[1]) ? "A device" : m[1]} in ${m[2] ? `lab ${m[2]}` : "another lab"} holds its console. Stop that device first.`, "console in use"],
  [/console port \d+ is in use|address already in use|port .* in use/i, "Its console port is in use by another program on this machine.", "console in use"],
  // an account's limit, not the machine's memory (Duet C:13): before the memory rule, whose "needs N MB" it also holds
  [/RAM quota/i, "It would pass your account's memory limit; stop another device or ask an admin to raise it.", "over your memory limit"],
  [/CPU quota/i, "It would pass your account's processor limit; stop another device or ask an admin to raise it.", "over your processor limit"],
  [DISK, "There is not enough free disk space on the machine it runs on.", "disk full"],
  [ROOM, memorySaid, "not enough memory"],
  [NO_IMAGE, "Its image is missing on this machine.", "image missing"],
  [/licen[cs]e/i, "Its licence was not accepted.", "licence refused"],
  [/kvm|virtuali[sz]ation/i, "This machine cannot run virtual machines (no hardware virtualisation).", "no virtualisation here"],
  [/does not answer|went silent|unreachable/i, "The machine it runs on does not answer.", "machine not answering"],
  [/stopped on its own|crashed|exited|died/i, "It stopped on its own.", "stopped on its own"],
  [/shut down/i, "The server was shut down while it ran.", "server was shut down"],
];
export function failSentence(reason) {
  const r = String(reason || "");
  for (const [re, said] of SAY) { const m = re.exec(r); if (m) return typeof said === "function" ? said(m, r) : said; }
  return "It stopped while starting.";
}

// The word under a device's name on the drawing: "Failed: image missing"; a running or a stopped one needs none (its mark says it).
export function underName(st) {
  if (st.name === "stopped") return imageMissing(st.reason) ? "Image missing" : "";
  if (st.name === "running") return "";
  const hit = st.name === "failed" && SAY.find(([re]) => re.test(String(st.reason || "")));
  return hit ? `Failed: ${hit[2]}` : LABEL[st.name];
}

// What the pointer says over a device that does not run (row 4): never the engine's own text.
export const whyNot = (st) => (!st?.reason ? "" : st.name === "unavailable" ? "The machine it runs on does not answer." : failSentence(st.reason));

// Short form for one log line or notice: "PC3 failed to start: console port in use".
export function failShort(reason) {
  const s = failSentence(reason);
  return s.replace(/^(It|Its|A|The|There|This)(?= )/, (w) => w.toLowerCase()).replace(/\.$/, "");   // a device's name keeps its letters
}
