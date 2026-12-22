// Ops whose popup waits for the server's answer (Lab details: it closes when the change is taken, and keeps what was typed,
// with the server's words, when it is refused). One answer ends one wait; a dropped connection ends the waits of what it
// carried (C2-10, C1-N3, C2-N5: a popup must not stay on "Saving" for good).
export const DROPPED = "The connection dropped before the server answered. Save again to be sure.";

// A popup's Save: it closes once the server took the change, unless the popup is already gone (a late answer must not close
// the popup opened after it, C1-N3); a refusal or a dropped connection leaves it open with the reason. Returns the reason, or "".
export async function saveThenClose(send, op, alive, close) {
  try { await send(op); if (alive()) close(); return ""; } catch (e) { return e.message; }
}

export function waits() {
  const open = new Map();                       // cid -> { done, bad }
  return {
    wait: (cid) => new Promise((done, bad) => open.set(cid, { done, bad })),
    ack(m) { open.get(m.cid)?.done(m); open.delete(m.cid); },
    refused(m) { open.get(m.cid)?.bad(new Error(m.message || "The server refused the change")); open.delete(m.cid); },
    // true when some lost op had nobody waiting (a move on the canvas has no popup to tell)
    lost(cids) {
      const nobody = cids.some((cid) => !open.has(cid));
      for (const cid of cids) { open.get(cid)?.bad(new Error(DROPPED)); open.delete(cid); }
      return nobody;
    },
    has: (cid) => open.has(cid),
  };
}
