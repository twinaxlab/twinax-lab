// The wait between two pasted lines, paced by the device: over once it has answered the last line (heard() moved past the
// send) and been quiet `quiet` ms, or after `silent` ms with no answer at all (a line it does not echo), never past `most`.
// A fixed 25 ms gap lost 3 of 30 lines on VPCS (live 12-19): lines that came while it printed its prompt were dropped whole.
export function answered(heard, { quiet = 20, silent = 300, most = 1500, now = () => performance.now(), later = setTimeout } = {}) {
  return () => new Promise((r) => {
    const sent = now();
    const tick = () => { const t = now(), h = heard(); if ((h > sent ? t - h >= quiet : t - sent >= silent) || t - sent >= most) r(); else later(tick, 5); };
    later(tick, 5);
  });
}

// A paste of several lines goes to the device one line at a time: an old console port loses characters when a whole config
// arrives at once (row 94). One key, or a paste the shell itself brackets, goes as it is. What is typed meanwhile keeps its place.
export function feeder(send, wait = (ms) => new Promise((r) => setTimeout(r, ms)), gap = 25) {
  const queue = [];
  let busy = false, turn = 0, typed = 0, queued = 0;
  const feed = async (d) => {
    if (busy && (d === "\x03" || d === "\x1a")) { feed.end(); send(d); return; }      // Ctrl+C, Ctrl+Z: the lines still to come are dropped
    const lines = d.length > 1 && !d.startsWith("\x1b") ? d.match(/[^\r]*\r|[^\r]+$/g) : [d];
    if (!busy && lines.length === 1) { send(d); return; }
    queue.push(...lines);
    if (lines.length > 1) { if (!queued) typed = 0; queued += lines.length; }
    if (busy) return;
    busy = true;
    const mine = turn;
    while (queue.length && mine === turn) { send(queue.shift()); typed++; if (queue.length) await wait(gap); }
    if (mine === turn) { busy = false; queued = 0; }
  };
  // The line was lost: what is left is never typed after it came back, the lines of the gap missing (Duet C-503).
  // -> [lines typed, lines pasted] of the paste it cut, else null
  feed.end = () => {
    const cut = busy && queue.length && queued ? [typed, Math.max(queued, typed + queue.length)] : null;
    queue.length = 0; busy = false; queued = 0; turn++;
    return cut;
  };
  return feed;
}
