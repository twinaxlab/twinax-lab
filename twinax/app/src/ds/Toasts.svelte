<script>
  // What the app says on its own (lib/toasts.js keeps the list): a fault stays until closed, the rest goes after 6 s and
  // waits while it is pointed at, focused or its details are open.
  import { i_circle_x as Bad, i_info as Info, i_x as X } from "../lib/lucide.js";
  import Button from "./Button.svelte";
  let { items = [], onclose = () => {}, onhold = () => {} } = $props();
</script>
{#if items.length}
  <div class="ds-toasts" onpointerenter={() => onhold(true)} onpointerleave={() => onhold(false)} onfocusin={() => onhold(true)} onfocusout={() => onhold(false)} role="presentation">
    {#each items as t (t.id)}
      <div class="ds-toast notice" class:bad={t.bad} role={t.bad ? "alert" : "status"}>
        {#if t.bad}<Bad size={16} aria-hidden="true" />{:else}<Info size={16} aria-hidden="true" />{/if}
        <div class="said">{t.text}{#if t.details}<details class="ds-details"><summary>Details</summary><pre>{t.details}</pre></details>{/if}</div>
        {#if t.action}<Button size="s" onclick={() => { onclose(t.id); t.action.fn(); }}>{t.action.label}</Button>{/if}
        <Button size="s" variant="quiet" class="ds-btn quiet s icon" aria-label="Close" onclick={() => onclose(t.id)}><X size={16} /></Button>
      </div>
    {/each}
  </div>
{/if}
