<script>
  // The one popup (F46, F48). A native modal <dialog>: focus goes in and stays in, the page behind is inert, Escape
  // and a click outside close it, both through canClose() (F72: one place to ask about unsaved work).
  import { tick } from "svelte";
  import { i_x as X } from "../lib/lucide.js";
  import { mayClose, firstFocus, focusBackTo, DIALOG_WIDTH, backdropCloses } from "./logic.js";

  // tall: a working popup keeps one height while its data loads (F48: no jump); flush: the content lays out its own padding.
  // Other attributes (data-dialog, used by the tests and the app) go on the <dialog> itself.
  let { open = false, title = "", size = "m", canClose = null, onclose = () => {}, tall = false, flush = false, children, footer, ...rest } = $props();
  let el = $state(null);
  let opener = null, trigger = null, openedAt = 0;             // what had the focus before (or its menu's button): it gets it back (F46)
  const tid = $props.id();

  $effect(() => {
    if (!el) return;
    if (open && !el.open) { openedAt = performance.now(); opener = document.activeElement; trigger = focusBackTo(opener); el.showModal(); tick().then(land); }
    else if (!open && el.open) { el.close(); back(); }
  });
  // The first field, with its ring drawn even after a click: a question shows what Enter will press (row 70). A popup whose
  // content comes later (a first load) moves the focus there when it arrives, if the person has not moved it (row 15).
  function land() {
    if (!el?.open) return;
    const f = firstFocus(el.querySelector(".body"));
    (f || firstFocus(el))?.focus?.({ focusVisible: true });
    if (f) return;
    const at = document.activeElement, mo = new MutationObserver(() => {
      if (!el?.open || document.activeElement !== at) { mo.disconnect(); return; }
      const g = firstFocus(el.querySelector(".body"));
      if (g) { mo.disconnect(); g.focus({ focusVisible: true }); }
    });
    mo.observe(el.querySelector(".body"), { childList: true, subtree: true });
    setTimeout(() => mo.disconnect(), 15000);
  }
  // a popup mounted with {#if} is removed without close(): give the focus back then too
  function back() {
    const o = opener?.isConnected ? opener : trigger?.isConnected ? trigger : null;
    opener = trigger = null;
    if (o && typeof o.focus === "function") queueMicrotask(() => o.focus());
  }
  $effect(() => () => back());
  async function request() { if (await mayClose(canClose)) onclose(); }
  // Escape (when the browser sends cancel); a file input's dismissed picker also sends a bubbling cancel: not ours
  function cancel(e) { if (e.target !== el) return; e.preventDefault(); request(); }
  function key(e) { if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); request(); } }   // Escape, never a native close
  function closed() { if (open && el && !el.open) { el.showModal(); request(); } }  // closed by the browser anyway: back, and ask
  // the backdrop is the dialog's own box; not in the first moments after opening (the rest of the click that opened it)
  function down(e) { if (backdropCloses(e.target, el, openedAt, performance.now())) request(); }
</script>

<dialog bind:this={el} class="ds-dialog" class:tall class:flush style="--w:{DIALOG_WIDTH[size] || DIALOG_WIDTH.m}px" aria-labelledby={tid} {...rest} oncancel={cancel} onkeydown={key} onclose={closed} onpointerdown={down}>
  <header><h2 id={tid}>{title}</h2>
    <button type="button" class="ds-btn quiet s" data-ds-close aria-label="Close" onclick={request}><X size={16} /></button></header>
  <div class="body">{@render children?.()}</div>
  {#if footer}<footer>{@render footer()}</footer>{/if}
</dialog>
