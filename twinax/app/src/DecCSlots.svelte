<script>
  // The Modules section of a Dynamips router in the right pane (brief DEC-C, lane L6a2): one picker per bay (slots, then WIC
  // bays), listing only the modules the router's definition offers. The four modules Dynamips marks "not working" appear
  // only on a router that already has them (an imported lab), marked as such. Opens filled from the lab; Apply sends one
  // set_slots op (undone like any edit). Modules change while the router is stopped, as on the real chassis.
  import { untrack } from "svelte";
  import { get } from "./lib/api.js";
  import { slotChanges, moduleLabel } from "./lib/decc.js";

  let { node, editable = true, running = false, send = () => {} } = $props();
  // `of`: the router these bays belong to. Another router's choices are never shown or applied for this one: they were
  // left editable until the new read came back, and Apply sent them with the new router's id (Codex part 3, C13)
  let bays = $state([]), picks = $state({}), err = $state(""), loading = $state(true), loadedFor = null, of = $state(null);

  $effect(() => {
    const key = `${node.id}|${JSON.stringify(node.slots || {})}`;
    untrack(() => { if (key !== loadedFor) { loadedFor = key; load(); } });
  });
  async function load() {
    const id = node.id;
    loading = true; err = "";
    if (of !== id) { bays = []; picks = {}; of = null; }
    try {
      const r = await get(`/lab/decc/slots?node=${encodeURIComponent(id)}`);
      if (id !== node.id) return;                       // another device was picked meanwhile
      bays = r?.bays || [];
      picks = Object.fromEntries(bays.map((b) => [b.slot, b.module]));
      of = id;
    } catch (e) { if (id === node.id) { bays = []; err = `The router's modules could not be read (${e.message})`; } }
    finally { if (id === node.id) loading = false; }
  }
  const change = $derived(slotChanges(bays, picks));
  const canEdit = $derived(editable && !running);
  function apply() {
    if (!change || of !== node.id) return;
    // the bays are not rewritten here: the router's own change (node.slots) reads them again; a refused change leaves
    // the picks shown as not applied, never as set (second pass 12-08, P-36)
    send({ op: "set_slots", id: node.id, slots: change.slots, was: change.was });
  }
  function undo() { picks = Object.fromEntries(bays.map((b) => [b.slot, b.module])); }
</script>

{#if loading || bays.length || err}
<section class="sec" data-modules>
  <h4>Modules</h4>
  {#if err}<p class="hint bad" role="alert">{err}</p>{/if}
  {#if running}<p class="hint">Stop the router to change its modules.</p>{/if}
  {#each bays as b (b.slot)}
    <label class="ds-field" data-bay={b.slot}><span class="lbl">{b.name}</span>
      <select class="ds-select" aria-label="Module in {b.name}" bind:value={picks[b.slot]} disabled={!canEdit}>
        {#each b.offered as row (row.module)}<option value={row.module}>{moduleLabel(row)}</option>{/each}
      </select></label>
  {/each}
  {#if canEdit && change}
    <div class="row">
      <button class="ds-btn s" onclick={undo}>Undo changes</button>
      <button class="ds-btn s primary" data-apply-modules onclick={apply}>Apply</button>
    </div>
  {/if}
</section>
{/if}

<style>
  .sec { display: flex; flex-direction: column; gap: var(--sp-2); padding-top: var(--sp-3); border-top: 1px solid var(--border); }
  h4 { margin: 0; font: var(--fw-strong) var(--fs-sm) var(--font-ui); color: var(--text); }
  .lbl { font: var(--fw-strong) var(--fs-xs)/1.3 var(--font-ui); color: var(--muted); }
  .hint { margin: 0; color: var(--muted); font-size: var(--fs-xs); }
  .hint.bad { color: var(--bad-text); }
  .row { display: flex; justify-content: flex-end; gap: var(--sp-2); }
</style>
