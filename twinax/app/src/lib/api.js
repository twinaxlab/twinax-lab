// Calls to the twinax lab service, the one request layer of the app (F25). Every call carries the session cookie (same
// origin); a 401 (or the compatible API's 412) means the session is gone, so the browser goes to the sign-in page. An error's message is a sentence a
// person can act on; the server's raw text, when it is technical, is kept in `details` (shown behind "Details").
export class ApiError extends Error {
  constructor(code, message, details = "") {
    super(message);
    this.code = code;
    this.details = details;
  }
}

export const BASE = "/api/twinax";

// Server text that a person can read as it is: short, no traces, paths, process ids or bare status codes.
const TECH = /Traceback|Errno|errno|Exception|\b[A-Z][a-zA-Z]+Error\b|NoneType|\.py\b|\/opt\/|\/var\/|\/usr\/|\/tmp\/|\bpid\b|stderr|^HTTP \d|[{}<>]|\bat line\b/;
// Sentences written for a program, not a person: "node: a number", "node, nodes or all is required", "Request not valid.",
// "Something went wrong on the server (error c9037fe6)", "Cannot find node in the selected lab." (row 4)
// (a word before ": " is a field only when a screen has it: "workstation: this machine has no tool ..." is a machine's own sentence, Duet C-306)
const JARGON = /\b(?:is|are) required\b|\bnot valid\b|\berror [0-9a-f]{6,}\b|\burlopen\b|\bqemu-img\b|\bCannot find node\b|\bjson\b/i;
const noAddress = (raw) => raw.replace(/\bhttps?:\/\/\S+/gi, "");      // what stands in a web address is no jargon: "https://…/list.json" (Duet C-308)
export const readable = (raw) => typeof raw === "string" && raw.trim().length > 0 && raw.length <= 240 && !TECH.test(noAddress(raw)) && !JARGON.test(noAddress(raw)) && !AT_FIELD.test(raw);
// The server's word for a thing, in the words a person reads; what stands between quotes is a name and stays as it is.
const WORD = [[/\bnodes\b/g, "devices"], [/\bNodes\b/g, "Devices"], [/\bnode\b/g, "device"], [/\bNode\b/g, "Device"], [/\binterfaces\b/g, "ports"], [/\binterface\b/g, "port"]];
export const worded = (t) => t.split(/("[^"]*"|“[^”]*”)/).map((p, i) => (i % 2 ? p : WORD.reduce((a, [re, w]) => a.replace(re, w), p))).join("");
// The fields the server names in a refusal, as the screens call them.
const FIELD = { node: "the device", nodes: "the devices", name: "the name", iface: "the port", network: "the switch or cloud", left: "the position", top: "the position", ram: "the memory", cpu: "the CPU count",
  ethernet: "the number of ports", image: "the image", path: "the folder", lab: "the lab", password: "the password", username: "the user name", delay_ms: "the delay", jitter_ms: "the jitter", loss_pct: "the loss", rate_kbit: "the bandwidth" };
const AT_FIELD = new RegExp(`^(?:${Object.keys(FIELD).join("|")}|id|ids|links|areas|points|items|attrs|kind|type|files|offset|size)(?:\\.\\w+)*:\\s`);
const fieldOf = (raw) => FIELD[(/^([a-z_]+)(?::|,| is required)/.exec(raw) || [])[1]] || "";
// One sentence per kind of failure, for when the server's own text is technical or missing.
export const SENTENCE = {
  0: "The server did not answer. Check the connection and try again.",
  400: "The server did not accept this: check the values.",
  401: "Your session ended. Sign in again.",
  403: "Your account cannot do this. Ask an administrator.",
  404: "This is no longer here. Someone may have deleted or moved it.",
  409: "This clashes with something happening right now. Try again in a moment.",
  413: "That is too large for the server to accept.",
  429: "Too many requests at once. Try again in a moment.",
  422: "The server did not accept this: check the values.",
  500: "The server could not do this. Try again; if it fails again, download a bug report in Settings, System.",
  other: "This did not work. Details shows what the server said.",
};
// The compatible API's sentences end in its number, "Lab already exists (60016).": a person reads the sentence without it,
// in twinax's own words where the API's are not (audit C1-08)
export const NO_CONFIG = "This device has no startup config to edit.";
const OWN = { 60016: "A lab with this name already exists in this folder.", 60058: NO_CONFIG };
export function plain(raw) {
  const m = /\s*\((1[2369]|\d{5})\)\.?$/.exec(raw);       // 12, 13, 16, 19: its four short numbers (eveapi/messages.py)
  return m ? OWN[m[1]] || raw.slice(0, m.index).replace(/\.?$/, ".") : raw;
}
// Sign-in's answer (Login.svelte, raw fetch): only the API's 90014 blames the name or password; no message is the
// server's fault, never the person's (audit C1-09)
export function signinSentence(message) {
  const m = typeof message === "string" ? message.trim() : "";
  if (/\(90014\)\.?$/.test(m)) return "Wrong user name or password.";
  if (/\(90022\)\.?$/.test(m)) return "Your account has no free work space on this server right now. Ask an administrator.";
  if (/\(90018\)\.?$/.test(m)) return "Your account is not open at this time. Ask an administrator.";
  return m ? plain(m) : "The server could not sign you in. Try again in a moment.";
}
export function humanize(code, raw) {
  // "name: letters, digits, ... only": the one rule of a field a person can act on, said as such (Duet C-205)
  const rule = typeof raw === "string" && raw.length <= 240 && /^name: (letters, |lower-case letters |put )(.+)$/.exec(raw.trim());
  if (rule) return { text: rule[1] === "put " ? `Put ${rule[2]}.` : `A name takes ${rule[1]}${rule[2]}.`, details: "" };
  if (code === 0 || code === 401) return { text: SENTENCE[code], details: typeof raw === "string" ? raw : "" };   // the browser's words mean nothing here
  if (readable(raw)) { const t = worded(plain(raw.trim())); return { text: t.replace(/^[a-z]+(?![\w.-])/, (w) => w[0].toUpperCase() + w.slice(1)), details: "" }; }   // "lab-two has no room": a name keeps its letters
  if (typeof raw === "string" && /\bCannot find node\b/i.test(raw)) return { text: "The device is no longer in the lab.", details: raw };
  const field = (code === 400 || code === 422) && typeof raw === "string" ? fieldOf(raw.trim()) : "";
  if (field) return { text: `The server did not accept this: check ${field}.`, details: raw };
  const text = SENTENCE[code] || (code >= 500 ? SENTENCE[500] : SENTENCE.other);
  return { text, details: typeof raw === "string" ? raw : "" };
}

// The few raw details the app keeps for its notices' "Details" (newest first, never sent anywhere)
export const lastDetails = [];
export function fail(code, raw) {
  const h = humanize(code, raw);
  if (h.details) { lastDetails.unshift({ text: h.text, details: h.details, at: Date.now() }); lastDetails.length = Math.min(lastDetails.length, 5); }
  return new ApiError(code, h.text, h.details);
}

// The lab this page shows. Every service call names it: the account's "open lab" is the one opened last in any tab, so a
// Restore or Reset here could reach the lab of another tab (12-10).
let pageLab = "";
export const setLab = (path) => { pageLab = path || ""; };
export const labUrl = (path) => BASE + path + (pageLab ? `${path.includes("?") ? "&" : "?"}lab=${encodeURIComponent(pageLab)}` : "");   // a picture or download link

// session.ended: asked when a call finds the session over; true = the page stays, something is being written in it (SignedOut.svelte)
// session.unsent: how many edits of the open lab still wait for the server (App.svelte)
// session.user: whose page this is; session.other: told when another account is signed in now (Duet V-49)
export const session = { ended: null, unsent: null, user: "", other: null };

// Any service URL (twinax's under BASE, or the lab API under /api/...): JSON in and out, FormData passed as it is.
export async function request(url, opts = {}) {
  const raw = typeof FormData !== "undefined" && opts.body instanceof FormData;
  const o = { credentials: "same-origin", ...opts, headers: { "X-Requested-With": "twinax", ...(pageLab ? { "X-Twinax-Lab": encodeURIComponent(pageLab) } : {}), ...(raw || opts.body === undefined ? {} : { "Content-Type": "application/json" }), ...(opts.headers || {}) } };
  let r;
  try {
    r = await fetch(url, o);
  } catch (e) {
    throw fail(0, e?.message || "");
  }
  let j = null;
  try { j = await r.json(); } catch (e) { /* empty or non-JSON body */ }
  if (r.status === 401 || r.status === 412) {           // the compatible API says a lost session with 412 (its 90001)
    if (!location.pathname.startsWith("/login") && !session.ended?.()) location.href = "/login?next=" + encodeURIComponent(location.pathname + location.search);
    throw fail(401, j?.message || "");
  }
  if (r.ok && r.status === 204) return null;              // "no content" is an answer
  // a success is only a readable envelope that says so: a 200 with no JSON or no status is never taken as done (audit 12-02)
  if (r.ok && (!j || typeof j !== "object" || !j.status)) throw fail(500, "the server's answer could not be read");
  if (!r.ok || j.status !== "success") throw fail(r.ok ? 500 : r.status, j?.message || "");
  return j.data;
}

function call(method, path, body, signal) {
  return request(BASE + path, { method, ...(body === undefined ? {} : { body: JSON.stringify(body) }), ...(signal ? { signal } : {}) });
}

export const get = (path, opts) => call("GET", path, undefined, opts?.signal);   // opts.signal: give up (lib/poll.js)
export const post = (path, body = {}) => call("POST", path, body);
export const put = (path, body = {}) => call("PUT", path, body);
export const del = (path) => call("DELETE", path);

// The first /status of a page load: uses the request index.html already started, else asks normally
// (the normal path also handles a lost session by going to the login page).
export async function firstStatus() {
  const p = window.__twinaxStatus;
  window.__twinaxStatus = null;
  const r = p ? await p : null;
  return r && r.ok && r.j?.status === "success" ? r.j.data : get("/status");
}

// Opening a lab goes through twinax: if the lab already runs in someone's pod you join that running copy (same devices,
// consoles, no second copy using RAM); otherwise it opens in your own pod. The result is shown once after the reload.
export async function openLab(path) {
  const r = await post("/lab/open", { lab: path });
  try { sessionStorage.setItem("twinax.opened", JSON.stringify(r)); } catch (e) { /* message only */ }
  return r;
}
export const closeLab = () => post("/lab/close", {});

// What to say when Sign out answered `status` (0: no answer), or null to go on to the sign-in page: a good answer and a
// session already gone (401, 412) end it; a refusal (403: another page's cookie) or a server error (a restart: 502) do not
export function signOutSays(status) {
  if (status === 403) return "You are still signed in: the server did not take this page for its own";
  if ((status >= 200 && status < 400) || status === 401 || status === 412) return null;
  return "Could not sign out. Try again in a moment.";
}

// The server's trash folder (labs.TRASH): an exact path, so a user folder with a similar name is never taken for it.
export const TRASH = "/Trash";
