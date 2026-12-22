// Which parts of a lab's page are open and how big, remembered per user in this browser. Storage can be blocked or cleared:
// every read and write is guarded and falls back to the defaults.
import { normScale } from "./theme.js";
// side: the panel beside the drawing, closed when a lab opens (a device picked or a console opens it); sheetWidth 0 = its usual width, 420 px, the same for every tab (owner 12-20: the console's 80 columns were "too wide for nothing"; their saved sideWidth is not read); split: two consoles, one under the other; status: the line under the drawing
export const DEFAULT = Object.freeze({ palette: false, side: false, sideTab: "console", sheetWidth: 0, split: false, status: true, pinned: false });
export const SIDE_MIN = 420;                            // neither the side nor the drawing is ever narrower
const TABS = ["console", "details", "captures", "log"];

export function load(user, storage = globalThis.localStorage) {
  let raw = null;
  try { raw = JSON.parse(storage.getItem(`twinax.layout.${user}`) || "null"); } catch (e) { raw = null; }
  if (!raw || typeof raw !== "object") return { ...DEFAULT };
  const width = (v) => (Number(v) > 0 ? Math.min(2400, Math.max(SIDE_MIN, Math.round(Number(v)))) : 0);
  return {
    ...DEFAULT,
    ...Object.fromEntries(["split", "status", "pinned"].filter((k) => typeof raw[k] === "boolean").map((k) => [k, raw[k]])),
    sheetWidth: width(raw.sheetWidth),
    sideTab: TABS.includes(raw.sideTab) ? raw.sideTab : DEFAULT.sideTab,
    palette: raw.pinned === true,                   // the device list, pinned open
    scale: normScale(raw.scale),                    // Display size (F54): 90, 100 or 115, anything else 100
  };
}

export function save(user, layout, storage = globalThis.localStorage) {
  try { storage.setItem(`twinax.layout.${user}`, JSON.stringify(layout)); } catch (e) { /* blocked: keep it for this page only */ }
}

// What else is remembered beside the layout: how the drawing looks and the theme. The device pictures chosen before the new
// drawing (look 2, 2026-12-19) are put back to the line symbols once; a choice made since is kept.
export const LOOK = 2;
export function loadExtra(user, storage = globalThis.localStorage) {
  let raw = null;
  try { raw = JSON.parse(storage.getItem(`twinax.layout.${user}`) || "{}"); } catch (e) { raw = null; }
  if (!raw || typeof raw !== "object") return { look: LOOK };
  const keep = ["grid", "snap", "labels", "badges", "theme", "accent", "fx", ...(raw.look >= LOOK ? ["symbols"] : [])];
  return { ...Object.fromEntries(keep.filter((k) => k in raw).map((k) => [k, raw[k]])), look: LOOK };
}
