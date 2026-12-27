<script>
  // One device console: xterm.js over the terminal WebSocket (the device's own console port, typed as-is), under the strip that
  // says whose it is and how it stands (ConsoleBar). A device that does not run shows what to do, not an error in the terminal.
  import { onMount, untrack } from "svelte";
  import ConsoleBar from "./ConsoleBar.svelte";
  import Told from "./Told.svelte";
  import Message from "./ds/Message.svelte";
  import Menu from "./Menu.svelte";
  import { TERM_SCHEMES, THEME_ANSI } from "./lib/consoles.js";
  import { loadXterm } from "./lib/xterm.js";
  import { copyPlain } from "./lib/copy.js";
  import { feeder, answered } from "./lib/paste.js";
  import { LABEL, TONE } from "./lib/devstate.js";
  import { post } from "./lib/api.js";
  import { i_copy as Copy, i_clipboard_paste as Paste } from "./lib/lucide.js";

  // share = {ticket, write, owner}: someone else's console, shared with me. dev = the device's state (lib/devstate.js), null when
  // it is not known; online = the page's own connection to the server. part: a multi-VM device's part (brief DEC-C).
  let { node, mode = "console", part = "", lab = null, active = true, name = "", share = null, dev = null, online = true, told = {}, alone = false, grab = 0, tabs = null, more = null } = $props();
  const readOnly = $derived(!!share && !share.write);
  const up = $derived(!dev || ["running", "booting"].includes(dev.name));
  let box = $state(null), link = $state("connecting"), said = $state(""), note = $state(""), picked = $state(false), ready = $state(false);
  let term, fit, ws = null, ro, feed, turn = 0;
  const chip = $derived(!online ? ["warn", "Reconnecting"] : !up ? [TONE[dev.name], LABEL[dev.name]] : link === "on" ? (share ? ["ok", share.write ? `${share.owner}'s, you can type` : `${share.owner}'s, view only`] : ["ok", dev?.name === "booting" ? "Booting" : "Connected"])
    : link === "connecting" ? ["neutral", "Connecting"] : ["warn", share ? "Sharing ended" : "Disconnected"]);

  // the line was lost and is back: this console's own channel may be dead without a word, so it is opened anew. No Enter goes
  // with it: a half-typed command must not run by itself.
  let wasLost = false;
  $effect(() => {
    if (!online) { wasLost = true; return; }
    if (!wasLost) return;
    wasLost = false;
    untrack(() => {
      if (!ready || !up || share) return;
      const old = ws;
      ws = null; old?.close(); cutPaste(); term.reset(); connect(false);
    });
  });

  async function connect(enter = true) {
    const mine = ++turn;
    link = "connecting"; said = "";
    const q = new URLSearchParams({ node: String(node), mode });
    if (part) q.set("part", part);
    if (lab) q.set("lab", lab);
    if (share) q.set("share", share.ticket);      // single use: a shared console cannot be re-joined, ask for a new share
    else {
      try { q.set("ticket", (await post("/console/ticket", { node })).ticket); }
      catch (e) { if (mine === turn) { link = "off"; said = e.message; } return; }
    }
    if (mine !== turn) return;                    // closed, or connected anew, while the ticket came
    const sock = new WebSocket(`${location.protocol === "https:" ? "wss:" : "ws:"}//${location.host}/api/twinax/term${part ? "/part" : ""}?${q}`);
    ws = sock;
    sock.binaryType = "arraybuffer";
    sock.onopen = () => {
      if (ws !== sock) return;
      link = "on";
      if (share) return;
      sock.send(JSON.stringify({ resize: [term.cols, term.rows] }));
      // Enter brings the prompt of a console that has nothing to show, and only there: the device's line is everyone's, and an
      // Enter at every opening ran what somebody else was still typing
      const opened = performance.now();
      if (enter && mode === "console") setTimeout(() => { if (ws === sock && outAt < opened) sock.send(new TextEncoder().encode("\r")); }, 800);
    };
    // what the device prints comes as bytes; the server's own words come as text and are shown as page text (row 2)
    sock.onmessage = (e) => {
      if (ws !== sock) return;
      if (typeof e.data !== "string") { outAt = performance.now(); term.write(new Uint8Array(e.data)); return; }
      try { said = JSON.parse(e.data).error || said; } catch (err) { term.write(e.data); }
    };
    sock.onclose = () => { if (ws === sock) { ws = null; link = "off"; cutPaste(); } };
  }
  let cut = $state("");                                      // stays until the next paste: the config on the device is half typed
  function cutPaste() { const at = feed?.end(); if (at) cut = `The connection dropped: the paste stopped at line ${at[0]} of ${at[1]}. Look at the device before you paste the rest.`; }
  const send = (d) => { if (ws?.readyState === 1) ws.send(new TextEncoder().encode(d)); };
  // a pasted line waits until the device answered the last one (lib/paste.js answered): one round trip a line
  let outAt = 0;
  const paced = answered(() => outAt);
  async function copy() {
    const t = term.getSelection();
    if (!t) return;
    note = (await copyPlain(t)) ? "Copied" : "The browser refused the clipboard";
    term.clearSelection(); term.focus();
  }
  async function paste() {
    let t = "";
    try { t = await navigator.clipboard.readText(); } catch (e) { note = "Press Ctrl+V to paste"; term.focus(); return; }   // plain http, or not allowed: the keys always work
    term.paste(t); term.focus();
  }
  // Ctrl+C copies what is selected and interrupts when nothing is; Ctrl+V pastes (the browser hands the text to the terminal)
  function keys(e) {
    if (e.type !== "keydown" || !e.ctrlKey || e.altKey || e.metaKey) return true;
    const k = /^[a-z]$/i.test(e.key) ? e.key.toLowerCase() : { KeyC: "c", KeyV: "v" }[e.code] || "";       // by place on an Arabic or Greek layout (Duet C-501)
    if (k === "c" && (e.shiftKey || term.hasSelection())) { e.preventDefault(); copy(); return false; }
    return !(k === "v");
  }
  $effect(() => { if (!note) return; const t = setTimeout(() => (note = ""), 4000); return () => clearTimeout(t); });
  // a right click offers the same two (row 94); taken before xterm, whose own right click only moves its hidden text field
  let menu = $state(null);
  const MENU = [
    { id: "console.copy", label: "Copy", icon: "copy", group: 1, enabled: () => (picked ? true : "Select text in the console first"), run: () => copy() },
    { id: "console.paste", label: "Paste", icon: "clipboard-paste", group: 1, enabled: () => (readOnly ? "You can only watch this console" : link === "on" ? true : "The console is not connected"), run: () => paste() },
  ];
  function onMenu(e) { if (!ready) return; e.preventDefault(); e.stopPropagation(); menu = { x: e.clientX, y: e.clientY }; }

  onMount(() => {
    let dead = false, again = null;
    const draw = () => loadXterm().then(async ({ Terminal, FitAddon }) => {
      if (dead) return;
      said = "";
      const css = getComputedStyle(document.documentElement);
      let p = {};
      try { p = JSON.parse(localStorage.getItem("twinax.prefs") || "{}"); } catch (e) { /* defaults */ }
      const scheme = TERM_SCHEMES[p.termScheme] || { background: css.getPropertyValue("--term-bg").trim(), foreground: css.getPropertyValue("--term-text").trim(), ...THEME_ANSI };
      // xterm measures its cells once: load the console font first, but never wait more than 1.5 s for it
      try { await Promise.race([document.fonts?.load?.(`${Number(p.termFont) || 13}px 'JetBrains Mono'`), new Promise((r) => setTimeout(r, 1500))]); } catch (e) { /* fallback font */ }
      if (dead) return;
      term = new Terminal({ cursorBlink: true, fontSize: Number(p.termFont) || 13, fontFamily: "'JetBrains Mono', ui-monospace, Menlo, Consolas, monospace",
        theme: scheme, scrollback: 5000 });
      fit = new FitAddon();
      term.loadAddon(fit);
      term.open(box);
      refit();
      if (window.__twinaxTest === 1) window.__twinaxTerms = { ...(window.__twinaxTerms || {}), [node]: term };   // D6: test pages only
      feed = feeder(send, paced);
      term.attachCustomKeyEventHandler(keys);
      term.onSelectionChange(() => (picked = term.hasSelection()));
      term.onData((d) => {
        if (readOnly) return;
        if (cut && d.length > 1) cut = "";
        if (ws?.readyState === 1) feed(d);
        else if (d === "\r" && up && !share && link === "off") connect();
      });
      term.onResize((s) => { if (ws?.readyState === 1) ws.send(JSON.stringify({ resize: [s.cols, s.rows] })); });
      ro = new ResizeObserver(refit);
      ro.observe(box);
      ready = true;
    }).catch((e) => { if (dead) return; link = "off"; said = e.message; if (!term) again = setTimeout(draw, 3000); });      // the server was restarting: asked again until it answers (Duet C-510)
    draw();
    return () => {
      dead = true; clearTimeout(again); turn++; ro?.disconnect(); ws?.close(); term?.dispose();
      if (window.__twinaxTerms?.[node] === term) delete window.__twinaxTerms[node];
    };
  });
  // a hidden pane has no size: measured then, the device would be told its screen is two columns wide
  function refit() { if (box?.offsetWidth > 40 && box.offsetHeight > 20) try { fit.fit(); } catch (e) { /* not drawn yet */ } }
  // connected as soon as the device runs, again when it was started again (its old connection ended with it)
  let was = false;
  $effect(() => { const now = ready && up; if (now && !was && !ws) connect(); was = now; });
  $effect(() => { if (active && ready) setTimeout(refit, 0); });
  // the keyboard goes to it only when somebody opened or pressed it (App.svelte showConsole)
  let given = 0;
  $effect(() => { if (ready && grab && grab !== given) { given = grab; if (active) setTimeout(() => { if (!document.activeElement?.closest?.("input, textarea, select") || document.activeElement.closest(".xterm")) term?.focus(); }, 0); } });
</script>

<div class="console">
  <ConsoleBar {node} {name} {alone} {mode} tone={chip[0]} word={chip[1]} note={note || (ready && up && link === "off" && !share ? "Press Enter to connect again" : "")}
              sharing={!share && !part} recording={!share && !part} onback={() => term?.focus()} {tabs} {more}>
    <button class="ds-btn s quiet" data-copy aria-label="Copy" disabled={!picked} title={picked ? "Copy the selected text" : "Select text in the console first"} onclick={copy}><Copy size={16} /><span class="w">Copy</span></button>
    {#if !readOnly}<button class="ds-btn s quiet" data-paste aria-label="Paste" title="Paste" disabled={link !== "on"} onclick={paste}><Paste size={16} /><span class="w">Paste</span></button>{/if}
  </ConsoleBar>
  {#if said || cut}<div class="said"><Message tone={said ? "bad" : "warn"}>{said || cut}</Message></div>{/if}
  <div class="term" class:gone={!up} class:low={!!(said || cut)} bind:this={box} oncontextmenucapture={onMenu}></div>
  {#if !up}<div class="instead"><Told name={name || "This device"} state={dev} {...told} /></div>{/if}
</div>
{#if menu}<Menu items={MENU} ctx={{}} x={menu.x} y={menu.y} fixed onDone={() => { menu = null; term?.focus(); }} />{/if}
<svelte:document onpointerdowncapture={(e) => { if (menu && !e.target.closest?.("[data-menu]")) menu = null; }} />

<style>
  .console { position: relative; height: 100%; background: var(--term-bg); }
  .term { position: absolute; inset: calc(var(--strip, 34px) + 4px) 6px 4px 10px; } .term.gone { visibility: hidden; } .term.low { top: calc(var(--strip, 34px) + 50px); }
  .said { position: absolute; inset: var(--strip, 34px) 0 auto 0; z-index: 1; background: var(--panel); }
  .instead { position: absolute; inset: var(--strip, 34px) 0 0 0; background: var(--panel); overflow: auto; }
</style>
