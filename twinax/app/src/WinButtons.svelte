<script>
  // The window's own buttons in the desktop app (owner 12-26: no bar of the system over the page), at the top right of every page.
  import { onMount } from "svelte";
  import { ask, mover } from "./lib/desktop.js";
  const ALL = [["min", "Minimize"], ["max", "Maximize"], ["close", "Close"]];
  let bar = $state(null);
  onMount(() => { document.documentElement.dataset.desktop = ""; ask("own"); });
  // under an open popup the page takes no press, the window's buttons still do
  function over(e) {
    if (e.button !== 0 || bar?.contains(e.target) || !document.querySelector("dialog:modal")) return;
    const b = [...(bar?.children || [])].find((x) => { const r = x.getBoundingClientRect(); return e.clientX >= r.left && e.clientX < r.right && e.clientY >= r.top && e.clientY < r.bottom; });
    if (b) { e.preventDefault(); e.stopPropagation(); if (e.type === "click") ask(b.dataset.win); }
  }
  const m = mover();
</script>

<svelte:window onpointerdowncapture={over} onclickcapture={over} onmousedown={m.down} onmousemove={m.move} onmouseup={m.up} ondblclick={m.double} />

<div class="win" bind:this={bar} role="group" aria-label="Window">
  {#each ALL as [id, label] (id)}
    <button class="ds-btn quiet icon" data-win={id} aria-label={label} title={label} onclick={() => ask(id)}>
      <svg viewBox="0 0 12 12" width="12" height="12" aria-hidden="true">{#if id === "min"}<path d="M1 6h10" />{:else if id === "close"}<path d="M1.5 1.5l9 9m0-9l-9 9" />{:else}<path class="large" d="M1.5 1.5h9v9h-9z" /><path class="small" d="M1.5 3.5h7v7h-7zM3.5 3.5v-2h7v7h-2" />{/if}</svg></button>
  {/each}
</div>

<style>
  .win { position: fixed; top: 0; right: 0; z-index: 60; display: flex; height: var(--win-h); color: var(--top-text); }
  .win .ds-btn { width: calc(var(--win-w) / 3); height: 100%; border: 0; border-radius: 0; color: inherit; cursor: default; }
  .win .ds-btn:hover { background: color-mix(in srgb, currentColor 12%, transparent); } .win .ds-btn[data-win=close]:hover { background: var(--bad); color: var(--panel); }
  .win .ds-btn:focus-visible { outline: 2px solid var(--accent); outline-offset: -3px; }
  svg { fill: none; stroke: currentColor; stroke-width: 1.2; } .small { display: none; }
  :global(:root[data-max]) .small { display: inline; } :global(:root[data-max]) .large { display: none; }
</style>
