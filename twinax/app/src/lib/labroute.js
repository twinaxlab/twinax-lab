// The open lab's address (F28): /lab/<its path without ".yaml">, each folder and the file name encoded, so a lab can be
// reloaded, bookmarked and sent as a link. A link from before labs were YAML (".unl") still opens its lab. "/" is Home.
// Anything that is not a clean lab path gives null (Home), never a guess.
export const PREFIX = "/lab";

// a lab's name in words: its path without the ending
export const bare = (path) => String(path || "").replace(/\.yaml$/, "");

export function labUrl(path) {
  if (!path) return "/";
  const b = bare(path);                                    // a lab called "x.unl" keeps its ending: "x.unl" alone is an old link
  return PREFIX + "/" + (/\.(unl|yaml)$/.test(b) ? String(path) : b).split("/").filter(Boolean).map(encodeURIComponent).join("/");
}

// Which screen an address is: by the whole path, so a lab called "login" keeps its own page (Duet C-110)
export const screenAt = (pathname) => ({ "/ds": "ds", "/console": "console", "/login": "login" }[String(pathname || "").replace(/\/+$/, "")] || "app");

export function labFromUrl(pathname) {
  const p = String(pathname || "");
  if (!p.startsWith(PREFIX + "/")) return null;
  let parts;
  try { parts = p.slice(PREFIX.length + 1).split("/").map(decodeURIComponent); } catch (e) { return null; }
  if (!parts.length || parts.some((x) => !x || x === "." || x === ".." || x.includes("/") || x.includes("\\"))) return null;
  const path = "/" + parts.join("/");
  return path.endsWith(".yaml") ? path : path.replace(/\.unl$/, "") + ".yaml";
}

// What the app does with the address it was loaded at, given the session's open lab (`open`) and the history entry's
// state: { lab } to show (null = Home), whether to open it first, whether to close the session's lab, and the address
// to show. `back` = this entry is Home, left when a lab was opened from it (the Back button returns here).
// A plain "/" (typed, bookmarked, a second tab) is the list of labs, as after sign-in; the session's lab is not closed
// then, since another tab may still show it.
export function route(pathname, open, back = false) {
  const want = labFromUrl(pathname);
  if (want) return { lab: want, openFirst: want !== open, close: false, address: labUrl(want) };
  return { lab: null, openFirst: false, close: !!open && back, address: "/" };
}

// The pages beside a lab (look work 2026-12-19): the part after "#", so an open lab keeps its address and its connection while
// one of them shows: /lab/x#images, or /#images with no lab open. No "#": the lab itself, or the list of labs.
export const PAGES = ["examples", "images", "machines", "people", "settings"];
export const pageOf = (hash) => { const [p, tab = ""] = String(hash || "").replace(/^#/, "").split("/"); return PAGES.includes(p) ? { page: p, tab: /^[a-z]*$/.test(tab) ? tab : "" } : { page: "", tab: "" }; };
export const pageUrl = (lab, page = "", tab = "") => labUrl(lab) + (PAGES.includes(page) ? `#${page}${tab ? `/${tab}` : ""}` : "");
