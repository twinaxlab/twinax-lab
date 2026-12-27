<script>
  import { onMount, tick, untrack } from "svelte";
  import { get, post, firstStatus, signOutSays, openLab, closeLab, request, lastDetails, fail, session, setLab } from "./lib/api.js";
  import { asking } from "./lib/desktop.js";
  import { readPalette } from "./lib/palette.js";
  import { pointsLose } from "./lib/savepoints.js";
  import { exportSaid, exportBad, picked, bootSaid, clearAsk, clearedSaid } from "./lib/l6c-configs.js";
  import { linkPath, linkOf as linkObj, stateOf } from "./lib/linkverbs.js";
  import { day0Said, fromOtherTool, otherToolName } from "./lib/day0.js";
  import { onJobEnd } from "./lib/l6e.js";
  import { connect } from "./lib/live.js";
  import { opText } from "./lib/events.js";
  import { bootsOf, pruneBoots, memoKey, portStates, memLevel, newsOf, changedBy, whoMarks, stillBooting, calmOf } from "./lib/effects.js";
  import { ordered } from "./lib/poll.js";
  import { view as labView, links as labLinks, cutOp, stateCounts } from "./lib/model.js";
  import { count, templateLabel } from "./lib/format.js";
  import { create as createHistory, inverse } from "./lib/history.js";
  import { askLate, once } from "./lib/lateask.js";
  import { waits } from "./lib/waits.js";
  import { loadExtra, load as loadLayout, save as saveLayout } from "./lib/layout.js";
  import { normalize as normTheme, resolve as resolveTheme, toggled as toggledTheme, LAST_KEY as THEME_KEY, normScale } from "./lib/theme.js";
  import { kind as consoleKind, screenKind, telnetUrl } from "./lib/consoles.js";
  import { inDesktop } from "./lib/l6g.js";
  import { build as buildCommands, HERE } from "./lib/commands.js";
  import { resetSaid } from "./lib/reset.js";
  import { dirOf, labTitle } from "./lib/homedata.js";
  import { labUrl, labFromUrl, route, pageOf, pageUrl } from "./lib/labroute.js";
  import { moveData, readItem, writeItem, newItem, storedType, ABOVE } from "./lib/texts.js";
  import { failShort, heldBy, imageMissing, deviceState } from "./lib/devstate.js";
  import { heldStart, stopHolders, swapWords } from "./lib/swaplab.js";
  import { styleKey, styleFor, applyStyleEvent, labShapeOf } from "./lib/linkstyles.js";
  import { svgString, iconUrls, inlineIcons, pngFromSvg, download } from "./lib/exporter.js";
  import { screenToWorld, freeSpot } from "./lib/geometry.js";
  import { category } from "./lib/symbols.js";
  import { netWord } from "./lib/glyphs.js";
  import Canvas from "./Canvas.svelte";
  import Devices from "./Devices.svelte";
  import Side from "./Side.svelte";
  import LabList from "./LabList.svelte";
  import StatusBar from "./StatusBar.svelte";
  import Rail from "./Rail.svelte";
  import TopBar from "./TopBar.svelte";
  import DrawTools from "./DrawTools.svelte";
  import { prefetch, prefetchStore } from "./panels/kit.js";
  import Menu from "./Menu.svelte";
  import { toasts } from "./lib/toasts.js";
  import Toasts from "./ds/Toasts.svelte";
  import Message from "./ds/Message.svelte";
  // popups, Settings and their pages are a separate file, fetched right after the lab is drawn (not in the startup script)
  let Dialogs = $state(null);
  let firstPw = $state(null);                    // the default account still has the default password: ask for a new one
  let pwOwn = $state(null);                      // a user changing their own password (account menu, audit M39)
  let Pages = $state(null);                      // Examples, Images, Machines, People, Settings: a file of their own too
  const loadPages = () => Pages ? Promise.resolve() : import("./Pages.svelte").then((m) => { Pages = m.default; });
  const loadDialogs = () => Dialogs ? Promise.resolve() : import("./Dialogs.svelte").then((m) => { Dialogs = m.default; });
  // a tab open since before an update asks for files that are gone (final audit C-03): the page is loaded again, once a minute at most
  addEventListener("vite:preloadError", () => fetch("/", { cache: "no-store" }).then((r) => {
    if (!r.ok || Date.now() - Number(sessionStorage.getItem("reloaded") || 0) < 60000) throw 0;
    sessionStorage.setItem("reloaded", Date.now()); location.reload();
  }).catch(() => say("This part of the page could not be loaded. Load the page again.", true)));
  const whenIdle = (fn) => (window.requestIdleCallback ? requestIdleCallback(fn, { timeout: 600 }) : setTimeout(fn, 200));
  $effect(() => { if (dialog) loadDialogs(); });
  import Home from "./Home.svelte";
  import FirstPassword from "./FirstPassword.svelte";


  // Link quality presets, including Packet-Tracer-style "cable" names (a name for real numbers, not a fake look).
  const PRESETS = [
    { id: "clear", label: "No impairment", values: { delay_ms: 0, jitter_ms: 0, loss_pct: 0, rate_kbit: 0 }, hint: "Remove delay, loss and limits" },
    { id: "copper100", label: "100M copper", values: { delay_ms: 0, jitter_ms: 0, loss_pct: 0, rate_kbit: 100000 }, hint: "100 Mbit/s" },
    { id: "fibre1g", label: "1G fibre", values: { delay_ms: 0, jitter_ms: 0, loss_pct: 0, rate_kbit: 1000000 }, hint: "1 Gbit/s" },
    { id: "wan50", label: "WAN 50 ms", values: { delay_ms: 50, jitter_ms: 5, loss_pct: 0, rate_kbit: 20000 }, hint: "50 ms ±5, 20 Mbit/s" },
    { id: "sat", label: "Satellite", values: { delay_ms: 300, jitter_ms: 20, loss_pct: 0.5, rate_kbit: 10000 }, hint: "300 ms, 0.5 % loss" },
    { id: "wifi", label: "Lossy wireless", values: { delay_ms: 8, jitter_ms: 6, loss_pct: 3, rate_kbit: 54000 }, hint: "3 % loss, 54 Mbit/s" },
    { id: "dsl", label: "Home DSL", values: { delay_ms: 20, jitter_ms: 3, loss_pct: 0.1, rate_kbit: 8000 }, hint: "8 Mbit/s" },
  ];

  let me = $state(null);
  let boot = $state(null);                    // the first /status answer, handed to Home so it opens filled without asking again
  let labPath = $state(null);
  let settled = $state(false);                // the address was read: only then is a page drawn (row 51: no list of labs on a lab's address)
  let at = $state(pageOf(location.hash));     // the page in front: { page: "" (the lab, or the list of labs) or one of PAGES, tab }
  const opening = labFromUrl(location.pathname);
  $effect(() => { if (at.page) loadPages(); });
  let error = $state("");
  let st = $state.raw(null);                     // raw: replaced whole by the live channel; a deep proxy of the lab cannot be copied for a pending edit
  let selection = $state([]);
  let linkMode = $state(false);
  let shownAs = $state("topology");                              // topology | devices | cables: how the lab is looked at
  // a view switched from elsewhere (search, a command) must not drop the focus it covered or removed: the view's tab takes it
  let shownWas = "topology";
  $effect(() => {
    if (shownAs === shownWas) return;
    shownWas = shownAs;
    const at = document.activeElement;
    if (!at || at === document.body || at.closest("[inert]")) document.querySelector(`[data-labview="${shownWas}"]`)?.focus();
  });
  let drawMode = $state(null);
  let manualWeb = $state(new Set());             // devices given a web address by hand in the Web panel                   // the drawing tool in use: text, rect, ellipse or line (F8)
  let presence = $state([]);
  let online = $state(false);
  let cut = $state(false);                                   // the live channel closed, or never opened (online is false before it is tried, too)
  let errors = $state([]);
  let canvas = $state(null);
  let view = $state({ x: 0, y: 0, k: 1 });
  let devices = $state([]);
  let runtime = $state(null);
  let calm = $state({});                                  // since when each device's CPU has been quiet (lib/effects.js calmOf)
  let host = $state(null);
  let rowsAt = $state(0);                              // when the /lab answer on screen was asked for
  let testRows = $state({}), testLinks = $state({});                           // the test hook's row figures (D6 hook only)
  const FX = { traffic: true, boot: true, linkstate: true, ports: true, memwall: true, news: true, quality: true, capture: true };
  let layout = $state({ ...loadLayout("anon"), grid: true, snap: true, labels: true, badges: true, theme: "system", symbols: "icons", fx: FX });
  let traffic = $state({});
  let models = $state(null);
  $effect(() => {
    if (layout.symbols === "real3d" && !models) import("./lib/models3d.js").then((m) => (models = m.renderAll())).catch((e) => say("3D symbols could not load: " + e.message, true));
  });
  const told = toasts();                              // what the app says on its own (lib/toasts.js, row 14)
  let notices = $state.raw([]);
  let timers = [];
  let powerProgress = $state(null);
  let powerBatches = [];
  let consoles = $state([]);
  let activeConsole = $state(null);
  let log = $state([]);
  let styles = $state({});
  // curved cables (owner 12-02): the lab's default path shape is kept with the cable styles under the key "lab"
  // ({shape}); a lab without it draws its cables curved. Changing it is a link_style operation: one Ctrl+Z step, and
  // every viewer sees it.
  const labShape = $derived(labShapeOf(styles));
  function setLabShape(shape) {
    const was = styles.lab || {};
    send({ op: "link_style", key: "lab", style: shape === "auto" ? {} : { shape }, was });
  }
  // a bend handle's drop: one link_style operation on that cable (bend 0 = automatic again)
  function onBend(l, bend) {
    const key = styleKey(l), was = styleFor(styles, l), style = { ...was };
    if (bend) style.bend = bend; else delete style.bend;
    send({ op: "link_style", key, style, was });
  }
  const locked = $derived(!!lab?.meta?.locked);            // the lab's own lock (its details, kept by set_meta events)
  let l6fCaps = $state({});                               // what the machines can offer: an Open vSwitch (brief L6f)
  let labLevel = $state(null);                            // this account's level in the open lab's own list (null: none, as its role allows)
  const labRole = $derived(labLevel === "view" || labLevel === "run" ? "user" : me?.role);   // greyed as the server refuses
  let menu = $state(null);             // right-click menu: {scope, target, x, y}
  let dialog = $state(null);           // {kind, args}
  let client = null;
  let remoteSel = $state({});                    // other client id -> {user, sel}
  // other users' drags in progress: client id -> {user, at: {"n:1": {left, top}}}. Gone on their drop (an empty drag after the move
  // op), or 2 s after their last step (a closed tab or a lost link must not leave a device drawn where it is not)
  let remoteDrag = $state({});
  const dragTimers = {};
  function onRemoteDrag(m) {
    const next = { ...remoteDrag };
    clearTimeout(dragTimers[m.client]);
    if (m.items.length) {
      next[m.client] = { user: m.user, at: Object.fromEntries(m.items.map((it) => [`${it.kind === "node" ? "n" : "w"}:${it.id}`, { left: it.left, top: it.top }])) };
      dragTimers[m.client] = setTimeout(() => onRemoteDrag({ client: m.client, items: [] }), 2000);
    } else delete next[m.client];
    remoteDrag = next;
  }
  const remotePos = $derived(Object.assign({}, ...Object.values(remoteDrag).map((d) => d.at)));
  const COLORS = ["#7c3aed", "#db2777", "#ea580c", "#059669", "#2563eb", "#ca8a04"];
  const colorOf = (u) => COLORS[[...String(u)].reduce((a, ch) => (a * 31 + ch.charCodeAt(0)) >>> 0, 7) % COLORS.length];
  const marks = $derived(whoMarks(remoteDrag, changes, remoteSel, colorOf));
  $effect(() => { const s = [...selection]; client?.select?.(s); });          // read first: the effect must track selection
  let history = createHistory();
  let undoTick = $state(0);       // bumps when the history changes so the Undo/Redo buttons re-check
  const awaiting = new Map();
  const sayOnAck = new Map();       // cid -> what to say once the server took the op (audit M28: "Lab locked" was said at the click)
  const commands = buildCommands();

  const lab = $derived(st ? labView(st) : null);
  const lks = $derived(lab ? labLinks(lab) : []);

  // theme and accent (D4): "Follow system" tracks the OS live; the resolved choice is kept for index.html's first paint
  const darkQuery = typeof matchMedia === "function" ? matchMedia("(prefers-color-scheme: dark)") : null;
  let prefersDark = $state(!!darkQuery?.matches);
  let shownTheme = $state("light");                       // what is on screen, for Dialogs and the legacy frame; set only by applyTheme
  function applyTheme() {
    if (!me) return;                                       // until the user's layout is loaded, index.html's paint stands
    const { theme, accent } = normTheme(layout.theme, layout.accent), shown = resolveTheme(theme, prefersDark), root = document.documentElement;
    const scale = normScale(layout.scale);
    root.dataset.theme = shown; root.dataset.accent = accent; root.dataset.scale = String(scale); shownTheme = shown;
    try { localStorage.setItem(THEME_KEY, JSON.stringify({ theme: shown, accent, scale })); } catch (e) { /* this page only */ }
  }
  darkQuery?.addEventListener?.("change", (e) => (prefersDark = e.matches));   // "Follow system" re-applies through the effect
  $effect(applyTheme);

  // selected items that someone else deleted drop out of the selection; an open right-click menu on them closes
  $effect(() => {
    if (!lab) return;
    const exists = (k) => {
      const [t, id] = [k.slice(0, 1), k.slice(2)];
      return t === "l" ? lks.some((l) => l.id === id) : ({ n: lab.nodes, w: lab.networks, t: lab.texts || {} }[t] || {})[id];
    };
    const live = selection.filter(exists);
    if (live.length !== selection.length) selection = live;
    if (menu && menu.scope === "node" && !lab.nodes[String(menu.target.id)]) menu = null;
    if (menu && menu.scope === "link" && !lks.some((l) => l.id === menu.target.id)) menu = null;
  });

  // A start is never second-guessed (user rule: no admission refusal): the engine places what fits on the machines and
  // says why for the rest. The old "not enough free memory, start anyway?" question and its /lab/ramcheck route are gone.
  function startChecked(op) { send(op, false); }

  function send(op, record = true, gesture = undefined) {
    if (!client) return null;
    if (labLevel === "view" && ["start", "stop", "wipe", "reload", "freeze"].includes(op.op)) { say("You can only look at this lab"); return null; }   // said here, before the server's refusal
    const inv = record ? inverse(lab, op) : null;
    const cid = client.send(op);
    if (record && inv) { history.push(op, inv, cid, gesture); undoTick++; }
    else if (record && ["link", "add_network", "add_text"].includes(op.op)) awaiting.set(cid, true);
    return cid;
  }
  // an op whose popup waits for the server's answer: it closes when taken and keeps what was typed, with the server's
  // words, when refused (audit C2-10). A queued op (offline) is answered once the channel is back; one whose connection
  // dropped, or whose lab was closed, before its answer is told so (C1-N3, C2-N5: its popup stayed on "Saving" for good).
  const answers = waits();          // lib/waits.js: one answer ends one wait, a dropped connection ends the waits it carried
  function sendWait(op, record = true) {
    const cid = send(op, record);
    if (cid == null) return Promise.reject(new Error("The lab is not connected. Try again in a moment."));
    return answers.wait(cid);
  }
  function onLost(cids) {
    if (history.drop(cids)) undoTick++;       // not taken: saving again must not leave two steps (the second Ctrl+Z did nothing)
    if (answers.lost(cids)) say("The connection dropped. Your last change may not be saved.", true);   // a move on the canvas has no popup to tell
  }

  function onAck(m) {
    const said = sayOnAck.get(m.cid);
    if (said) { sayOnAck.delete(m.cid); say(said); }
    answers.ack(m);
    const op = m.data?.op;
    if (history.answered(m.cid, op, op && inverse(lab, op))) { undoTick++; return; }        // a step made again, under its new number
    if (!awaiting.delete(m.cid)) return;
    if (op) { history.push(op, inverse(lab, op) || (op.op === "link" ? { op: "unlink", network: op.network } : null)); undoTick++; }
  }

  function showPowerProgress() {
    const batch = [...powerBatches].reverse().find((b) => b.done < b.total) || powerBatches.at(-1);
    powerProgress = batch ? { label: batch.label, done: batch.done, total: batch.total, failed: batch.failed } : null;
  }
  const dropBatch = (b) => { clearTimeout(b.timer); powerBatches = powerBatches.filter((x) => x !== b); showPowerProgress(); };
  const closeProgress = () => { for (const b of powerBatches.filter((x) => x.done >= x.total)) dropBatch(b); };

  // "Starting 3 of 4": each device counts by its own end, whoever tells it (row 75: an end that came without the batch's count
  // left the line at 0 of 4). A batch with failures stays until the next one or until it is closed (row 12).
  function powerEvent(m) {
    const op = m.op;
    if (op?.op !== "state") return;
    const actions = { starting: "start", stopping: "stop", wiping: "wipe", reloading: "reload" };
    if (actions[op.state]) {
      if (!(op.total >= 2 && Array.isArray(op.nodes))) return;
      closeProgress();
      if (!op.nodes.length) return;          // every one of them stays off or runs already: nothing to count
      powerBatches.push({ action: actions[op.state], label: op.state[0].toUpperCase() + op.state.slice(1),
        by: m.by, total: op.total, done: 0, failed: 0, remaining: new Set(op.nodes.map(Number)), timer: null });
      showPowerProgress();
    } else if (op.node !== undefined && op.state !== "queued") {
      const batch = powerBatches.find((b) => b.remaining.has(Number(op.node)) && (!op.action || op.action === b.action));
      if (!batch) return;
      batch.remaining.delete(Number(op.node));
      batch.done = batch.total - batch.remaining.size;
      if (["failed", "unavailable"].includes(op.state) && !imageMissing(op.reason)) batch.failed++;
      if (!batch.remaining.size && !batch.failed) batch.timer = setTimeout(() => dropBatch(batch), 3000);
      showPowerProgress();
    }
  }

  // devices whose image is not here stay off and the rest starts: one message for all of them, the drawing shows which
  let offs = [], offT = null;
  function staysOff(name) {
    offs.push(name); clearTimeout(offT);
    offT = setTimeout(() => { const n = offs; offs = [];
      say(n.length === 1 ? `${n[0]} stays off: its image is not on this server` : `${n.length} devices stay off: their images are not on this server`, true, { label: n.length === 1 ? "Get the image" : "Get the images", fn: () => open("missingimages") }); }, 500);
  }

  // devices of this start kept back by another of his labs (the same device numbers): one message that follows their number, and one button
  // that stops that lab and starts them here (lib/swaplab.js)
  const heldBack = heldStart();
  let heldT = null, heldMsg = 0;
  const stillOff = (n) => deviceState(st, n).name === "failed";
  const unsayHeld = () => { if (heldMsg) unsay(heldMsg); heldMsg = 0; };
  function heldOff() {
    clearTimeout(heldT);
    heldT = setTimeout(() => {
      unsayHeld();
      const off = heldBack.now(stillOff), mine = visit;
      if (!off) return;
      const w = swapWords(off);
      heldMsg = say(w.said, true, { label: w.button, fn: () => {
        const ask = mine === visit && heldBack.now(stillOff);           // asked with what is held when it is pressed, and stopped for that only
        if (!ask) return say("Nothing was stopped: no device of this lab waits for another lab now.");
        const q = swapWords(ask);
        act("confirm", { title: q.title, text: q.text, ok: q.button, fn: () => swapLabs(ask, mine) });
      } });
    }, 500);
  }
  async function swapLabs({ labs, nodes }, mine) {
    if (job) return say(`Nothing was stopped: wait until this is done: ${job}`, true);
    const here = () => mine === visit;
    let step = "";
    unsayHeld();
    try {
      const stopped = await stopHolders(labs, { get, post }, here, (l) => (job = step = `Stopping lab ${l}`));
      if (!here()) return say(`${stopped.length ? `Stopped: ${stopped.join(", ")}. ` : ""}Nothing was started, because you left the lab.`, true);
      const now = nodes.filter((n) => lab?.nodes?.[String(n)] && stillOff(n));
      if (now.length) { closeProgress(); startChecked({ op: "start", nodes: now }); }
    } catch (e) { say(`Not started: ${e.message}`, true); } finally { if (job === step) job = ""; }
  }

  function remember(path) {
    try {
      const k = `twinax.recent.${me.username}`;
      const list = [path, ...JSON.parse(localStorage.getItem(k) || "[]").filter((p) => p !== path)].slice(0, 8);
      localStorage.setItem(k, JSON.stringify(list));
    } catch (e) { /* this page only */ }
  }

  async function start() {
    try {
      const s = await firstStatus();
      boot = s;
      me = s.user; session.user = me.username;
      labPath = s.user.lab;
      // F28: the address names the lab (/lab/<path>): a reload, a bookmark or a shared link opens it (joining its running
      // copy); Back from a lab returns to Home; an address for a lab that cannot be opened shows Home and says why.
      const r = route(location.pathname, labPath, !!window.history.state?.home);
      if (r.openFirst) {
        try { await openLab(r.lab); }
        catch (e) { say(`Could not open ${labTitle(r.lab)}: ${e.message}`, true); Object.assign(r, { lab: null, close: true, address: "/" }); }
      }
      if (r.close) closeLab().catch(() => {});
      setLab(labPath = r.lab);
      if (location.pathname !== r.address) window.history.replaceState(window.history.state, "", r.address + location.search + location.hash);   // (history = the lab's undo list here)
      layout = { grid: true, snap: true, labels: true, badges: true, theme: "system", symbols: "icons", fx: FX, ...loadLayout(me.username), ...loadExtra(me.username) };
      layout = { ...layout, ...normTheme(layout.theme, layout.accent) };   // old theme ids (classic, neon, graphite) converted once
      host = hostOf(s);
      get("/firstrun").then((f) => { if (f?.default && f.user === me.username) firstPw = f.user; }).catch(() => {});
    } catch (e) {
      if (e.code !== 401) error = e.message;
      return;
    } finally { settled = true; }
    get("/devices").then((d) => (devices = d)).catch(() => {});
    if (labPath) enterLab(); else whenIdle(loadDialogs);
  }

  // A lab opens and closes inside the page: nothing is loaded again and the frame never moves (row 51). `visit` grows at each,
  // so an answer asked for in one lab never lands in the next.
  let visit = 0;
  function leaveLab() {
    client?.close?.(); client = null;                    // first: what still waited for the line is said as not saved
    visit++; clearTimeout(heldT); heldBack.clear(); unsayHeld();
    timers.forEach(clearInterval); timers = [];
    powerBatches.forEach((b) => clearTimeout(b.timer)); powerBatches = []; powerProgress = null;
    st = null; selection = []; linkMode = false; drawMode = null; menu = null; dialog = null;
    shownAs = "topology"; consoles = []; activeConsole = null; log = []; styles = {}; traffic = {}; runtime = null; calm = {}; presence = []; errors = []; missing = 0; job = "";
    remoteSel = {}; remoteDrag = {}; cut = false; changes = {}; news = new Set(); outside = new Map(); manualWeb = new Set(); l6fCaps = {}; labLevel = null; online = false;
    history = createHistory(); undoTick = 0; awaiting.clear(); sayOnAck.clear(); bootStarted.clear();
    view = { x: 0, y: 0, k: 1 };
    layout = { ...layout, side: false, palette: !!layout.pinned }; sideBy = "";     // the next lab opens on its drawing alone
    setLab(labPath = null);
  }
  async function switchLab(path) {                              // null: to the list of labs
    if (labPath) leaveLab();
    dialog = null;
    if (path) { setLab(labPath = path); enterLab(); } else closeLab().catch(() => {});
  }
  // Back and Forward: the address says which lab and which page
  function travelled() {
    at = pageOf(location.hash);
    const want = labFromUrl(location.pathname);
    if (want === labPath) return;
    if (!want) { switchLab(null); return; }
    openLab(want).then(() => { if (labFromUrl(location.pathname) === want) return switchLab(want); }).catch((e) => { if (labFromUrl(location.pathname) !== want) return; say(`Could not open the lab: ${e.message}`, true); window.history.replaceState({ home: true }, "", "/"); switchLab(null); });
  }
  function go(page, tab = "") {                                 // one of PAGES, "lab" (back to the open lab) or "labs" (the list)
    if (page === "labs" && labPath && !at.page) { act("close"); return; }
    const to = page === "lab" || page === "labs" ? "" : page;
    if (to === at.page && tab === at.tab) return;
    window.history.pushState(labPath ? null : { home: true }, "", pageUrl(labPath, to, tab));
    at = { page: to, tab };
  }

  function readWeb() {                                          // the devices given a web address by hand
    const mine = visit;
    get("/web/nodes").then((w) => { if (mine === visit) manualWeb = new Set((w || []).filter((x) => x.source === "manual").map((x) => Number(x.node))); }).catch(() => {});
  }
  // back from the Images page: an image added there has its type named and counts as here (Duet C-207)
  let wasOn = "";
  $effect(() => {
    const p = at.page;
    if (wasOn === "images" && p !== "images") untrack(() => { imageCame(); watchImage(); });     // and a download still running there is followed to its end
    wasOn = p;
  });
  // an image was added, here or on the Images page: the types' names and image lists, the open device list, the missing count
  const readDevices = () => get("/devices").then((d) => (devices = d)).catch(() => {});
  function imageCame() { readDevices(); readPalette(); if (labPath) checkImages(false); }
  // a download goes on when its popup is closed: its end is waited for here (a type's own image by its id, else the image store's jobs)
  const fetching = new Set();
  async function watchImage(id = "") {
    if (fetching.has(id)) return;
    fetching.add(id);
    const runs = async () => (id ? (await get(`/v1/types/${encodeURIComponent(id)}/image`)).state === "running" : (await get("/store/jobs")).some((j) => j.running));
    for (let missed = 0; missed < 20;) {
      await new Promise((r) => setTimeout(r, 3000));
      try { if (!(await runs())) break; missed = 0; } catch (e) { missed++; }
    }
    fetching.delete(id);
    imageCame();
  }
  // a device of a type the list did not have when it was read (its first image came since): read once more
  const unnamed = $derived.by(() => {
    const known = new Set(devices.map((d) => d.template));
    return known.size ? [...new Set(Object.values(lab?.nodes || {}).map((n) => n.template))].filter((t) => t && t !== "iol" && t !== "vpcs" && !known.has(t)).sort().join() : "";
  });
  $effect(() => { if (unnamed) untrack(readDevices); });

  async function enterLab() {
    const mine = ++visit, here = () => mine === visit;
    remember(labPath);

    try {
      const o = JSON.parse(sessionStorage.getItem("twinax.opened") || "null");
      sessionStorage.removeItem("twinax.opened");
      if (o?.joined && o.lab === labPath) say(`You joined ${o.joined}'s running copy of this lab: same devices and consoles, no extra RAM.`);
    } catch (e) { /* no message */ }
    loadStyles();
    whenIdle(() => here() && readWeb());
    let imgcheck = false;
    try { imgcheck = !!sessionStorage.getItem("twinax.imgcheck"); sessionStorage.removeItem("twinax.imgcheck"); } catch (e) { /* no check */ }
    checkImages(imgcheck);
    // the open lab may have been deleted (by someone else, or a cleanup): go back to the lab browser instead of a blank page.
    // Checked alongside connecting, not before, so a normal load does not wait for it.
    get("/lab/l6f/caps").then((c) => { if (here()) l6fCaps = c || {}; }).catch(() => {});
    get("/lab/rights").then((r) => { if (here()) labLevel = r?.level === "view" || r?.level === "run" ? r.level : null; }).catch(() => {});
    fetchJson(`/api/labs${labPath}`).then(() => false).catch((e) => /not found|404|does not exist/i.test(e.message)).then((gone) => {
      if (!gone || !here()) return;
      const was = labPath;
      leaveLab();
      window.history.replaceState({ home: true }, "", "/");
      closeLab().catch(() => {});
      try { localStorage.removeItem(`twinax.boots.${was}`); localStorage.removeItem(`twinax.seen.${was}`); } catch (e) { /* this page only */ }   // its boot times and console marks go with it
      say(`The lab ${was} no longer exists, so it was closed.`, true);
      whenIdle(loadDialogs);
    });
    pollLab = ordered(get, (r, t) => { if (here()) { runtime = r; rowsAt = t; calm = calmOf(calm, r?.nodes); } });
    poll();
    timers.push(setInterval(poll, POLL_MS));
    timers.push(setInterval(trafficPoll, 2000));
    let first = true, held = null;
    const only = (hs) => Object.fromEntries(Object.entries(hs).map(([k, f]) => [k, (...a) => (here() ? f(...a) : undefined)]));
    client = connect(labPath, { me: me?.username, ...only({
      onOther: (name) => session.other?.(name),
      onState: async (s) => {
        if (held) { held = s; return; }
        if (!first) { st = s; return; }
        // the symbols are ready before the first picture, so no device is drawn as an empty box (row 51); never longer than 150 ms
        first = false; held = s;
        const t0 = performance.now();
        await Promise.race([Promise.all(iconUrls(labView(s)).map((u) => { const i = new Image(); i.src = u; return i.decode().catch(() => {}); })), new Promise((r) => setTimeout(r, 150))]);
        if (!here()) return;
        st = held; held = null;
        await tick(); if (window.__twinax) window.__twinax.renderMs = Math.round(performance.now() - t0); performance.mark("twinax-drawn"); whenIdle(loadDialogs);
      },
      onPresence: (u) => (presence = u),
      onRemoteDrag,
      onRemoteSelect: (m) => { const next = { ...remoteSel }; if (m.sel.length) next[m.client] = { user: m.user, sel: m.sel }; else delete next[m.client]; remoteSel = next; },
      onConnection: (up) => { online = up; cut = !up; if (!up) { remoteSel = {}; remoteDrag = {}; } },      // whoever is still there says it again
      onLost,
      onError: (m) => { sayOnAck.delete(m.cid); awaiting.delete(m.cid); if (m.cid && history.drop([m.cid])) undoTick++; answers.refused(m); errors = [...errors.slice(-19), m]; if (m.code) say(fail(m.code, m.message).message, true); },
      onGone: () => { const was = labPath; window.history.replaceState({ home: true }, "", "/"); switchLab(null); say(`${was.split("/").pop().replace(/\.\w+$/, "")} was renamed, moved or deleted. Open it again from the list.`, true); },
      onAck,
      onEvent: (m) => {
        powerEvent(m);
        if (m.by === me.username && heldBack.take(m.op)) heldOff();
        if (m.op?.op === "link_style") styles = applyStyleEvent(styles, m.op);    // a cable style, by anyone (F10)
        if (["cloud_wait", "disk_wait", "config_push", "serial_late"].includes(m.op?.op) && m.op.said) say(describe(m), true);       // a cloud that waits on its peer, a full disk, a config not pushed: never silent
        // a device that failed to start says so, also when it was started alone (F16): one line, its name, why
        if (m.op?.op === "state" && m.op.node !== undefined && m.op.state === "failed" && imageMissing(m.op.reason)) staysOff(lab?.nodes?.[String(m.op.node)]?.name || "A device");
        else if (m.op?.op === "state" && m.op.node !== undefined && m.op.state === "failed" && m.by === me.username && heldBy(m.op.reason)) { /* one message for all of them: heldOff */ }
        else if (m.op?.op === "state" && m.op.node !== undefined && m.op.state === "failed")
          say(`${lab?.nodes?.[String(m.op.node)]?.name || "A device"} failed to ${m.op.action || "start"}: ${failShort(m.op.reason)}`, true);
        const t = describe(m); if (t) log = [...log.slice(-199), { at: m.at || Date.now(), by: m.by, text: t }];
        noteChange(m);                                                              // effect 8
        if (m.op?.op === "snapshot") watchJob("Snapshot");          // someone else's save point or restore
      },
    }) });
  }

  // the live activity log: one sentence per lab operation, devices and networks by name (lib/events.js opText)
  const describe = (m) => opText(m.op, (id) => lab?.nodes?.[String(id)]?.name, (id) => lab?.networks?.[String(id)]?.name, m.prev);

  function prefs() { try { return JSON.parse(localStorage.getItem("twinax.prefs") || "{}"); } catch (e) { return {}; } }

  const fetchJson = request;                                   // the one request layer (F25)

  // here: in this page whatever Settings says (Open all consoles: a browser hands only one link to another app per click)
  async function openConsole(node, mode = "console", here = false) {
    if (mode === "console") markSeen(Number(node.id));      // effect 7: opening a console clears its news
    const k = consoleKind(node, here ? {} : prefs());
    if (k === "screen" && mode === "console") mode = "screen";          // a graphical console: its screen, in the side
    if (k === "telnet" && mode === "console") {
      const u = telnetUrl(location.hostname, runtime?.nodes?.find((n) => n.id === Number(node.id))?.console);
      if (u) { location.href = u; outside = new Map([...outside, [Number(node.id), { w: null, at: Date.now() }]]); } else say("Start the device first");
      return;
    }
    const key = `${node.id}:${mode}`;
    if (!consoles.some((c) => c.key === key)) consoles = [...consoles, { key, node: Number(node.id), name: node.name, mode, kind: screenKind(node) }];
    showConsole(key);
  }
  // a console comes forward with its device: the side shows what is selected, so the two are always the same
  // asked: the console somebody opened or pressed, the only one that takes the keyboard (a device selected on the drawing
  // shows its console and leaves Delete and Ctrl+Z to the drawing)
  let asked = $state({ key: null, n: 0 });
  function showConsole(key) {
    const c = consoles.find((x) => x.key === key);
    if (!c) return;
    activeConsole = key;
    asked = { key, n: asked.n + 1 };
    selection = c.share || !lab?.nodes?.[String(c.node)] ? [] : [`n:${c.node}`];
    clearTimeout(picking); sideBy = "";
    if (!layout.side || layout.sideTab !== "console") setLayout({ side: true, sideTab: "console" });
  }

  // One click on a device opens the side on its details, two its console. The side waits for the second click, so the drawing never
  // changes size under it. Opened this way, the side closes again when nothing is selected any more.
  let picking = 0, sideBy = "";
  function onPick(key) {
    clearTimeout(picking);
    picking = setTimeout(() => {
      if (!lab || selection.length !== 1 || selection[0] !== key) return;
      if (layout.side) canvas?.keepInSight(key.slice(2));          // open: it already follows the selection
      else { setLayout({ side: true, sideTab: "details" }); sideBy = "pick"; }
      openedAt = performance.now();
    }, 280);
  }
  // a slow double click: its second press lands on the side that has just opened, or on a drawing that has just moved. It is still the
  // device's, never a button of the side's and never the device that lies there now
  let lastPress = { t: 0, x: 0, y: 0 }, openedAt = -1e9, eaten = false;
  function pressed(e) {
    const p = lastPress, now = performance.now(), k = selection[0];
    lastPress = { t: now, x: e.clientX, y: e.clientY, tab: !!e.target.closest?.("[data-side-tab]") }; eaten = false;
    if (e.target.closest?.("[data-pane=canvas]")) clearTimeout(picking);      // pressed again: perhaps a drag, nothing may move under it. A plain click asks again
    if (e.button || e.ctrlKey || e.metaKey || e.shiftKey) return;             // a menu or a pick, never a double click
    // a double click on a tab changes the side's width: the second press lands on the drawing, where it would drop the selection, or on another tab
    if (p.tab && now - p.t < 600 && Math.hypot(e.clientX - p.x, e.clientY - p.y) <= 6 && e.target.closest?.("[data-pane=side], [data-pane=canvas]")) { eaten = true; e.preventDefault(); e.stopPropagation(); return; }
    if (now - openedAt > 400 || now - p.t > 600 || Math.hypot(e.clientX - p.x, e.clientY - p.y) > 6 || !e.target.closest?.("[data-pane=side], [data-pane=canvas]")) return;
    const n = k?.startsWith("n:") && lab?.nodes?.[k.slice(2)];
    if (!n || e.target.closest(`[data-node="${n.id}"]`)) return;      // still under the pointer: the drawing's own double click, or the start of a drag
    eaten = true; e.preventDefault(); e.stopPropagation(); openConsole(n);
  }
  function clicked(e) { if (eaten && e.detail) { e.preventDefault(); e.stopPropagation(); } }   // its click and its double click; a key's click (detail 0) is its own
  $effect(() => { if (!selection.length && layout.side && layout.sideTab === "details" && sideBy === "pick") { sideBy = ""; setLayout({ side: false }); } });
  $effect(() => { if (!layout.side) sideBy = ""; });
  $effect(() => { if (layout.side && layout.sideTab) openedAt = performance.now(); });      // what stood under the pointer is another tab's now

  // Consoles other users shared with me: a notice and a Consoles entry that joins the same terminal session.
  const toldShares = new Set();
  async function sharesPoll() {
    let inc = [];
    const mine = visit;
    try { inc = (await get("/console/shares")).incoming; } catch (e) { return; }
    if (mine !== visit) return;
    if (!labPath) {                                       // on the list of labs: said once, opened in a window of its own
      for (const sh of inc) if (!toldShares.has(sh.id)) {
        toldShares.add(sh.id);
        const q = new URLSearchParams({ node: String(sh.node), mode: sh.mode, name: sh.name, share: sh.ticket, owner: sh.owner, ...(sh.write ? { write: "1" } : {}) });
        say(`${sh.owner} shared ${sh.name}'s console with you`, false, { label: "Open", fn: () => window.open(`/console?${q}`, "_blank", "width=900,height=560") });
      }
      return;
    }
    for (const sh of inc) {
      const key = `share:${sh.id}`;
      if (consoles.some((c) => c.key === key)) continue;
      consoles = [...consoles, { key, node: Number(sh.node), name: `${sh.name} · ${sh.owner}`, mode: sh.mode, share: { ticket: sh.ticket, write: sh.write, owner: sh.owner } }];
      say(`${sh.owner} shared ${sh.name}'s console: it is in Consoles`);
      activeConsole ??= key;                              // never in front of the one being typed in
    }
  }

  function closeConsole(c) {
    consoles = consoles.filter((x) => x.key !== c.key);
    if (activeConsole === c.key) activeConsole = consoles.at(-1)?.key ?? null;
  }


  const loadModels = () => { if (!models) import("./lib/models3d.js").then((m) => (models = m.renderAll())); };
  // one device's state is read the same way everywhere (lib/devstate.js): what it needs, once
  const live = $derived({ states: st?.states || {}, busy: st?.busy || new Set(), doing: st?.doing || {}, booting, failed: st?.failed || new Set(), failWhy: st?.failWhy || {}, unavailable: st?.unavailable || {}, running: st?.running || new Set() });
  const down = $derived(Object.keys(lab?.nodes || {}).filter((id) => deviceState(live, id).name === "failed").length);      // as the drawing marks them
  const up = $derived([...(st?.running || [])].filter((id) => lab?.nodes?.[String(id)]).length);
  const hostOf = (s) => ({ cpu_pct: s.cpu_pct, mem_pct: s.mem_total_mb ? Math.round((100 * s.mem_used_mb) / s.mem_total_mb) : null });
  // the canvas's state poll: answers in the order asked (an older one never replaces a newer one: effect 7's seen), and
  // a hung request gives up after 8 s without holding back the next poll (lib/poll.js). Failures: shown by the socket state.
  let pollLab = () => {};                              // the open lab's own (enterLab): an answer of the lab before it lands nowhere
  const pollStatus = ordered(get, (s) => (host = hostOf(s)));
  function poll() { pollLab("/lab"); pollStatus("/status"); }
  async function trafficPoll() {
    // on unless switched off (live run 12-03: read as off until the switch was touched, so a lab never showed its traffic)
    if (!(layout.fx?.traffic ?? true) || !st?.running?.size) { if (Object.keys(traffic).length) traffic = {}; return; }
    const mine = visit;
    try { const t = await get("/lab/traffic?dir=1"); if (mine === visit) traffic = t; } catch (e) { /* later */ }   // each port's sent and received: the busier way (effect 1)
  }
  const rtLinks = $derived.by(() => {
    const out = Object.fromEntries((runtime?.links || []).map((l) => [`${l.node}:${l.iface}`, l]));
    for (const [k, row] of Object.entries(testLinks)) out[k] = { ...out[k], ...row };    // the test hook's port rows (D6 hook only)
    return out;
  });
  // effect 3: each device's last measured boot (the server says boot_s once it is ready), kept per lab in this browser under
  // "id:template", only for devices the lab still has (review 3)
  let bootMemo = $state({});
  const bootStarted = new Map();
  $effect(() => { try { bootMemo = JSON.parse(localStorage.getItem(`twinax.boots.${labPath}`) || "{}"); } catch (e) { bootMemo = {}; } });
  $effect(() => {
    const nodes = lab?.nodes || {};
    const got = Object.fromEntries((runtime?.nodes || []).filter((n) => n.boot_s > 0 && nodes[String(n.id)]).map((n) => [memoKey(n.id, nodes[String(n.id)]), n.boot_s]));
    const memo = untrack(() => bootMemo), next = pruneBoots({ ...memo, ...got }, nodes);
    if (Object.keys(nodes).length && JSON.stringify(next) !== JSON.stringify(memo)) {
      bootMemo = next;
      try { localStorage.setItem(`twinax.boots.${labPath}`, JSON.stringify(next)); } catch (e) { /* this page only */ }
    }
  });
  const booting = $derived(new Set([...(st?.busy || [])].filter((id) => !st?.running?.has(id)).concat(
    [...(st?.running || [])].filter((id) => {               // VPCS and containers are ready the moment they run; a slow boot keeps its ring
      const n = lab?.nodes?.[String(id)];
      const rd = (st?.states?.[id] || st?.states?.[String(id)])?.readiness, quiet = rd === "unknown" && calm[id] != null ? (Date.now() - calm[id]) / 1000 : 0;
      return stillBooting(runtime?.nodes?.find((r) => r.id === id), n?.type, bootMemo[memoKey(id, n)], quiet); }))));
  // effect 5: each device end's state (carrier, no running device, pulled)
  const ports = $derived((layout.fx?.ports ?? true) ? portStates(lks, rtLinks, st?.running || new Set()) : {});
  // effects 6 and 7 read the /lab rows (wall_mb, wall_used_mb, console_next, uptime_s): no second poll
  const rows = $derived(Object.fromEntries((runtime?.nodes || []).map((n) => [n.id, testRows[n.id] ? { ...n, ...testRows[n.id] } : n])));
  // effect 6: devices whose working set is near their own memory wall
  const mem = $derived((layout.fx?.memwall ?? true) ? Object.fromEntries(Object.entries(rows).map(([id, n]) => [id, memLevel(n)]).filter(([, m]) => m)) : {});
  // effect 7: console news against what this viewer has seen, kept per lab under "id:template" (pruned like the boot memo)
  let seenMemo = $state({}), news = $state(new Set());
  const SEEN = () => `twinax.seen.${labPath}`;
  const keepSeen = (m) => { seenMemo = m; try { localStorage.setItem(SEEN(), JSON.stringify(m)); } catch (e) { /* this page only */ } };
  $effect(() => { try { seenMemo = JSON.parse(localStorage.getItem(SEEN()) || "{}"); } catch (e) { seenMemo = {}; } });
  // consoles opened from this page in their own window: one in a window is read while that window is open and the device
  // runs; a telnet handoff cannot be known, so it counts for the first poll after it was opened (one poll period) only
  let outside = $state(new Map());                          // id -> { w: the window, or null for telnet, at: when opened }
  const POLL_MS = 3000;
  const reading = (id, o) => (o.w ? !o.w.closed && !!st?.running?.has(id) : rowsAt <= o.at + POLL_MS);
  function markSeen(id) {                                   // the viewer opened this console: everything so far is seen
    const n = lab?.nodes?.[String(id)], r = rows[id];
    if (n && r?.console_next != null) {
      const k = memoKey(id, n), memo = untrack(() => seenMemo);
      const one = newsOf({ [id]: r }, { ...memo, [k]: undefined }, { [id]: n }, { at: untrack(() => rowsAt) }).seen[k];
      if (one) keepSeen({ ...memo, [k]: one });
    }
    news = new Set([...untrack(() => news)].filter((x) => x !== Number(id)));
  }
  $effect(() => {
    rowsAt; st?.running;                                    // checked at every poll and every start or stop
    const was = untrack(() => outside), keep = [...was].filter(([id, o]) => reading(id, o));
    if (keep.length !== was.size) outside = new Map(keep);
  });
  $effect(() => {
    const nodes = lab?.nodes || {};
    if (!(layout.fx?.news ?? true) || !Object.keys(nodes).length) { news = new Set(); return; }
    // a console being read: shown in the side, or opened from here in its own window
    const shown = layout.side && layout.sideTab === "console" && !at.page ? consoles.find((c) => c.key === activeConsole)?.node : null;
    const follow = new Set([...[...outside].filter(([id, o]) => reading(id, o)).map(([id]) => id), ...(shown != null ? [Number(shown)] : [])]);
    const memo = untrack(() => seenMemo);
    const r = newsOf(rows, memo, nodes, { at: rowsAt, booting, follow, had: untrack(() => news) }), pruned = pruneBoots(r.seen, nodes);
    if (JSON.stringify(pruned) !== JSON.stringify(memo)) keepSeen(pruned);
    news = r.news;
  });
  // effect 8: in a shared lab, what another user just changed: their colour, their name, what they did (3 s)
  let changes = $state({});
  function noteChange(m) {
    if (presence.length < 2) return;                       // on when the lab is shared
    const c = changedBy(m.op, m.by === me?.username);
    if (!c || !m.by) return;
    const at = Date.now(), mark = { user: m.by, color: colorOf(m.by), what: c.what, at };
    changes = { ...changes, ...Object.fromEntries(c.keys.map((k) => [k, mark])) };
    setTimeout(() => (changes = Object.fromEntries(Object.entries(changes).filter(([, v]) => v.at !== at))), 3000);
  }
  const boots = $derived((layout.fx?.boot ?? true) ? bootsOf(booting, runtime?.nodes || [], bootMemo, bootStarted, Date.now(), st?.running || new Set(), lab?.nodes || {}) : {});
  const STYLE_OK = new Set(["real3d", "icons", "panel", "affinity"]);   // removed styles (iso, flat) fall back to the icons
  // a user icon pack ("pack:<name>", user 12-01): its files, loaded when it is the chosen style; a pack that is gone falls back
  let packs = $state({});
  async function loadPacks() { try { packs = Object.fromEntries((await get("/store/packs")).map((p) => [p.pack, p.icons])); } catch (e) { packs = {}; } }
  $effect(() => { if (me && String(layout.symbols || "").startsWith("pack:")) loadPacks(); });
  const styleOf = (s) => (STYLE_OK.has(s) || (String(s || "").startsWith("pack:") && packs[String(s).slice(5)]) ? s : "icons");
  async function loadStyles() { try { styles = await get("/link/styles"); } catch (e) { styles = {}; } }
  function setLayout(patch) {
    layout = { ...layout, ...patch };
    if (me) saveLayout(me.username, layout);
    try { if (me) localStorage.setItem(`twinax.layout.${me.username}`, JSON.stringify(layout)); } catch (e) { /* this page only */ }
  }
  // Said once, in one place: a fault stays until it is closed and may carry the way out ({ label, fn }); anything else goes
  // after 6 s. Technical server text it replaced is one click away ("Details", F25).
  function say(t, bad = false, action = null) {
    const details = bad ? lastDetails.find((x) => x.text === t && Date.now() - x.at < 10000)?.details || "" : "";
    const id = told.add(t, { bad, details, action });
    notices = told.list;
    return id;
  }
  const unsay = (id) => { told.close(id); notices = told.list; };

  const linkOf = (l) => runtime?.links?.find((x) => x.node === Number(l.a.node) && x.iface === Number(l.a.iface));
  // a pinned list stands beside the drawing while there is room for both (the .pinned rule below); else it lies over it, as an unpinned one
  const over = () => (document.querySelector(".center")?.clientWidth || 0) < 760;
  // where a new item goes: the spot that was right-clicked while its menu, its popup or the list of devices is open, else the middle
  let spot = $state(null);
  const canAdd = () => { const r = commands.find((c) => c.id === "insert.device")?.enabled(ctx); return r === true ? "" : r || ""; };
  let forList = false;                                                    // "Add device" was asked at that spot: it lasts while the list is used
  $effect(() => { if (spot && !menu && !dialog && !(layout.palette && forList)) spot = null; });
  const centerWorld = () => spot || canvas?.center_() || { x: 200, y: 200 };
  const HALF_NET = 28;

  function stamp() {
    const d = new Date(), p = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}`;
  }
  const labName = () => (lab?.name || "lab").replace(/[^A-Za-z0-9_.-]+/g, "_");
  const colors = () => { const c = getComputedStyle(document.documentElement); const v = (k) => c.getPropertyValue(k).trim(); return { bg: v("--canvas"), text: v("--text"), link: v("--link"), ok: v("--ok"), off: v("--faint"), muted: v("--muted"), device: v("--device"), fill: v("--sym-fill"), tone: v("--sym-tone"), deviceOff: v("--device-off") }; };

  async function picture(fmt, visibleOnly = false) {
    const icons = await inlineIcons(iconUrls(lab));
    let box = null;
    if (visibleOnly) {
      const el = document.querySelector("[data-pane=canvas] svg.canvas").getBoundingClientRect();
      const a = screenToWorld(view, { x: 0, y: 0 }), b = screenToWorld(view, { x: el.width, y: el.height });
      box = { x: a.x, y: a.y, w: b.x - a.x, h: b.y - a.y };
    }
    const svg = svgString(lab, lks, { icons, running: st.running, box, colors: colors(), styles });   // cable styles as drawn; the whole picture holds every cable's bow and label
    if (fmt === "svg") download(`${labName()}-${stamp()}.svg`, svg, "image/svg+xml");
    else download(`${labName()}-${stamp()}.png`, await pngFromSvg(svg, 2));
  }

  // A lab file or archive goes up in 4 MB base64 chunks (the API's JSON bodies are small); the last chunk imports it.
  // A lab an older twinax exported as JSON ({ topology }) or a netlab topology ({ file }, its text). Its name is taken there: asked for another, with one ready (row 83).
  async function importTopology(what, folder, name) {
    const path = `${folder === "/" ? "" : folder}/${name}.yaml`;
    let got;
    try { got = await post("/topology/import", { ...what, path: folder, name }); }
    catch (e) {
      if (e.code !== 409) throw e;
      open("prompt", { title: e.message.replace(/\.$/, ""), label: "Name for the imported lab", ok: "Import", value: `${name.slice(0, 55)} copy`, fn: (v) => importTopology(what, folder, v).catch((x) => say(x.message, true)) });
      return;
    }
    if (got.left_out?.length) say(`Not as in the file: ${got.left_out.join("; ")}`, true);
    askLater(`Imported as ${path}.${day0Said(got)}`, { title: "Lab imported", text: `Imported as ${path}.${day0Said(got)} Open it now?`, ok: "Open", fn: () => act("openlab", path) });
  }
  async function uploadLabFile(f, folder) {
    const id = [...crypto.getRandomValues(new Uint8Array(16))].map((b) => b.toString(16).padStart(2, "0")).join("");
    let off = 0, r;
    do {
      const buf = new Uint8Array(await f.slice(off, off + 4 * 1024 * 1024).arrayBuffer());
      let bin = "";
      for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode(...buf.subarray(i, i + 0x8000));
      r = await post("/labs/import", { id, offset: off, data: btoa(bin), last: off + buf.length >= f.size, folder });
      off += buf.length;
    } while (off < f.size);
    if (r.left_out?.length) say(`Not everything in the file could be put in: ${r.left_out.join("; ")}`, true);
    return r.imported;
  }

  let missing = $state(0); const resetting = new Set();   // the labs being reset
  async function checkImages(show) {
    try {
      const r = await get("/lab/images");
      missing = r.missing;
      if (show && r.missing) open("missingimages");
    } catch (e) { /* the badge just stays off */ }
  }

  function pickFile(accept) {
    return new Promise((ok) => {
      const i = document.createElement("input");
      i.type = "file"; i.accept = accept;
      i.onchange = () => ok(i.files?.[0] || null);
      i.click();
    });
  }

  // ---------------------------------------------------------------- what commands do
  // a question that comes after a wait: never over a popup opened meanwhile (it is said in a notice then)
  function askLater(notice, args) {
    const r = askLate(dialog, args, notice);
    dialog = r.dialog;
    if (r.notice) say(r.notice);
  }
  async function act(kind, arg, bad = false) {
    try {
      switch (kind) {
        case "say": say(arg, bad); break;
        case "jobwatch": watchJob(arg); break;
        case "confirm": dialog = { kind: "confirm", args: arg }; break;
        case "theme": setLayout({ theme: typeof arg === "string" ? arg : toggledTheme(layout.theme, prefersDark) }); break;
        case "reload": location.reload(); break;
        case "savepoint": await savepoint(); break;
        case "recorded": { const inv = inverse(lab, arg); if (inv) { history.push(arg, inv); undoTick++; } break; }   // an edit a popup made (a logical-topology cable, F73): Ctrl+Z removes it
        // an undo step may be several ops (a network and the ports that were on it): sent in order
        case "undo": case "redo": { const op = kind === "undo" ? history.undo() : history.redo();
          [].concat(op || []).forEach((o, i) => { const cid = send(o, false); if (cid != null && kind === "redo") history.sent(i, cid, o.op === "link"); });
          undoTick++; break; }
        case "export": {
          const d = await get("/labs/file");
          download(d.name, d.text, "application/yaml");
          break;
        }
        case "import": {
          const into = arg || (labPath ? dirOf(labPath) : "/");     // the folder shown, or the open lab's
          const f = await pickFile(".yaml,.yml,.unl,.virl,.conf,.zip,.tar,.tar.gz,.tgz,.json,application/json");
          if (!f) break;
          if (/\.json$/i.test(f.name)) {
            let topo;
            try { topo = JSON.parse(await f.text()); } catch (e) { topo = null; }
            if (!topo || typeof topo !== "object") { say("This is not a twinax lab file", true); break; }   // never the browser's parser text (C1-10)
            const name = String(topo?.name || f.name.replace(/\.json$/i, "")).replace(/[^A-Za-z0-9_ .+-]+/g, "_");
            await importTopology({ topology: topo }, into, name);
            break;
          }
          if (/\.(ya?ml|virl|conf)$/i.test(f.name) && f.size < 1 << 20) {
            const file = await f.text();
            if (fromOtherTool(file)) {                    // netlab, CML, VIRL, Kathará: made here from its text, what is left out said
              await importTopology({ file }, into, otherToolName(file, f.name));
              break;
            }
          }
          if (f.size > 200 * 1024 * 1024) { say("That file is larger than 200 MB", true); break; }
          const made = await uploadLabFile(f, into);
          const first = made[0];
          askLater(made.length > 1 ? `Imported ${count(made.length, "lab")} (${made.join(", ")})` : `Imported as ${first}`,
            { title: "Lab imported", text: made.length > 1 ? `Imported ${count(made.length, "lab")} (${made.join(", ")}). Open ${first} now?` : `Imported as ${first}. Open it now?`, ok: "Open",
              fn: () => { try { sessionStorage.setItem("twinax.imgcheck", "1"); } catch (e) { /* only skips the images popup */ } act("openlab", first); } });
          break;
        }
        case "missingimages": open("missingimages"); break;
        case "openimages":
          if (arg) try { sessionStorage.setItem("twinax.findimage", arg); } catch (e) { /* the page opens unfiltered */ }
          open("images"); break;
        case "missingcount": { const came = arg < missing; missing = arg; if (came) imageCame(); break; }
        case "imagecame": imageCame(); break;
        case "imagewatch": watchImage(arg); break;
        case "picture": await picture(arg); say(`Picture saved (${arg.toUpperCase()})`); break;
        case "openlab": try {
          if (arg === labPath) { dialog = null; go("lab"); break; }
          await openLab(arg);
          if (!labPath) window.history.replaceState({ home: true }, "", location.href);   // opened from the list of labs: Back returns there (F28)
          window.history.pushState(null, "", labUrl(arg));
          at = pageOf("");
          await switchLab(arg);
        } catch (e) { say(`Could not open the lab: ${e.message}`, true); return e.message; } break;   // the reason, for a popup that waits (New lab)
        case "close":
          window.history.pushState({ home: true }, "", "/");
          at = pageOf("");
          await switchLab(null);
          break;
        case "password": pwOwn = me?.username || null; break;
        case "signout": {
          let status = 0; // no answer at all counts as not signed out
          try { status = (await fetch("/api/auth/logout", { credentials: "same-origin" })).status; } catch (e) { /* status stays 0 */ }
          const why = signOutSays(status);
          if (why) { say(why); break; }
          location.href = "/login"; break;
        }
        case "exportlab": {
          const d = await get(`/labs/file?lab=${encodeURIComponent(arg.path)}`);
          download(d.name, d.text, "application/yaml");
          break;
        }
        case "insert": { shownAs = "topology"; const c = centerWorld(); send({ ...arg, left: Math.round(c.x) - HALF_NET, top: Math.round(c.y) - HALF_NET, visibility: 1 }); break; }
        // drawing tools (F8, GNS3's logic): pick the tool, then click or drag on the canvas where the item goes
        case "text": shownAs = "topology"; linkMode = false; if (spot) { onDraw("text", here(200, 40)); break; } drawMode = "text"; break;
        case "reset": {
          const which = labPath;
          if (resetting.has(which)) { say("The lab is already being reset"); break; }
          resetting.add(which); say("Resetting the lab");
          try { say(resetSaid(await post("/lab/reset", arg))); } finally { resetting.delete(which); }
          break;
        }
        case "draw": shownAs = "topology"; linkMode = false; if (spot) { onDraw(arg, here(160, arg === "line" ? 10 : 90)); break; } drawMode = arg; break;
        case "picture-upload": dialog = { kind: "pictures" }; break;
        case "labdetails": dialog = { kind: "labdetails" }; break;
        case "cable": shownAs = "topology"; drawMode = null; linkMode = !linkMode; break;
        case "adddevice": addDevice(arg); break;
        case "getimage": open("getimage", { tile: arg }); break;          // a palette type whose image is missing (step 7)
        // Saved configs (Lab menu): the selected devices, or every device when none is selected (picked)
        case "exportconfigs": { say("Reading the running configs from the devices"); const r = await post("/configs/export", picked(selection)); say(exportSaid(r), exportBad(r)); break; }
        case "bootfrom": say(bootSaid(await post("/configs/boot", { from: arg, ...picked(selection) }))); break;
        case "deleteconfigs": {
          const which = picked(selection);
          dialog = { kind: "confirm", args: { text: clearAsk(selection), ok: "Delete saved configs", danger: true,
            fn: async () => { try { say(clearedSaid(await post("/configs/clear", which))); } catch (e) { say(e.message, true); } } } };
          break;
        }
        case "importconfigs": dialog = { kind: "panel", args: { group: "configs", tab: "configsets" } }; break;
        case "labshape": setLabShape(arg); break;                                   // Lab > Curved cables (owner 12-02)
        case "locklab": { const cid = send({ op: "set_meta", attrs: { lock: locked ? "0" : "1" } }, false); if (cid != null) sayOnAck.set(cid, locked ? "Lab unlocked" : "Lab locked"); break; }
        // device actions
        case "console": openConsole(arg, "console"); break;
        case "consoles": {                                                          // Lab > Open all consoles (every running device)
          const up = Object.values(lab?.nodes || {}).filter((n) => st?.running?.has(Number(n.id)));
          if (!up.length) { say("No device is running"); break; }
          for (const n of up) await openConsole(n, "console", true);
          break;
        }
        case "terminal": openConsole(arg, "shell"); break;
        case "partconsole": {                                                       // a part of a multi-VM device (brief DEC-C)
          const key = `${arg.id}:part:${arg.part}`;
          if (!consoles.some((c) => c.key === key)) consoles = [...consoles, { key, node: Number(arg.id), name: `${arg.name} ${arg.label}`, mode: "console", part: arg.part }];
          showConsole(key);
          break;
        }
        case "web": {
          say(`Opening ${arg.name}'s web page`);
          const r = await post("/web/node/open", { node: arg.id });
          if (r.url) window.open(r.url, "_blank", "noopener"); else say(r.message || `No web page: ${r.state}`);
          break;
        }
        case "reloadnode": send({ op: "reload", node: arg.id }, false); break;
        case "duplicate": send({ op: "duplicate", node: arg.id }, false); break;
        case "info": selection = [`n:${arg.id}`]; setLayout({ side: true, sideTab: "details" }); break;
        case "locknode": send({ op: "set_node", id: arg.id, attrs: { locked: arg.locked === "1" ? "0" : "1" } }); break;
        case "front": send({ op: "set_node", id: arg.id, attrs: { z: Math.max(0, ...Object.values(lab.nodes).map((n) => Number(n.z) || 0)) + 1 } }); break;
        case "delete": deleteSelection([`n:${arg.id}`]); break;
        // link actions
        case "unlink": send(cutOp(arg)); break;
        case "capture": case "capturewith": {                 // one cable, or { links, filter, seconds } from its popup
          const bad = [], more = kind === "capturewith" ? { ...(arg.filter ? { filter: arg.filter } : {}), ...(arg.seconds ? { seconds: arg.seconds } : {}) } : {};
          for (const l of arg.links || [arg]) {
            const lo = linkObj(runtime, l), label = captureLabel(l);          // the link verb: also for an end on another machine
            if (capturing(l)) continue;                       // pressed twice: one capture, not two of the same cable (row 13)
            try {
              if (lo && runtime?.id) await post(linkPath(runtime.id, lo.id, "capture"), { end: lo.end, label, ...more });
              else await post("/capture/start", { node: l.a.node, iface: l.a.iface, label, ...more });
            } catch (e) { bad.push(`${label}: ${e.message}`); }
          }
          poll();
          if (bad.length && kind === "capturewith") return bad.join(" ");      // its popup keeps the filter typed, with the reason (Duet C-205)
          if (bad.length) say(`Not captured. ${bad.join(" ")}`, true);
          setLayout({ side: true, sideTab: "captures" });
          break;
        }
        case "capstop": {
          const n = Number(arg.a.node), i = Number(arg.a.iface), mine = (await get("/capture")).filter((c) => c.running && (c.id.endsWith(`-${n}-${i}`) || (arg.b.node !== undefined && c.id.endsWith(`-${arg.b.node}-${arg.b.iface}`))) && (!c.lab || !lab?.id || c.lab === lab.id));
          if (!mine.length) { say("This cable is recorded by someone else. Only they or an administrator can stop it.", true); break; }
          for (const c of mine) await post("/capture/stop", { id: c.id });
          poll(); say("Capture stopped");
          break;
        }
        case "liveview":
          if (inDesktop() || prefs().ownTerminal) {           // this computer's Wireshark (the desktop app, or the helper): a one-time link to this capture
            try { location.href = (await post("/l6g/capture/link", { node: arg.a.node, iface: arg.a.iface, lab: labPath })).url; }
            catch (e) { say(e.message, true); }
            break;
          }
          window.open(`/static/term.html?node=${arg.a.node}&mode=capture&iface=${arg.a.iface}&lab=${encodeURIComponent(labPath)}`, "_blank", "width=1000,height=640"); break;
        case "linkstate": {
          const lo = linkObj(runtime, arg.link);
          if (lo && runtime?.id) await post(linkPath(runtime.id, lo.id, arg.up ? "start" : "stop"));
          else await post("/link/state", { node: arg.link.a.node, iface: arg.link.a.iface, up: arg.up });
          poll(); say(arg.up ? "Traffic resumed" : "Traffic stopped: the ports stay up"); break;
        }
        case "linkpull": {
          const lo = linkObj(runtime, arg.link);
          if (!lo || !runtime?.id) { say("Start the lab's devices first"); break; }
          const r = await post(linkPath(runtime.id, lo.id, arg.down ? "disconnect" : "connect"));
          poll(); say(r?.message || (arg.down ? "Cable pulled" : "Cable plugged back")); break;
        }
        default: say(`${kind}: not available`, true);
      }
    } catch (e) { say(e.message || String(e), true); }
  }

  let job = $state("");
  // The end of a save point or restore, told whatever lab is on screen by then, in the name of its own (Duet C-111)
  const watching = new Set();
  async function watchJob(what) {
    const of = labPath;
    if (!of || watching.has(of)) return;
    watching.add(of);
    const here = () => labPath === of, tell = (t, bad) => say(here() ? t : `${labTitle(of)}: ${t}`, bad);
    let missed = 0, seen = false;
    try {
      for (let i = 0; i < 1800; i++) {
        let j;                                              // one lost answer never ends the watch: the job goes on
        try { j = await get(`/snap/jobs?lab=${encodeURIComponent(of)}`); missed = 0; } catch (e) { if (++missed > 30) throw e; await new Promise((r) => setTimeout(r, 1000)); continue; }
        if (!j.running) { if (j.last) tell(j.last.ok ? j.last.message : `${what} failed: ${j.last.message}`, !j.last.ok); else if (seen) tell(`${what} was cut off: the server restarted.`, true); break; }
        seen = true;
        if (here()) job = `${j.label}${j.step ? ` · ${j.step}` : ""}`;
        await new Promise((r) => setTimeout(r, 1000));
      }
    } catch (e) { tell(`${what}: its end is not known. ${e.message}`, true); } finally { watching.delete(of); if (here()) job = ""; }
  }
  onJobEnd((t, bad) => say(t, bad));        // a Save as image or Shrink whose popup was closed says its end here (C2-11)
  async function savepoint() { dialog = { kind: "savepoint" }; }

  // what was a popup and is a page now (rows 50, 85): every command and link that opened it goes there
  const PAGE_OF = { settings: (a) => (a.tab === "cluster" ? ["machines"] : a.tab === "users" ? ["people"] : ["settings", a.tab || ""]), images: (a) => ["images", a.tab || ""], catalogue: () => ["examples"] };
  function open(kind, args = {}) {
    if (kind === "labview") { shownAs = args.view; return; }
    if (kind === "adddevice") { shownAs = "topology"; forList = !!spot; setLayout({ palette: true }); return; }   // the one picker, over the drawing
    if (PAGE_OF[kind]) { dialog = null; if (args.folder) folderFor = args.folder; go(...PAGE_OF[kind](args)); return; }
    loadDialogs();
    if (kind === "quality") args = { ...args, current: linkOf(args.link)?.quality, label: linkLabel(args.link), labId: runtime?.id,
                                     linkObj: linkObj(runtime, args.link), many: args.links?.length > 1 ? args.links.map((l) => ({ link: l, linkObj: linkObj(runtime, l), quality: linkOf(l)?.quality })) : null, names: { a: lab.nodes[String(args.link.a.node)]?.name, b: lab.nodes[String(args.link.b?.node)]?.name } };
    if (kind === "linkstyle") args = { ...args, key: styleKey(args.link), style: styleFor(styles, args.link), labShape };
    if (kind === "saveimage") args = { ...args, labPath };               // two labs have a device 7 each (C2-N3)
    if (kind === "config") args = { ...args, labId: runtime?.id };      // its day-0 files are read by the lab's id (step 7)
    dialog = { kind, args };
  }
  let folderFor = $state("/");                                  // the folder an example lab is made in: the one the list of labs showed
  const capturing = (l) => !!(linkOf(l)?.capturing || (l.b?.node !== undefined && runtime?.links?.find((x) => x.node === Number(l.b.node) && x.iface === Number(l.b.iface))?.capturing));
  const captureLabel = (l) => linkLabel(l);
  const linkLabel = (l) => {
    const n = (id) => lab.nodes[String(id)]?.name, f = (id, i) => lab.nodes[String(id)]?.interfaces?.[String(i)]?.name;
    return `${n(l.a.node)} ${f(l.a.node, l.a.iface)} to ${l.b.node !== undefined ? `${n(l.b.node)} ${f(l.b.node, l.b.iface)}` : lab.networks[String(l.b.network)]?.name}`;
  };

  const ctx = $derived({
    role: labRole, lab, selection, running: st?.running || new Set(), busy: st?.busy || new Set(), layout, locked, links: lks, capturing, labShape, ovs: !!l6fCaps.ovs,
    send: (op) => (op.op === "start" ? startChecked(op) : send(op, !["stop", "wipe", "reload", "duplicate", "add_node"].includes(op.op))), open, act, setLayout,
    canvas: { fitAll: () => canvas?.fitAll(), zoomTo: (k) => canvas?.zoomTo(k), zoomNow: () => view.k }, drawMode,
    // F22: "Open web page" for a device whose type declares a web interface, or one given an address by hand
    webOk: (n) => !!st?.engine?.nodes?.[n?.id]?.web || manualWeb.has(Number(n?.id)),
    linkUp: (l) => stateOf(runtime, l) !== "stopped",
    linkPulled: (l) => stateOf(runtime, l) === "disconnected",
    canUndo: undoTick >= 0 && history.canUndo, canRedo: undoTick >= 0 && history.canRedo, linkMode,
    undoKind: undoTick >= 0 ? history.peek().undo : null, redoKind: undoTick >= 0 ? history.peek().redo : null,
  });

  // a device dropped on the canvas goes where it was dropped; one added from a list or by keyboard goes to the first free
  // spot near the middle of the view, never on top of another (F21; spots just asked for count until they arrive)
  let justAdded = [];
  function addDevice(template, at) {
    const now = Date.now(), w = centerWorld();
    justAdded = justAdded.filter((x) => now - x.at < 3000);
    const c = at || freeSpot([...Object.values(lab?.nodes || {}).map((n) => ({ left: Number(n.left), top: Number(n.top) })), ...justAdded], { left: w.x - 48, top: w.y - 32 });
    if (!at) justAdded.push({ ...c, at: now });
    send({ op: "add_node", template, left: Math.round(c.left), top: Math.round(c.top) }, false);
  }

  onMount(() => {
    addEventListener("popstate", travelled);
    session.unsent = () => client?.unsent || 0;
    // edits drawn while the line was down and not sent yet: a reload or a closed tab asks first (Duet C-104)
    const waiting = (e) => { if (!session.unsent() || asking()) return; e.preventDefault(); e.returnValue = ""; };
    addEventListener("beforeunload", waiting);
    // D6: the test hook exists only when the test proxy marked the page before the app's script ran (tests/devproxy.py)
    if (window.__twinaxTest === 1) window.__twinax = { lab: () => lab, links: () => lks, send: (op) => send(op), selection: () => [...selection],
      errors: () => errors.filter((e) => e.code !== 409), renderMs: null, view: () => view, setView: (v) => (view = v),
      setStyle: (v) => setLayout({ symbols: v }), setTheme: (v) => setLayout({ theme: v }), open: (kind, args) => open(kind, args), close: () => (dialog = null), models: () => models, running: () => [...(st?.running || [])],
      // effects 6 to 8 driven without a device at its wall or a second person: a row's figures, and another user's operation
      effects: { row: (id, fig) => (testRows = { ...testRows, [id]: fig }), clear: () => { testRows = {}; testLinks = {}; },
        link: (key, row) => (testLinks = { ...testLinks, [key]: row }),     // a port's runtime row, e.g. a pulled end VPCS cannot show
        on: () => setLayout({ fx: { ...(layout.fx || {}), ...FX } }),       // every effect switched on, as a new user has them
        event: (m, users) => { if (users) presence = users; noteChange(m); } },
      run: (id, target) => { const c = commands.find((x) => x.id === id); return c ? (c.enabled(ctx, target) === true ? (c.run(ctx, target), true) : c.enabled(ctx, target)) : "no such command"; } };
    start();
    const shares = setInterval(() => me?.username && sharesPoll(), 4000);
    const sweep = setInterval(() => { if (told.list.length) { const l = told.sweep(); if (l.length !== notices.length) notices = l; } }, 500);
    return () => { removeEventListener("popstate", travelled); removeEventListener("beforeunload", waiting); session.unsent = null; clearInterval(sweep); clearInterval(shares); client?.close(); timers.forEach(clearInterval); powerBatches.forEach((b) => clearTimeout(b.timer)); };
  });

  const onNameMove = (kind, id, at) => send({ op: kind === "w" ? "set_network" : "set_node", id, attrs: { name_at: at } });   // a name dragged by hand
  function onMove(items, final, startItems) {
    const g = {}, texts = items.filter((it) => it.kind === "text"), rest = items.filter((it) => it.kind !== "text");
    if (final) for (const t of texts) {
      const old = lab.texts?.[String(t.id)];
      if (old) send({ op: "set_text", id: t.id, data: moveData(old.data, t.left, t.top) }, true, g);
    }
    if (!final) { client?.drag(rest); return; }          // live: drawn by the others only; [] ends it there
    if (!rest.length) return;
    const op = rest.length === 1 ? { op: "move", [rest[0].kind]: rest[0].id, left: rest[0].left, top: rest[0].top } : { op: "move_many", items: rest };
    const starts = startItems.filter((it) => it.kind !== "t");
    const kindOf = (it) => (it.kind === "n" ? "node" : "network");
    const inv = starts.length === 1
      ? { op: "move", [kindOf(starts[0])]: starts[0].id, left: starts[0].left, top: starts[0].top }
      : { op: "move_many", items: starts.map((it) => ({ kind: kindOf(it), id: it.id, left: it.left, top: it.top })) };
    const cid = client?.send(op);
    client?.drag([]);                                     // after the op: the others draw the stored place, no jump back
    history.push(op, inv, cid, g); undoTick++;
  }

  function onLink(a, b) {
    if (a.serial || b.serial) {                           // a serial cable: two serial ports, no network (brief L6f)
      if (b.network !== undefined || !(a.serial && b.serial)) { say("A serial port is cabled to another serial port", true); return; }
      const end = (e) => ({ node: e.node, iface: e.iface, iface_name: e.iface_name });
      send({ op: "serial_link", a: end(a), b: end(b) });
      return;
    }
    if (b.network !== undefined) send({ op: "attach", node: a.node, iface: a.iface, iface_name: a.iface_name, network: b.network });
    else send({ op: "link", a, b });
  }

  function onOpenItem(item) {
    if (item.text) {
      // a text or a shape opens its own Style dialog (F8); one this app cannot read exactly is moved and deleted, never
      // rewritten (a shape once came back from the text editor as text: F5)
      const t = item.text, it = readItem(t.data);
      if (!it) { say("This drawing was made with another tool: it can be moved or deleted here, not edited."); return; }
      dialog = { kind: "shape", args: { id: t.id, item: it } };
    } else openConsole(item);
  }

  // a drawing drawn on the canvas: a shape is added at once; a text first asks for its words (F8). The tool is put down.
  const here = (width, height) => ({ left: spot.x, top: spot.y, width, height });      // a drawing asked for from the empty spot's menu
  function onDraw(kind, box) {
    drawMode = null;
    const z = Math.min(ABOVE - 1, Math.max(999, ...Object.values(lab.texts || {}).map((t) => readItem(t.data)?.z ?? 0).filter((v) => v < ABOVE)) + 1);
    const it = newItem(kind, box, z);
    if (kind === "text") { dialog = { kind: "shape", args: { id: null, item: it } }; return; }
    addDrawing(it);
  }
  function addDrawing(it) {
    const id = Math.max(0, ...Object.keys(lab.texts || {}).map(Number)) + 1;
    send({ op: "add_text", name: `${it.kind} ${id}`, type: storedType(it.kind), data: writeItem(id, it) });
  }

  function onMenu(scope, target, e) {
    if (scope === "canvas") {
      spot = target; forList = false;
      menu = { items: HERE.map((id) => commands.find((c) => c.id === id)).concat(commands.filter((c) => c.id === "insert.ovs")).map((c) => ({ ...c, group: 1 })), target, x: e.clientX, y: e.clientY };
    } else if (scope === "node") { const on = e.currentTarget?.closest?.("[data-node]")?.getBoundingClientRect(); menu = { scope, items: commands.filter((c) => c.scope === "node"), target, x: e.clientX, y: e.clientY, beside: on ? { left: on.left, right: on.right } : null }; }
    else if (scope === "link") menu = { scope, items: commands.filter((c) => c.scope === "link"), target, x: e.clientX, y: e.clientY };
    else if (scope === "network") menu = { scope, items: [{ id: "network.delete", label: `Delete ${netWord(target)}`, group: 1, enabled: (c) => (c.role === "user" ? "your role can run labs but not change them" : true), run: () => deleteSelection([`w:${target.id}`]) }], target, x: e.clientX, y: e.clientY };
    else if (scope === "text") { const it = readItem(target.data); menu = { scope, items: [
      ...(it ? [{ id: "text.edit", label: it.kind === "text" ? "Edit text" : "Style", group: 1, enabled: (c) => (c.role === "user" ? "your role can run labs but not change them" : true), run: () => onOpenItem({ text: target }) }] : []),
      ...(it ? [{ id: "text.layer", label: it.z >= ABOVE ? "Send behind devices" : "Bring in front of devices", group: 1, enabled: (c) => (c.role === "user" ? "your role can run labs but not change them" : true),
                 run: () => send({ op: "set_text", id: target.id, data: writeItem(target.id, { ...it, z: it.z >= ABOVE ? 1000 : ABOVE }) }) }] : []),
      { id: "text.delete", label: "Delete", group: 2, enabled: (c) => (c.role === "user" ? "your role can run labs but not change them" : true), run: () => deleteSelection([`t:${target.id}`]) }], target, x: e.clientX, y: e.clientY }; }
  }

  // reaching a command that opens a popup loads its data first, so the popup opens filled
  const WARM = { "lab.configs": "configs", "lab.history": "history", "lab.groups": "schedule", "lab.timer": "schedule", "lab.checks": "checks", "tools.automation": "automation", "tools.browser": "web", "tools.status": "status" };
  function warm(c) {
    if (WARM[c.id]) prefetch(labPath, WARM[c.id]);
    else if (c.id === "tools.settings") prefetch(null, "settings");
    else if (c.id === "tools.images") prefetchStore();
  }
  function runCommand(id) { const c = commands.find((x) => x.id === id); if (c && c.enabled(ctx) === true) c.run(ctx); }

  function selectedNodes() { return selection.filter((k) => k.startsWith("n:")).map((k) => Number(k.slice(2))); }

  const deleting = once();
  function deleteSelection(keys = selection) {
    if (!keys.length) return;
    if (labRole === "user") { say(labLevel ? "You can run this lab, not change it" : "Your role can run labs but not change them"); return; }
    const ops = keys.map((k) => {
      const [t, id] = [k.slice(0, 1), k.slice(2)];
      if (t === "n") return { op: "delete_node", id: Number(id) };
      if (t === "w") return { op: "delete_network", id: Number(id) };
      if (t === "t") return { op: "delete_text", id: Number(id) };
      const l = lks.find((x) => x.id === id);
      return l ? cutOp(l) : null;
    }).filter(Boolean);
    if (!ops.length) return;
    const run = () => { const g = {}; for (const op of ops) send(op, true, g); selection = selection.filter((k) => !keys.includes(k)); };
    const one = ops[0], drawn = (id) => (readItem(lab.texts?.[String(id)]?.data)?.kind === "text" ? "this text" : "this drawing");
    const what = ops.length > 1 ? `${ops.length} items` : one.op === "delete_node" ? lab.nodes[String(one.id)]?.name : one.op === "delete_text" ? drawn(one.id)
      : one.op === "delete_network" ? lab.networks[String(one.id)]?.name || "this switch" : "this cable";
    // what it disconnects: the cables of the devices and networks that go (a network can hold several devices)
    const gone = new Set(ops.filter((o) => o.op === "delete_node").map((o) => Number(o.id))), nets = new Set(ops.filter((o) => o.op === "delete_network").map((o) => Number(o.id)));
    const cut = lks.filter((l) => gone.has(Number(l.a.node)) || gone.has(Number(l.b.node)) || nets.has(Number(l.b.network))).length;
    // Ctrl+Z is promised only when every op has an exact inverse in the history (a device's disk cannot come back)
    const undoable = ops.every((o) => inverse(lab, o));
    if (!what) { say("This device is no longer in the lab.", true); return; }
    if (!deleting.enter()) return;                              // the question is already on its way: a second press adds nothing
    const mine = visit;
    const open = (lose = "") => {
      deleting.leave();
      if (mine !== visit) return;                              // another lab was opened meanwhile: its device with that number is not the one meant
      const text =[gone.size ? `${gone.size > 1 ? "The devices lose" : "It loses"} its disk and startup config.` : "", lose,
        cut ? `${cut} cable${cut > 1 ? "s are" : " is"} disconnected.` : "",
        undoable ? "Ctrl+Z brings it back." : "This cannot be undone."].filter(Boolean).join(" ");
      askLater("", { title: `Delete ${what}?`, text, ok: "Delete", danger: true, fn: run });   // a popup opened meanwhile stays: no question over it
    };
    // the save points that hold a deleted device lose it too: said here, opened filled (final review 12-09, Opus 1); a slow
    // server gets 1.5 s, then the question opens without that sentence (audit C1-05)
    if (gone.size) get("/snap/points", { signal: AbortSignal.timeout(1500) }).then((pts) => open(pointsLose(pts, gone))).catch(() => open());
    else open();
  }

  function keydown(e) {
    if (dialog || menu) { if (e.key === "Escape") menu = null; return; }
    if (document.querySelector("dialog[open]")) return;         // a part's own popup is in front, its focus lost to the page (a button gone grey): the keys are the popup's
    const t = e.target;
    if (t?.closest?.("[data-guest-keys], .xterm")) return;     // typed on a device's screen or console: the guest's key, never a shortcut of ours
    // the only shortcuts twinax takes: Ctrl+K for the search (in a lab and on the list of labs), Ctrl+Z / Ctrl+Y (Ctrl+Shift+Z) for
    // undo and redo, Delete (asks first), Escape
    if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "k" && !at.page) {
      const field = document.querySelector(labPath ? "[data-find] input" : "[data-find-lab]");
      if (field) { e.preventDefault(); field.focus(); field.select(); }
      return;
    }
    if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;
    if (at.page || !lab) return;                                // another page is in front: nothing of the lab is deleted from there
    if ((e.ctrlKey || e.metaKey) && !e.altKey) {
      const k = e.key.toLowerCase();
      const id = k === "z" && !e.shiftKey ? "edit.undo" : k === "y" || (k === "z" && e.shiftKey) ? "edit.redo" : null;
      if (id) { e.preventDefault(); runCommand(id); }          // the same command as the button (D2)
      return;
    }
    if (e.altKey) return;
    if (e.key === "Delete") { e.preventDefault(); deleteSelection(); }
    else if (e.key === "Escape") { if (canvas?.cancel()) return; if (drawMode || linkMode) { drawMode = null; linkMode = false; return; } selection = []; }
  }
</script>

<svelte:document onkeydown={keydown} onclickcapture={clicked} ondblclickcapture={clicked} onpointerdown={(e) => { if (menu && !e.target.closest?.("[data-menu]")) menu = null; }}
                 onpointerdowncapture={(e) => { pressed(e); if (!layout.palette || e.target.closest?.(".palette, [data-tool=devices], dialog, .ds-toasts")) return; if (!layout.pinned || over()) setLayout({ palette: false }); else if (!e.target.closest?.("[data-menu]")) spot = null; }} />   <!-- before the drawing keeps the press to itself -->

<div class="shell">
  <Rail page={at.page || "labs"} {me} dark={shownTheme === "dark"} {commands} {ctx} onGo={(p) => go(p)} onTheme={() => act("theme")} />
  <main class="front">
    {#if error}<div class="cannot"><Message tone="bad">{error}</Message></div>
    {:else if labPath || (opening && !settled)}
      <!-- the lab stays in the page, connected and at its size, while another page is in front -->
      <div class="lab" class:behind={!!at.page} inert={!!at.page} style="{layout.sheetWidth ? `--side:${layout.sheetWidth}px` : ''}">
        <TopBar {commands} {ctx} hasLab={!!lab} name={lab?.name || (labPath || opening || "").split("/").pop().replace(/\.yaml$/, "")} {up} total={Object.keys(lab?.nodes || {}).length} failed={down} onWarm={warm}
                typeOf={(n) => templateLabel(n.template, devices, n.image)} onHome={() => act("close")} onDevice={(n) => { selection = [`n:${n.id}`]; shownAs = shownAs === "cables" ? "topology" : shownAs; canvas?.reveal(n.id); onPick(`n:${n.id}`); }} />
        <DrawTools {commands} {ctx} ready={!!lab} palette={layout.palette} pinned={layout.pinned} {shownAs} counts={lab ? { devices: Object.keys(lab.nodes || {}).length, cables: lks.length } : {}} zoom={view.k} onWarm={warm}
                onPalette={() => { if (shownAs !== "topology") { shownAs = "topology"; setLayout({ palette: true }); } else setLayout({ palette: !layout.palette, pinned: false }); }} onSelectTool={() => { linkMode = false; drawMode = null; if (layout.palette && (!layout.pinned || over())) setLayout({ palette: false }); }} />
        <div class="bench" class:wide={!layout.side}>
          <div class="stage">
            <div class="center" class:pinned={layout.palette && layout.pinned} data-pane="canvas">
              {#if lab}
                <!-- under a list the drawing and its tools take no focus and no press -->
                <div class="drawing" inert={shownAs !== "topology"}>
                {#if layout.palette}<div class="palette"><Devices {devices} blocked={canAdd()} {over} pinned={layout.pinned} onPin={() => setLayout({ pinned: !layout.pinned })} onAdd={(t) => addDevice(t)} onTemplates={() => open("images", { tab: "templates" })} onGet={(t) => open("getimage", { tile: t })} onClose={() => setLayout({ palette: false, pinned: false })} /></div>{/if}
                <div class="sheet">
                <Canvas bind:this={canvas} bind:view dark={shownTheme === "dark"} {lab} {remotePos} links={lks} running={st.running} busy={st.busy} doing={st.doing} {selection} {linkMode} {drawMode} {styles} {labShape} {onBend}
                        showLabels={layout.labels} showGrid={layout.grid} snapOn={layout.snap}
                        symbolStyle={styleOf(layout.symbols)} {packs} {models} fx={{ ...FX, ...(layout.fx || {}), quality: (layout.fx?.quality ?? true) && layout.badges !== false }}
                        {rtLinks} {traffic} {boots} {ports} {mem} {news} {marks} {booting} failed={st?.failed || new Set()} failWhy={st?.failWhy || {}} unavailable={st?.unavailable || {}} states={st?.states || {}}
                        onSelect={(k) => (selection = k)} {onPick} {onMove} onNameMove={labRole === "user" ? null : onNameMove} {onLink} onDrop={(t, p) => addDevice(t, p)} onOpen={onOpenItem} {onMenu}
                        {onDraw} onTextChange={(id, data) => send({ op: "set_text", id, data })} />
                </div>
                </div>
                <!-- keyed: each view starts with its own search, order and place (a kept order read the other view's rows) -->
                {#if shownAs !== "topology"}{#key shownAs}<LabList what={shownAs} {lab} links={lks} {live} {rows} {runtime} running={st.running} late={st.serialLate} {devices} placement={st.placement || {}} machines={st.engine?.machines || null} {selection} {commands} {ctx}
                    onSelect={(k) => (selection = k)} {onPick} {onMenu} onConsole={async (ns) => { for (const n of ns) await openConsole(n, "console", ns.length > 1); }} />{/key}{/if}
              {:else if cut}<div class="cannot" data-not-loaded><Message tone="bad">The lab could not be loaded: the server does not answer. Trying again.</Message></div>
              {/if}
            </div>
            <!-- closed, the line comes back for as long as it has something to say: devices starting, a failure, the connection -->
            {#if layout.status !== false || powerProgress || job || missing || st?.unsaved || ((st || cut) && !online)}<StatusBar unsaved={st?.unsaved || ""} kept={layout.status !== false} onClose={() => setLayout({ status: false })} counts={st?.engine ? stateCounts(st) : null} pending={st?.pending.length || 0} online={online || (!st && !cut)} {presence} me={me?.username} {host} {job} {powerProgress} {missing} onMissing={() => open("missingimages")}
                       onProgressClose={closeProgress} onStatus={() => open("panel", { group: "status" })} onStatusWarm={() => prefetch(labPath, "status")} />{/if}
          </div>
          {#if lab}
            <Side {lab} {labPath} {commands} {ctx} links={lks} running={st.running} {live} placement={st.placement || {}} machines={st.engine?.machines || null} engine={st.engine || null} pins={st.pins || {}} {selection} {runtime} {rows}
                  symbolStyle={STYLE_OK.has(layout.symbols) ? layout.symbols : "icons"} {models} {devices} catOf={category} {layout} {setLayout} {consoles} active={activeConsole} {asked} {online} {log} {linkLabel} {act}
                  onActive={showConsole} onCloseConsole={closeConsole} onSelect={(k) => { selection = k; if (k[0]?.startsWith("n:")) canvas?.reveal(k[0].slice(2)); }} {openConsole}
                  onAction={(k, item) => (k === "quality" ? open("quality", { link: item }) : k === "start" ? startChecked({ op: "start", node: item.id }) : k === "stop" ? send({ op: k, node: item.id }, false) : act(k, item))} />
          {/if}
        </div>
      </div>
    {:else if settled && me && !at.page}
      <Home me={me.username} role={me.role} status={boot} {ctx} bind:folder={folderFor} {open} {act} {say} />
    {/if}
    {#if at.page && me}
      <div class="page">{#if Pages}<Pages page={at.page} tab={at.tab} role={me.role} me={me.username} folder={folderFor} labName={labPath ? lab?.name || "the lab" : ""} {layout} theme={shownTheme} {act} {open} {setLayout} onTab={(t) => go(at.page, t)} onBack={() => go("lab")} />{/if}</div>
    {/if}
  </main>
</div>

<Toasts items={notices} onclose={unsay} onhold={(on) => told.hold(on)} />
{#if menu}<Menu items={menu.items} {ctx} target={menu.target} x={menu.x} y={menu.y} beside={menu.beside} fixed onDone={() => (menu = null)} />{/if}
<!-- everything the app asked while the default password was set was refused (CB-08 gate): it loads again, whole -->
{#if firstPw}<FirstPassword user={firstPw} ondone={() => { firstPw = null; location.reload(); }} />{/if}
{#if pwOwn}<FirstPassword user={pwOwn} forced={false} ondone={() => { pwOwn = null; say("Password changed"); }} oncancel={() => (pwOwn = null)} />{/if}
{#if Dialogs}<Dialogs {dialog} {lab} {live} {labPath} {models} {loadModels} me={me?.username} role={labRole} canEdit={me?.role !== "user"} theme={shownTheme} {devices} {layout} presets={PRESETS}
         send={(op) => send(op)} {sendWait} {act} {setLayout} onClose={() => { const k = dialog?.kind, g = dialog?.args?.group; dialog = null; if (k === "quality") poll(); if (g === "web") readWeb(); }} />{/if}
<!-- (a quality popup that closes asks the lab again: the Cables list showed the new values one poll, up to 3 s, late) -->

<style>
  .shell { display: flex; height: 100%; }
  .front { flex: 1; min-width: 0; position: relative; display: flex; flex-direction: column; background: var(--bg); }
  .lab { position: absolute; inset: 0; display: flex; flex-direction: column; } .lab.behind { visibility: hidden; }
  .page { position: absolute; inset: 0; display: flex; flex-direction: column; background: var(--bg); }
  .bench { flex: 1; min-height: 0; display: grid; grid-template: minmax(0, 1fr) / minmax(0, 1fr) min(var(--side, 420px), calc(100% - 420px)); } .bench.wide { grid-template-columns: minmax(0, 1fr); }
  .stage { min-width: 0; min-height: 0; display: flex; flex-direction: column; } .center { flex: 1; position: relative; min-width: 0; min-height: 0; background: var(--canvas); overflow: hidden; container: stage / inline-size; }
  .drawing, .sheet { display: contents; }
  .palette { position: absolute; left: var(--sp-3); top: var(--sp-3); bottom: var(--sp-3); z-index: 6; }
  .pinned .palette { width: min(328px, 94cqw); }
  @container stage (width >= 760px) { .pinned .palette { left: 0; top: 0; bottom: 0; } .pinned .sheet { display: block; position: absolute; inset: 0 0 0 328px; } }   /* pinned: beside the drawing, never over it; with no room for both it lies over it and closes as an unpinned one */
  .cannot { padding: var(--sp-4); }
</style>
