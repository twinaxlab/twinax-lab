<script>
  // A device type chosen from a long list: what is typed narrows it, a click or Enter chooses (Add an image, Custom device types).
  // types: [{ name, description }]
  import { i_search as Search, i_check as Check } from "./lib/lucide.js";
  let { label = "Device type", types = [], value = $bindable(""), disabled = false, onchange = () => {} } = $props();
  const id = $props.id();
  let q = $state("");
  const chosen = $derived(types.find((t) => t.name === value));
  const list = $derived(types.filter((t) => q.toLowerCase().split(/\s+/).every((w) => `${t.description} ${t.name}`.toLowerCase().includes(w))));
  function pick(t) { value = t.name; q = ""; onchange(t.name); }
</script>

<div class="ds-field pick">
  <label for={id}>{label}{#if chosen}: <b>{chosen.description}</b>{/if}</label>
  <div class="ds-find"><Search size={16} /><input {id} type="search" bind:value={q} {disabled} placeholder="Find a device type" onkeydown={(e) => { if (e.key === "Enter") { e.preventDefault(); if (list[0]) pick(list[0]); } }} /></div>
  <ul data-typepick>{#each list as t (t.name)}<li><button type="button" class="ds-btn quiet" {disabled} aria-pressed={t.name === value} data-type={t.name} onclick={() => pick(t)}>{t.description}{#if t.name === value}<Check size={16} />{/if}</button></li>{:else}<li class="no">No device type matches.</li>{/each}</ul>
</div>

<style>
  .pick b { color: var(--text); } .ds-find { width: 100%; }
  ul { list-style: none; margin: 0; padding: 0; height: 176px; overflow: auto; border: 1px solid var(--border); border-radius: var(--r-ctl); }
  .ds-btn { justify-content: space-between; width: 100%; height: auto; min-height: var(--ctl-h-s); border-radius: 0; color: var(--text); text-align: left; white-space: normal; } .ds-btn:focus-visible { outline-offset: -2px; }
  .no { padding: var(--sp-2) var(--sp-3); color: var(--muted); }
</style>
