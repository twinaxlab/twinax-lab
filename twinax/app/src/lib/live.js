// The twinax live channel from the browser: one WebSocket per open lab. Keeps the lab state current, sends edits
// (drawn at once when they are optimistic), reconnects with its last version, and queues edits while offline.
import { applyEvent, initState, OPTIMISTIC } from "./model.js";
import { get } from "./api.js";

let seq = 0;

export function connect(labPath, handlers = {}, deps = {}) {
  const WS = deps.WebSocketImpl || globalThis.WebSocket;
  const loc = deps.location || globalThis.location;
  const backoff = deps.backoff || ((n) => Math.min(10000, 1000 * 2 ** Math.min(n, 4)));
  const fetchSnapshot = deps.fetchSnapshot || (() => get("/lab/live?lab=" + encodeURIComponent(labPath)));
  const clock = deps.now || Date.now, PING = 10000, SILENT = 8000, BUSY = 30000;
  let state = null, ws = null, closed = false, fails = 0, queue = [], pingTimer = null, stale = false, boot = null;
  let who = handlers.me || null, greeted = false;     // whose edits these are; the server said it is that account which is signed in
  let heard = 0, asked = 0;               // when the server last said something; when a ping with no answer yet left (0: none)
  let missed = false, misses = 0;         // a fetch of the whole lab failed: made again by itself, said once
  let asking = 0, since = null;           // the newest fetch of the whole lab; the events that came while it was under way
  let lastSel = "[]";                     // what this user selected, as last told
  const unanswered = new Set();           // the edits sent on this connection whose answer has not come

  const emit = () => state && handlers.onState?.(state);
  const put = (m) => { if (state) { state = applyEvent(state, m); emit(); } };
  const deliver = (m) => { unanswered.add(m.cid); ws.send(JSON.stringify(m)); };
  const lost = (cids) => { if (cids.length) handlers.onLost?.(cids); };      // no answer will ever come for these

  function open() {
    if (closed) return;
    const v = state ? state.v : -1;
    const url = `${loc.protocol === "https:" ? "wss:" : "ws:"}//${loc.host}/api/twinax/ws?lab=${encodeURIComponent(labPath)}&v=${v}` + (boot && state ? `&run=${encodeURIComponent(boot)}` : "");
    ws = new WS(url);
    heard = clock(); asked = 0;
    ws.onopen = () => { heard = clock(); };
    const greet = (me) => {
      // signed in as somebody else in another tab: what waits is never sent under that name (Duet V-49)
      if (who && me && me !== who) { cut(); handlers.onOther?.(me); return; }
      who = me || who; fails = 0; greeted = true;
      handlers.onConnection?.(true);
      for (const m of queue.splice(0)) deliver(m);
      if (lastSel !== "[]") ws.send(JSON.stringify({ type: "select", sel: JSON.parse(lastSel) }));     // to the others this page is a new one (Duet C-116)
      if (stale || missed) { stale = false; resync(); }                // an edit was lost: the server may or may not have taken it
    };
    ws.onmessage = (e) => {
      heard = clock(); asked = 0;
      let m;
      try { m = JSON.parse(e.data); } catch { return; }
      if (m.type === "ack" || m.type === "error") unanswered.delete(m.cid);
      if (m.type === "hello") {
        greet(m.me);
        if (!greeted) return;
        if (m.boot && boot && m.boot !== boot) { since = null; resync(); }       // the lab's count started again (a restart, or the lab left memory): ours is not its
        if (m.boot) boot = m.boot;
        handlers.onHello?.(m);
      }
      else if (m.type === "snapshot") { asking++; since = null; missed = false; misses = 0; state = state ? applyEvent(state, m) : initState(m); emit(); }
      else if (m.type === "reload") { if (state) state = { ...state, v: m.v }; resync(); }
      else if (m.type === "gone") { api.close(); handlers.onGone?.(); }          // renamed, moved or in the Trash: nothing to come back to
      else if (m.type === "presence") handlers.onPresence?.(m.users);
      else if (m.type === "select") handlers.onRemoteSelect?.(m);
      else if (m.type === "drag") handlers.onRemoteDrag?.(m);
      else if (m.type === "error") { put(m); handlers.onError?.(m); }
      else if (m.type === "event") { since?.push(m); put(m); handlers.onEvent?.(m); }
      else if (m.type === "ack") { put(m); handlers.onAck?.(m); }
    };
    ws.onclose = down;
  }

  function down() {
    ws = null; greeted = false;
    const gone = [...unanswered];
    unanswered.clear();
    if (gone.length && state && !closed) { state = applyEvent(state, { type: "lost", cids: gone }); stale = true; emit(); }   // not drawn for good
    handlers.onConnection?.(false);
    lost(gone);
    if (!closed) setTimeout(open, backoff(fails++));
  }

  // Wi-Fi lost, the server's cable pulled: the browser keeps such a channel "open" for minutes, and the page said Saved
  // (row 71). Given up here, without its closing handshake, which would wait for the same dead line.
  function cut() {
    if (!ws) return;
    const dead = ws;
    dead.onopen = dead.onmessage = dead.onclose = null;
    dead.close();
    down();
  }
  function listen() {
    if (!ws) return;
    const now = clock();
    if (ws.readyState !== 1) { if (now - heard > BUSY) cut(); return; }        // an opening that never ends
    // the server answers nothing while it works on an edit, and the first snapshot of a big lab takes its time: longer
    if (asked) { if (now - asked > (unanswered.size || !state ? BUSY : SILENT)) cut(); }
    else if (now - heard >= PING) { asked = now; ws.send('{"type":"ping"}'); }
  }

  // The whole lab again. What the channel said while it was on its way is newer than it: applied on top, never lost (final
  // audit: a device added by someone else, a move or "running" vanished). Only the newest of several fetches lands.
  async function resync() {
    const mine = ++asking;
    since ||= []; missed = false;
    try {
      const snap = await fetchSnapshot();
      if (mine !== asking || closed) return;
      const newer = since.filter((m) => m.v > snap.version);
      since = null; misses = 0;
      state = state ? applyEvent(state, { type: "snapshot", ...snap }) : initState(snap);
      for (const m of newer) state = applyEvent(state, m);
      emit();
    } catch (e) {
      if (mine !== asking || closed) return;
      since = null; missed = true;                           // asked again soon, or when the channel opens next
      if (!misses++) handlers.onError?.({ code: e.code || 0, message: e.message });
      if (e.code !== 403 && e.code !== 404) setTimeout(() => { if (missed && !closed && ws?.readyState === 1) resync(); }, backoff(misses)).unref?.();
    }
  }

  function send(op) {
    const cid = `c${Date.now().toString(36)}${(seq++).toString(36)}`;
    if (state && OPTIMISTIC.has(op.op)) put({ type: "local", cid, op });
    else if (state) state = applyEvent(state, { type: "local", cid, op });
    const m = { type: "op", op, cid };
    if (greeted && ws.readyState === 1) deliver(m); else queue.push(m);
    return cid;
  }

  pingTimer = setInterval(listen, deps.beat || 1000);
  const page = deps.page || globalThis;
  page.addEventListener?.("offline", cut);
  pingTimer.unref?.();
  open();
  let selTimer = null;
  function select(sel) {                           // tell the others what this user selected (at most 10 times a second)
    const j = JSON.stringify(sel);
    if (j === lastSel) return;
    lastSel = j;
    clearTimeout(selTimer);
    selTimer = setTimeout(() => { if (ws && ws.readyState === 1) ws.send(JSON.stringify({ type: "select", sel })); }, 100);
  }

  // where the items are while this user drags them: drawn by the others, never applied (the drop sends the move op)
  function drag(items) { if (ws && ws.readyState === 1) ws.send(JSON.stringify({ type: "drag", items })); }

  const api = {
    send,
    select,
    drag,
    get state() { return state; },
    get unsent() { return queue.length + unanswered.size; },     // edits the server has not taken yet
    close() { closed = true; clearInterval(pingTimer); page.removeEventListener?.("offline", cut); lost(queue.splice(0).map((m) => m.cid)); ws?.close(); },
  };
  return api;
}
