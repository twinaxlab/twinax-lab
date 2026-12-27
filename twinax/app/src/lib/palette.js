// The palette (engine step 7), one reading shared by the device panel and the Add device popup. What is shown changes
// only when a list opens (the newest reading made in the background) or when a type's image arrives (only its tile):
// tiles never move under the hand, and nothing waits for the server.
import { get } from "./api.js";
import { paletteAtOpen, markInstalled } from "./catalog.js";

let shown = null, next = null;
const subs = new Set();
const tell = () => { for (const f of subs) f(shown); };

export const paletteShown = () => shown;
export function onPalette(fn) { subs.add(fn); fn(shown); return () => subs.delete(fn); }
// a type or an image the shown list lacks: shown now, not at the opening after the next (Duet C-202)
const typesOf = (p) => (p?.groups || []).flatMap((g) => g.types || []);
function brings(now, was) {
  const had = new Map(typesOf(was).map((t) => [t.id, t.installed]));
  return typesOf(now).some((t) => !had.has(t.id) || (t.installed && had.get(t.id) === false));
}
// read in the background; the first reading is shown at once (nothing was shown yet)
export async function readPalette(read = get) {
  try { next = await read("/v1/palette"); } catch (e) { /* keep what is shown; the template list stays the fallback */ }
  if (next && (!shown || brings(next, shown))) { shown = next; tell(); }
  return shown;
}
// a list opens: show the newest reading, then read again for the next opening
export function openPalette(read = get) {
  const was = shown;
  shown = paletteAtOpen(shown, next);
  if (shown !== was) tell();
  readPalette(read);
  return shown;
}
// a type's image arrived: its tile can be added now; the order waits for the next opening
export function installed(id, read = get) {
  shown = markInstalled(shown, id); next = next && markInstalled(next, id); tell();
  readPalette(read);
}
// tests only
export function _reset() { shown = null; next = null; subs.clear(); }
