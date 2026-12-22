// What the Home page shows, worked out from one deep overview of every lab (labs.py overview(deep): labs, every
// folder as `tree`, the Trash's size as `trash`). One request per refresh fills the list, the folder view, the search,
// the Running view and every count; moving between folders asks the server nothing (F38: one timer, no double fetch).
import { TRASH } from "./api.js";
export const ALL = `/labs/overview?folder=/&deep=1`;
export const TRASH_LIST = `/labs/overview?folder=${TRASH}`;
export const STATUS = "/status";

export const dirOf = (p) => p.slice(0, p.lastIndexOf("/")) || "/";
const base = (p) => p.slice(p.lastIndexOf("/") + 1);
const byName = (a, b) => a.name.toLowerCase().localeCompare(b.name.toLowerCase());

// The requests of one refresh: never the same address twice, the status only while its pane is shown.
export function requests({ view, status }) {
  return [ALL, ...(view === "trash" ? [TRASH_LIST] : []), ...(status ? [STATUS] : [])];
}

// { folders, labs } for the current view. `all` is the deep answer (null until it comes), `trash` the Trash listing.
export function viewOf(all, { view = "folder", folder = "/", q = "", recent = [], trash = null } = {}) {
  const s = q.trim().toLowerCase();
  const find = (labs) => (s ? labs.filter((l) => l.name.toLowerCase().includes(s)) : labs);
  if (view === "trash") return { folders: [], labs: find(trash?.labs || []) };
  if (!all) return { folders: [], labs: [] };
  if (view === "running") return { folders: [], labs: find(all.labs.filter((l) => l.running)) };
  if (view === "recent") return { folders: [], labs: find(recent.map((p) => all.labs.find((l) => l.path === p)).filter(Boolean)) };
  if (s) return { folders: [], labs: find(all.labs) };                       // search looks in every folder (F60)
  const folders = (all.tree || []).filter((p) => dirOf(p) === folder).map((path) => ({ name: base(path), path })).sort(byName);
  return { folders, labs: all.labs.filter((l) => dirOf(l.path) === folder) };
}

// How many labs a folder holds, at any depth.
export const within = (all, folder) => (all?.labs || []).filter((l) => l.path.startsWith(`${folder}/`)).length;

// The counts beside the view buttons; null until the first answer, so a count is never a made-up zero (F74).
export function totalsOf(all, recent = []) {
  if (!all) return null;
  return { labs: all.labs.length, running: all.labs.reduce((a, l) => a + (l.running || 0), 0), runningLabs: all.labs.filter((l) => l.running).length,
           trash: all.trash ?? 0, recent: recent.filter((p) => all.labs.some((l) => l.path === p)).length };
}

// What this browser remembers by a lab's address (recent labs, boot times, read consoles) from when labs ended in ".unl"
// goes on under the lab's address now. Run at every load: nothing is left to do after the first.
export function adoptOld(store) {
  for (const k of Object.keys(store)) {
    if (/^twinax\.(boots|seen)\..*\.unl$/.test(k)) {
      const to = k.replace(/\.unl$/, ".yaml");
      if (store.getItem(to) == null) store.setItem(to, store.getItem(k));
      store.removeItem(k);
    } else if (k.startsWith("twinax.recent.")) {
      const v = store.getItem(k), now = v.replace(/\.unl"/g, '.yaml"');
      if (now !== v) store.setItem(k, now);
    }
  }
}

// A folder in words: the top one is "Labs", the page's own name.
export const folderName = (p) => (p === "/" ? "Labs" : p.slice(1));
// A lab in words (row 20): its name, never its place on the server ("/Shared/core.unl" is "core").
export const labTitle = (p) => String(p || "").split("/").pop().replace(/\.yaml$/, "");
// Where Restore puts a trashed lab back, in words: its old folder, or the top one when it was not recorded.
export const restoreTo = (l) => folderName(l.from ? dirOf(l.from) : "/");
