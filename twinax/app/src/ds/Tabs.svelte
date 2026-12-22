<script>
  // One tab pattern for every popup (F48). tabs: [{ id, label }]; arrow keys move between tabs.
  import { nextIndex } from "./logic.js";
  // attr: a per-tab attribute holding its id, for the app and its tests (data-panel-tab in the lab popups)
  let { tabs = [], active = $bindable(), label = "", attr = "data-tab-id", onchange } = $props();
  let root = $state(null);
  function pick(id) { active = id; onchange?.(id); }
  function key(e, i) {
    const j = nextIndex(e.key, i, tabs.length); if (j === i) return;
    e.preventDefault(); pick(tabs[j].id); root?.querySelectorAll("[role=tab]")[j]?.focus();
  }
</script>
<div class="ds-tabs" role="tablist" aria-label={label} bind:this={root}>
  {#each tabs as t, i}
    <button type="button" role="tab" id="tab-{t.id}" {...{ [attr]: t.id }} aria-selected={active === t.id} tabindex={active === t.id || (i === 0 && !tabs.some((x) => x.id === active)) ? 0 : -1} onclick={() => pick(t.id)} onkeydown={(e) => key(e, i)}>{t.label}</button>
  {/each}
</div>
