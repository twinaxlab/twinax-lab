<script>
  // The Consoles section of a device made of several VMs (brief DEC-C, lane L6d: vMX, vQFX, SR OS) in the right pane: one
  // button per part's own serial console. The control part's console is the device's own
  // Console (the menu's), so it is not listed twice. Each opens in the console drawer like any console.
  import { untrack } from "svelte";
  import { get } from "./lib/api.js";
  import { partConsoles } from "./lib/decc.js";
  import { i_terminal as Terminal } from "./lib/lucide.js";

  let { node, running = false, onOpen = () => {} } = $props();
  let parts = $state([]), loadedFor = null, failed = $state(false), shownFor = null;       // failed: read again with Retry (audit 12-08, M86)
  $effect(() => {
    const key = `${node.id}|${node.template}|${node.ethernet}`;
    untrack(() => { if (key !== loadedFor) { loadedFor = key; load(); } });
  });
  async function load() {
    const id = node.id;
    failed = false;
    if (shownFor !== id) { parts = []; shownFor = id; }   // another device's parts are never offered for this one (C14)
    try {
      const all = await get("/lab/decc/parts");
      if (id === node.id) parts = partConsoles(all?.[String(id)]);
    } catch (e) { if (id === node.id) failed = true; }   // what was listed stays; the device's own Console still works
  }
</script>

{#if failed}
<section class="sec" data-parts-failed>
  <h4>Part consoles</h4>
  <p class="hint">Its parts' consoles could not be read. <button class="ds-btn s" onclick={load}>Retry</button></p>
</section>
{/if}

{#if parts.length}
<section class="sec" data-parts>
  <h4>Part consoles</h4>
  <div class="row">
    {#each parts as p (p.part)}
      <button class="ds-btn s" data-part={p.part} disabled={!running} title={running ? "" : "Start the device first"} onclick={() => onOpen({ id: node.id, name: node.name, part: p.part, label: p.label })}>
        <Terminal size={16} />{p.label}</button>
    {/each}
  </div>
</section>
{/if}

<style>
  .sec { display: flex; flex-direction: column; gap: var(--sp-2); padding-top: var(--sp-3); border-top: 1px solid var(--border); }
  h4 { margin: 0; font: var(--fw-strong) var(--fs-sm) var(--font-ui); color: var(--text); }
  .hint { margin: 0; color: var(--muted); font-size: var(--fs-xs); }
  .row { display: flex; flex-wrap: wrap; gap: var(--sp-2); }
</style>
