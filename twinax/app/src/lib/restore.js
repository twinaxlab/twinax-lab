// Follow a restore to its end, from the sign-in popup (recheck 5). Its last act restarts the service 2 s later, so an
// unreachable server is part of a restore that worked, and reloading before it is back would show the browser's error page.
const DOWN = new Set([0, 502, 503, 504]);
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

export async function followRestore(get, { sleep = wait, now = () => Date.now(), downMs = 120000 } = {}) {
  let since = null, restarted = false, done = false;
  for (;;) {
    await sleep(done ? 8000 : 2000);               // the restart comes 2 s after the end and may take 5 s to save first
    let d;
    try { d = await get("/manage/backups"); since = null; } catch (e) {
      if (e.code === 401) return;                  // the backup's own account replaced this one: sign in again
      if (!DOWN.has(e.code)) throw e;
      restarted = true; since ??= now();
      if (now() - since > downMs) throw e;
      continue;
    }
    if (d.job) continue;
    if (d.ok !== true) throw new Error(d.message || "The server restarted before the restore finished.");
    if (restarted || done) return;
    done = true;                                   // finished; once more after the restart it armed
  }
}

// What the popup offers: the newest backup of another server, or the result of the one just restored (its accounts did
// not replace this one, so the popup is back), or with the offer why the last restore did not work.
export function restoreOffer(d) {
  const list = (d?.backups || []).filter((b) => b.reason !== "before-restore").sort((a, b) => b.created - a.created);
  const done = d?.ok === true ? list.find((b) => (d.message || "").startsWith(`restore: restored ${b.name}`)) : null;
  if (d?.ok === false && (d.message || "").startsWith("restore")) return { backup: list[0] || null, said: d.message.replace(/^restore: t/, "T").replace(/^r/, "R") };
  return done ? { backup: null, said: "R" + d.message.slice("restore: r".length) } : { backup: list[0] || null, said: "" };
}
