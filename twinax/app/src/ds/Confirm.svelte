<script>
  // The one confirmation inside a popup (F48 review): a modal of its own, opened ABOVE the popup that asked, so it can
  // be answered even when a nested popup (the Store's icon sheet) is the active one. Titled by its question
  // (confirmParts), the consequence kept in the body. ask = { text, fn, no?, ok?, danger?, title? }.
  import Dialog from "./Dialog.svelte";
  import { confirmParts, confirmButton } from "../lib/format.js";
  let { ask = null, onclose = () => {} } = $props();
  const parts = $derived(ask ? confirmParts(ask.text, ask.ok || "", ask.title) : null);
  // the caller's own button, else the question's verb (Delete, Restore, ...) in the danger style, else "Continue"
  const btn = $derived(ask ? { ...confirmButton(parts.title), ...(ask.ok ? { ok: ask.ok } : {}), ...(ask.danger !== undefined ? { danger: ask.danger } : {}) } : null);
  function cancel() { const n = ask?.no; onclose(); n?.(); }
  function yes() { const f = ask?.fn; onclose(); f?.(); }
</script>

{#if ask}
  <Dialog open title={parts.title} size="s" data-dialog="ask" onclose={cancel}>
    {#if parts.body}<p class="ask-body">{parts.body}</p>{/if}
    {#snippet footer()}
      <button class="ds-btn" onclick={cancel}>Cancel</button>
      <button class="ds-btn {btn.danger ? 'danger' : 'primary'}" data-ok onclick={yes}>{btn.ok}</button>
    {/snippet}
  </Dialog>
{/if}

<style>
  .ask-body { margin: 0; line-height: 1.5; }
</style>
