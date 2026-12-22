<script>
  // The search in the middle of a lab's header: a device is chosen and shown on the drawing, a command runs.
  import { ICONS } from "./lib/icons.js";
  import DeviceIcon from "./DeviceIcon.svelte";
  import { find } from "./lib/find.js";
  import { i_search as SearchIcon } from "./lib/lucide.js";
  let { commands = [], ctx, nodes = [], typeOf = () => "", disabled = false, onDevice = () => {}, onWarm = () => {} } = $props();
  let q = $state(""), open = $state(false), at = $state(0), root = $state(null), input = $state(null);
  const rows = $derived(open ? find(q, { nodes, typeOf, commands, ctx }) : []);
  $effect(() => { q; at = 0; });
  $effect(() => { const r = rows[at]; if (r?.c) onWarm(r.c); });
  function close() { open = false; q = ""; }
  function take(r) {
    if (!r || r.why) return;
    close(); input?.blur();
    if (r.node) onDevice(r.node); else r.c.run(ctx, r.target);
  }
  function key(e) {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); input?.select(); return; }   // already here: never the browser's own
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); if (rows.length) at = (at + (e.key === "ArrowDown" ? 1 : -1) + rows.length) % rows.length; }
    else if (e.key === "Enter") { e.preventDefault(); take(rows[at]); }
    else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); input?.blur(); }
  }
</script>

<svelte:document onpointerdown={(e) => { if (open && !root?.contains(e.target)) close(); }} />

<!-- tabbing on closes it too: left open, it lay over what had the focus next -->
<div class="find" bind:this={root} data-find onfocusout={(e) => { if (e.relatedTarget && !root.contains(e.relatedTarget)) close(); }}>
  <label class="box"><SearchIcon size={16} aria-hidden="true" />
    <input bind:this={input} bind:value={q} {disabled} placeholder="Find a device or a command" aria-label="Find a device or a command" autocomplete="off" spellcheck="false"
           role="combobox" aria-expanded={open} aria-controls="find-list" aria-activedescendant={open && rows[at] ? `find-${at}` : undefined}
           onfocus={() => (open = true)} oninput={() => (open = true)} onkeydown={key} />{#if !open}<kbd>Ctrl K</kbd>{/if}</label>
  {#if open}
    <div class="list" id="find-list" role="listbox" aria-label="Found">
      {#each rows as r, i (r.id)}
        {@const Icon = r.c && ICONS[r.c.icon]}
        <div class="row" class:on={i === at} class:off={!!r.why} role="option" aria-selected={i === at} aria-disabled={!!r.why} tabindex="-1" id="find-{i}" data-found={r.id}
             onpointerenter={() => (at = i)} onclick={() => take(r)} onkeydown={key}>
          <span class="ic">{#if r.node}<DeviceIcon name={r.node.icon || r.node.template} size={20} />{:else if Icon}<Icon size={16} />{/if}</span>
          <span class="lb">{r.label}</span><span class="nt">{r.why ? r.why[0].toUpperCase() + r.why.slice(1) : r.note}</span>
        </div>
      {:else}<p>Nothing here is called that.</p>{/each}
    </div>
  {/if}
</div>

<style>
  .find { position: relative; width: 100%; }
  .box { display: flex; align-items: center; gap: var(--sp-2); height: var(--ctl-h); padding: 0 var(--sp-3); border: 1px solid var(--border-control); border-radius: var(--r-ctl); background: var(--panel); color: var(--muted); }
  .box:focus-within { outline: 2px solid var(--focus); outline-offset: 1px; }
  input { flex: 1; min-width: 0; border: 0; outline: none; background: none; color: var(--text); font: var(--fs-md) var(--font-ui); }
  kbd { flex: none; color: var(--muted); font: var(--fs-xs) var(--font-ui); }
  .list { position: absolute; left: 50%; transform: translateX(-50%); top: calc(100% + var(--sp-1)); z-index: 60; width: 100%; max-height: min(520px, calc(100vh - 80px)); overflow: auto; padding: var(--sp-1);
          background: var(--panel); border: 1px solid var(--border); border-radius: var(--r-box); box-shadow: var(--shadow-2); }
  .row { display: flex; align-items: center; gap: var(--sp-2); min-height: var(--ctl-h); padding: 0 var(--sp-2); border-radius: var(--r-ctl); cursor: pointer; padding-block: var(--sp-1); }
  .row.on { background: var(--accent-soft); } .row.off { cursor: not-allowed; color: var(--muted); }
  .ic { width: 22px; display: grid; place-items: center; color: var(--muted); flex: none; }
  .lb { flex: 1 1 auto; overflow-wrap: anywhere; } .nt { flex: 0 1 auto; max-width: 60%; text-align: right; color: var(--muted); font-size: var(--fs-sm); overflow-wrap: anywhere; }
  p { margin: 0; padding: var(--sp-3); color: var(--muted); }
</style>
