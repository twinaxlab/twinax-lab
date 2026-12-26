<script>
  // The head of every page beside a lab: its name, its own actions, and the way back when a lab is still open behind it.
  import Button from "./ds/Button.svelte";
  import { i_arrow_left as Back } from "./lib/lucide.js";
  let { title = "", back = "", onback = () => {}, children, after } = $props();
</script>

<header class="phead" data-page-head>
  <h1>{title}</h1>{@render after?.()}
  <span class="sp"></span>
  {@render children?.()}
  {#if back}<Button data-back onclick={onback} title="Back to {back}"><Back size={16} /><span class="cut">Back to {back}</span></Button>{/if}
</header>

<style>
  .phead { min-height: 54px; flex: none; display: flex; align-items: center; gap: var(--sp-2); padding: 0 calc(var(--sp-5) + var(--win-w)) 0 var(--sp-5); background: var(--top); border-bottom: 1px solid var(--top-border); }
  h1 { margin: 0 var(--sp-3) 0 0; font: var(--fw-strong) var(--fs-lg)/1.3 var(--font-display); color: var(--top-text); white-space: nowrap; } .sp { flex: 1; }
  .phead > :global([data-back]) { height: auto; min-height: var(--ctl-h); max-width: 40%; } .cut { line-height: 1.3; white-space: normal; text-align: left; overflow-wrap: anywhere; }
</style>
