// Unsaved work in an editor popup (F72): every way out (Escape, a click outside, the close button, another diagram,
// Cancel) asks one question, Save, Discard or Keep editing, and only when something changed.

// ask() -> "save" | "discard" | "keep"; save() -> true once the server confirmed (a failed save keeps the popup open
// and the work marked unsaved); discard() drops the changes. Returns whether the popup may close.
export function leaveGuard({ dirty, ask, save, discard }) {
  return once(async () => {
    if (!dirty()) return true;                       // nothing changed: closes at once, no question
    const c = await ask();
    if (c === "save") return (await save()) === true;
    if (c === "discard") { discard(); return true; }
    return false;                                    // Keep editing, Escape on the question, an outside click on it
  });
}

// One question at a time: a second Escape or outside click while it is shown waits for the same answer.
export function once(fn) {
  let p = null;
  return () => (p ||= Promise.resolve().then(fn).finally(() => { p = null; }));
}

// The unsaved diagram is kept in this browser tab while it is edited, so an ended session (sign-in again), a reload or
// a closed popup that lost it can offer it back. One draft at a time, per lab and diagram.
export const DRAFT_KEY = "twinax.topodraft";
export function keepDraft(store, d) { try { store.setItem(DRAFT_KEY, JSON.stringify({ ...d, at: d.at ?? Date.now() })); } catch (e) { /* full or blocked: the browser's leave warning still asks */ } }
export function readDraft(store, lab, ids) {
  try {
    const d = JSON.parse(store.getItem(DRAFT_KEY) || "null");
    return d && d.lab === lab && ids.includes(d.id) && Array.isArray(d.areas) && Array.isArray(d.lines) ? d : null;
  } catch (e) { return null; }
}
export function dropDraft(store) { try { store.removeItem(DRAFT_KEY); } catch (e) { /* nothing kept */ } }
