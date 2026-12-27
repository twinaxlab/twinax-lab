<script>
  // One device's graphical console: its screen (VNC, twinax's own client in lib/l6b-rfb.js) and, for a device whose
  // console is a remote desktop, the guest's own RDP session. Same door as a text console: a one-time ticket, then the
  // terminal WebSocket (mode=screen or mode=rdp).
  import Message from "./ds/Message.svelte";
  import Dialog from "./ds/Dialog.svelte";
  import Field from "./ds/Field.svelte";
  import ConsoleBar from "./ConsoleBar.svelte";
  import Told from "./Told.svelte";
  import { LABEL, TONE } from "./lib/devstate.js";
  import { onMount, tick, untrack } from "svelte";
  import { get, post } from "./lib/api.js";
  import { screenEnd } from "./lib/consoles.js";
  import { Rfb } from "./lib/l6b-rfb.js";
  import { Keys, buttonMask, wheel } from "./lib/l6b-keys.js";
  import { loadRdp, whenReady, rdpProblem, rdpSize } from "./lib/l6b-rdp.js";
  import { i_x as X } from "./lib/lucide.js";
  import { i_refresh_cw as RefreshCw } from "./lib/lucide.js";
  import { i_monitor as Monitor } from "./lib/lucide.js";
  import { i_app_window as AppWindow } from "./lib/lucide.js";
  import { i_external_link as ExternalLink, i_maximize as Maximize, i_scan as Scan } from "./lib/lucide.js";
  import { i_clipboard_paste as Paste } from "./lib/lucide.js";

  // kind: the device's console ("vnc", "spice" or "rdp"); share = {ticket, write, owner}: someone else's screen, shared with me
  let { node, kind = "vnc", lab = null, active = true, name = "", share = null, dev = null, online = true, told = {}, alone = false, grab = 0, tabs = null, more = null } = $props();
  const up = $derived(!dev || ["running", "booting"].includes(dev.name));
  let natural = $state(false), root = $state(null);          // Fit (the picture fills the pane, larger too) or its own size (row 77)
  const readOnly = $derived(!!share && !share.write);
  const wsBase = `${location.protocol === "https:" ? "wss:" : "ws:"}//${location.host}/api/twinax/term`;
  // svelte-ignore state_referenced_locally (a pane is one device's, for as long as it is open)
  let view = $state(kind === "rdp" && !share ? "rdp" : "screen");
  let box = $state(null), canvas = $state(null);
  let status = $state(""), live = $state(false), size = $state(null);
  // the screen viewer starts when the Screen view is first shown: for a remote-desktop device it began behind the sign-in
  // form, failed again and again, and put its "Connecting / Disconnected" over the form (audit 12-08, M25)
  let asked = false;
  let ws = null, rfb = null, keys = null, ctx = null, ro = null, held = 0, move = null, frame = 0;
  let again = 0, tries = 0;                            // the reconnect timer, and its tries since the picture last came

  // ---- the screen
  const surface = {
    resize(w, h) { canvas.width = w; canvas.height = h; size = { w, h }; fit(); },
    blit(x, y, w, h, rgba) { ctx.putImageData(new ImageData(rgba, w, h), x, y); },
    copy(sx, sy, x, y, w, h) { ctx.drawImage(canvas, sx, sy, w, h, x, y, w, h); },
    cursor(rgba, w, h, hx, hy) {                       // the guest's own pointer picture replaces the browser's arrow
      if (!w || !h) { canvas.style.cursor = "none"; return; }
      const c = document.createElement("canvas");
      c.width = w; c.height = h;
      c.getContext("2d").putImageData(new ImageData(rgba, w, h), 0, 0);
      canvas.style.cursor = `url(${c.toDataURL()}) ${hx} ${hy}, default`;
    },
  };

  function fit() {
    if (!size || !box || !canvas) return;
    const s = natural ? 1 : Math.min(box.clientWidth / size.w, box.clientHeight / size.h) || 1;
    canvas.style.width = `${Math.max(1, Math.floor(size.w * s))}px`;
    canvas.style.height = `${Math.max(1, Math.floor(size.h * s))}px`;
  }

  function full() { if (document.fullscreenElement) document.exitFullscreen(); else root?.requestFullscreen?.().catch(() => (status = "The browser did not allow full screen")); }
  $effect(() => { natural; fit(); });

  // `gen` grows at every connect and at the pane's end: a connect whose ticket comes back after the pane closed (or after
  // a newer connect) opens nothing and arms no retry (Codex part 3, C15: a closed tab kept a session connected or
  // reconnecting with no viewer)
  let gen = 0, ended = false;
  async function connect() {
    if (ended) return;
    disconnect();
    const mine = ++gen;
    status = "Connecting"; live = false;
    const q = new URLSearchParams({ node: String(node), mode: "screen" });
    if (lab) q.set("lab", lab);
    if (share) q.set("share", share.ticket);          // single use: a shared screen cannot be re-joined, ask for a new share
    else {
      try { q.set("ticket", (await post("/console/ticket", { node })).ticket); }
      catch (e) { if (mine === gen) status = e.message; return; }
    }
    if (mine !== gen || ended) return;
    const sock = new WebSocket(`${wsBase}?${q}`);
    let said = "";
    sock.binaryType = "arraybuffer";
    ws = sock;
    rfb = new Rfb({ send: (b) => { if (sock.readyState === 1) sock.send(b); }, surface,
      onState: () => { live = true; tries = 0; status = share ? (share.write ? `${share.owner}'s screen, you can type` : `${share.owner}'s screen, view only`) : ""; },
      onEnd: (why) => { said = why; sock.close(); } });
    keys = new Keys((down, sym, xt) => rfb.key(down, sym, xt));
    const view = rfb;
    sock.onmessage = (e) => {
      if (typeof e.data !== "string") { view.feed(new Uint8Array(e.data)); return; }
      try { said = JSON.parse(e.data).error || said; } catch (err) { /* not ours: ignored */ }
    };
    sock.onclose = () => {
      if (ws !== sock) return;
      live = false;
      const end = screenEnd(said, { share: !!share, up, tries });
      status = end.text;
      if (end.again && !ended && mine === gen) {
        tries += 1;
        again = setTimeout(connect, 1500);
      }
    };
    if (window.__twinaxTest === 1) window.__twinaxScreens = { ...(window.__twinaxScreens || {}), [node]: view };   // test pages only
  }

  let wasLost = false;                                   // the line was lost and is back: this screen's own channel may be dead without a word
  $effect(() => {
    if (!online) { wasLost = true; return; }
    if (!wasLost) return;
    wasLost = false;
    untrack(() => { if (asked && up && !share && view === "screen") connect(); });
  });

  function disconnect() {
    clearTimeout(again);
    const sock = ws;
    ws = null;
    keys?.releaseAll();
    try { sock?.close(); } catch (e) { /* already closed */ }
    if (window.__twinaxScreens?.[node] === rfb) delete window.__twinaxScreens[node];
  }

  // ---- what the viewer does on it (real listeners on the canvas: its keys never reach the app's own shortcuts)
  function at(e) {
    const r = canvas.getBoundingClientRect();
    return [(e.clientX - r.left) * canvas.width / Math.max(1, r.width), (e.clientY - r.top) * canvas.height / Math.max(1, r.height)];
  }
  function pointer(e) {
    if (readOnly || !live) return;
    held = buttonMask(e.buttons);
    move = at(e);
    if (e.type !== "pointermove") { flush(); return; }
    if (!frame) frame = requestAnimationFrame(flush);  // a moving pointer: once a frame is as often as the guest can show it
  }
  function flush() {
    if (frame) { cancelAnimationFrame(frame); frame = 0; }
    if (move) rfb?.pointer(move[0], move[1], held);
  }
  const notch = wheel();
  function listen(el) {
    const on = (type, fn, opts) => { el.addEventListener(type, fn, opts); return () => el.removeEventListener(type, fn, opts); };
    const key = (down) => (e) => {
      if (readOnly || !live) return;
      e.preventDefault(); e.stopPropagation();
      if (typing) return;                                // a key in the middle would change the text being typed
      if (down) keys.press(e); else keys.release(e);
    };
    const off = [
      on("keydown", key(true)), on("keyup", key(false)), on("blur", () => keys?.releaseAll()),
      on("pointerdown", (e) => { el.focus(); el.setPointerCapture?.(e.pointerId); pointer(e); }),
      on("pointermove", pointer), on("pointerup", pointer),
      on("contextmenu", (e) => e.preventDefault()),
      on("wheel", (e) => {
        if (readOnly || !live) return;
        e.preventDefault();
        const [x, y] = at(e), bit = notch(e);
        if (!bit) return;
        rfb.pointer(x, y, held | bit); rfb.pointer(x, y, held);
      }, { passive: false }),
    ];
    return () => off.forEach((f) => f());
  }
  // The same console in a program of the user's own (a VNC, SPICE or remote desktop client): the link this server gives.
  async function ownApp() {
    try {
      const d = await get(`/console/screen?node=${node}`);
      if (d.reason) status = d.reason; else location.href = d.url;
    } catch (e) { status = e.message; }
  }
  function ctrlAltDel() { if (view === "rdp") rdp.ui?.ctrlAltDel(); else if (live && !readOnly) keys?.ctrlAltDel(); canvas?.focus(); }
  // Ctrl+V reaches the guest as a key, never as a paste: the clipboard's text is typed, read only on this click (C2-17);
  // a second click stops it
  let typing = $state(0), turn = 0;                      // which click's text is being typed
  async function typeClipboard() {
    if (typing) { typing = 0; return; }
    if (!navigator.clipboard?.readText) { pasted = ""; return; }      // over http a browser hands no clipboard out: a field takes the paste (Duet C-502)
    let text = "";
    try { text = await navigator.clipboard.readText(); } catch (e) { status = "The browser did not give the clipboard: allow it for this page and try again"; setTimeout(() => { if (live) status = ""; }, 4000); return; }
    typeText(text);
  }
  let pasted = $state(null);                              // the text to type, in a field; null: closed
  // the popup is gone first: open, it kept the keyboard, and closing it let go of every key half-way (V-36)
  async function typePasted() { const t = pasted; pasted = null; await tick(); setTimeout(() => typeText(t)); }
  async function typeText(text) {
    canvas?.focus();
    if (!live || readOnly || !keys || typing) return;
    const mine = keys, id = ++turn;
    typing = id;
    await mine.type(text, () => typing === id && live && !readOnly && keys === mine);
    if (typing === id) typing = 0;
  }

  // ---- the guest's own remote desktop
  // svelte-ignore state_referenced_locally
  const memo = `twinax.rdp.${lab || ""}:${node}`;
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem(memo) || "{}"); } catch (e) { /* nothing kept */ }
  let rdp = $state({ state: "form", user: saved.user || "", domain: saved.domain || "", password: "", said: "", ui: null });
  let rdpBox = $state(null);
  let rdpEl = null;

  async function rdpConnect(e) {
    e?.preventDefault();
    rdpDrop();                                          // an earlier try's client, if any: gone before this one starts
    rdp.state = "connecting"; rdp.said = "";
    try { localStorage.setItem(memo, JSON.stringify({ user: rdp.user, domain: rdp.domain })); } catch (err) { /* this page only */ }
    try {
      const mod = await loadRdp();
      const el = document.createElement("iron-remote-desktop");
      el.setAttribute("scale", "fit"); el.setAttribute("flexcenter", "true");
      el.module = mod.Backend;
      rdpEl = el;
      const ui = await whenReady(el, () => rdpBox.appendChild(el));
      if (rdpEl !== el) return;                         // the pane was closed, or another try began, while it started
      const ticket = (await post("/console/ticket", { node })).ticket;
      const q = new URLSearchParams({ node: String(node), mode: "rdp", ticket });
      if (lab) q.set("lab", lab);
      const config = ui.configBuilder().withUsername(rdp.user).withPassword(rdp.password).withServerDomain(rdp.domain)
        .withDestination("device:3389").withProxyAddress(`${wsBase}?${q}`).withAuthToken(ticket).withDesktopSize(rdpSize(rdpBox)).build();
      const session = await ui.connect(config);
      if (rdpEl !== el) { try { ui.shutdown(); } catch (err) { /* already over */ } return; }
      rdp.ui = ui; rdp.password = ""; rdp.state = "live";
      ui.setVisibility(true);
      session.run().then((end) => { if (rdpEl === el) { rdp.said = end?.reason?.() || "The remote desktop session ended"; rdpEnd(); } })
        .catch((err) => { if (rdpEl === el) { rdp.said = rdpProblem(err); rdpEnd(); } });
    } catch (err) {
      let why = rdpProblem(err);
      try { const d = await get(`/console/screen?node=${node}`); if (d.reason) why = d.reason; } catch (e2) { /* the client's own words stay */ }
      rdp.said = why;
      rdpEnd();
    }
  }
  function rdpDrop() {                                  // the client and its session, out of the page
    try { rdp.ui?.shutdown(); } catch (e) { /* already over */ }
    rdpEl?.remove();
    rdpEl = null; rdp.ui = null;
  }
  function rdpEnd() { rdpDrop(); rdp.state = "form"; }

  onMount(() => {
    ctx = canvas.getContext("2d");
    const unlisten = listen(canvas);
    ro = new ResizeObserver(fit);
    ro.observe(box);
    if (view === "screen" && up) { asked = true; connect(); }
    return () => { ended = true; gen++; unlisten(); ro.disconnect(); disconnect(); rdpEnd(); };
  });
  $effect(() => {
    if (!up) { asked = false; tries = 0; return; }                  // stopped: its next start connects again
    if (view === "screen" && !asked && ctx) { asked = true; connect(); }
    if (active && view === "screen") setTimeout(fit, 0);
  });
  // the keyboard goes to it only when somebody opened or pressed it (App.svelte showConsole), never out of a field
  let given = 0;
  // Asked while it is off counts as used: a device that starts later never takes the keyboard from the drawing.
  $effect(() => { if (grab && grab !== given) { given = grab; if (active && up && view === "screen") setTimeout(() => { if (!document.activeElement?.closest?.("input, textarea, select") || document.activeElement.closest(".xterm")) canvas?.focus(); }, 0); } });
  // the chip's word; a sentence (a refusal, a reason) is a message over the bottom of the screen instead
  const WORDS = ["Connecting", "Reconnecting", "Disconnected"];
  const shown = $derived(view === "rdp" ? (rdp.state === "live" ? "Connected" : rdp.state === "connecting" ? "Connecting" : "Not connected") : live ? (share ? (share.write ? `${share.owner}'s, you can type` : `${share.owner}'s, view only`) : "Connected") : WORDS.includes(status) ? status : share ? "Sharing ended" : "Disconnected");
  const longer = $derived(status && !WORDS.includes(status) && !(live && share) && status !== "Share ended" ? status : "");
</script>

<div class="screen" bind:this={root}>
  <ConsoleBar {node} {name} {alone} mode="screen" tone={!online ? "warn" : !up ? TONE[dev.name] : shown === "Connected" ? "ok" : "neutral"}
              word={!online ? "Reconnecting" : !up ? LABEL[dev.name] : shown} sharing={!share && view === "screen"} onback={() => canvas?.focus()} {tabs} {more}>
    {#if kind === "rdp" && !share}
      <button class="ds-btn s quiet" aria-pressed={view === "rdp"} title="Remote desktop" aria-label="Remote desktop" onclick={() => (view = "rdp")}><AppWindow size={16} /><span class="w">Remote desktop</span></button>
      <button class="ds-btn s quiet" aria-pressed={view === "screen"} title="Screen" aria-label="Screen" onclick={() => (view = "screen")}><Monitor size={16} /><span class="w">Screen</span></button>
    {/if}
    {#if up}
      {#if !live && view === "screen" && !share}<button class="ds-btn s quiet" title="Connect again" aria-label="Connect again" onclick={connect}><RefreshCw size={16} /><span class="w">Connect again</span></button>{/if}
      {#if view === "screen" && live}
        <button class="ds-btn s quiet" data-fit aria-pressed={!natural} title="The whole screen in this pane" aria-label="Fit" onclick={() => (natural = false)}><Scan size={16} /><span class="w">Fit</span></button>
        <button class="ds-btn s quiet" data-natural aria-pressed={natural} title="One pixel of the device is one pixel here" onclick={() => (natural = true)}>100 %</button>
        <button class="ds-btn s quiet icon" data-full title="Full screen" aria-label="Full screen" onclick={full}><Maximize size={16} /></button>
      {/if}
      {#if !readOnly && (view === "screen" ? live : rdp.state === "live")}<button class="ds-btn s quiet" title="Send Ctrl+Alt+Delete to the device" onclick={ctrlAltDel}>Ctrl+Alt+Del</button>{/if}
      {#if !readOnly && view === "screen" && live}<button class="ds-btn s quiet" title={typing ? "Stop typing the clipboard's text" : "Types your clipboard's text into the device, as keys of a US keyboard"} data-typeclip aria-label={typing ? "Stop typing" : "Paste"} onclick={typeClipboard}>{#if typing}<X size={16} />{:else}<Paste size={16} />{/if}<span class="w">{typing ? "Stop" : "Paste"}</span></button>{/if}
      {#if rdp.state === "live" && view === "rdp"}<button class="ds-btn s quiet" title="Disconnect" aria-label="Disconnect" onclick={rdpEnd}><X size={16} /><span class="w">Disconnect</span></button>{/if}
      {#if !share}<button class="ds-btn s quiet icon" title="Open it in a program on your own machine" aria-label="Open it in a program on your own machine" onclick={ownApp}><ExternalLink size={16} /></button>{/if}
    {/if}
  </ConsoleBar>
  <div class="stage" data-guest-keys class:hidden={view !== "screen" || !up} class:natural bind:this={box}>
    <canvas bind:this={canvas} tabindex="0" aria-label={`Screen of ${name || "this device"}`}></canvas>
  </div>
  {#if kind === "rdp" && !share}
    <!-- there for as long as the pane is: the client is put into this box by hand, so a box taken out of the page when
         the view changed left the session "live" with nothing shown and its sign-in form hidden (audit 12-08, M63) -->
    <div class="stage" data-guest-keys class:hidden={view !== "rdp" || !up} bind:this={rdpBox}>
      {#if rdp.state !== "live"}
        <form class="signin ds-box" onsubmit={rdpConnect}>
          <h4>Remote desktop of {name || "this device"}</h4>
          <label class="ds-field">User name<input class="ds-input" bind:value={rdp.user} autocomplete="off" spellcheck="false" /></label>
          <label class="ds-field">Password<input class="ds-input" type="password" bind:value={rdp.password} autocomplete="off" /></label>
          <label class="ds-field">Domain<input class="ds-input" bind:value={rdp.domain} autocomplete="off" spellcheck="false" placeholder="Optional" /></label>
          {#if rdp.said}<Message tone="bad">{rdp.said}</Message>{/if}
          <button class="ds-btn primary" disabled={rdp.state === "connecting" || !rdp.user}>{rdp.state === "connecting" ? "Connecting" : "Connect"}</button>
        </form>
      {/if}
    </div>
  {/if}
  {#if up && longer && (view === "screen" || rdp.state !== "live")}<div class="said"><Message tone="info">{longer}</Message></div>{/if}
  {#if pasted !== null}
    <Dialog open title="Paste into the device" size="s" data-dialog="screenpaste" onclose={() => (pasted = null)}>
      <Field label="Press Ctrl+V here" id="scr-paste" hint="It is typed into the device as keys of a US keyboard."><textarea id="scr-paste" class="ds-input" rows="5" bind:value={pasted}></textarea></Field>
      {#snippet footer()}<button class="ds-btn" onclick={() => (pasted = null)}>Cancel</button><button class="ds-btn primary" disabled={!pasted} onclick={typePasted}>Type it</button>{/snippet}
    </Dialog>
  {/if}
  {#if !up}<div class="instead"><Told name={name || "This device"} state={dev} {...told} /></div>{/if}
</div>

<style>
  .screen { position: relative; height: 100%; background: var(--term-bg); }
  .stage { position: absolute; inset: var(--strip, 34px) 0 0; display: flex; align-items: center; justify-content: center; overflow: hidden; }
  .stage.natural { overflow: auto; align-items: flex-start; justify-content: flex-start; }
  .stage.hidden { visibility: hidden; }
  canvas { display: block; outline: none; flex: none; }
  .said { position: absolute; inset: auto var(--sp-3) var(--sp-3) var(--sp-3); background: var(--panel); border-radius: var(--r-box); }
  .instead { position: absolute; inset: var(--strip, 34px) 0 0 0; background: var(--panel); overflow: auto; }
  .signin { width: 300px; max-width: 94%; max-height: 96%; overflow: auto; }
</style>
