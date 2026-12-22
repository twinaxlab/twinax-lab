<script>
  // The one empty state (row 40): a sentence, and the one action that fills it.
  import { getContext, onMount } from "svelte";
  import Button from "./Button.svelte";
  let { text = "", action = "", onaction, disabled = false, title } = $props();
  const told = getContext("popup-empty");           // a popup that holds this shrinks while its list is empty (Dialogs.svelte, row 19)
  onMount(() => { told?.(1); return () => told?.(-1); });
</script>
<div class="ds-empty"><p>{text}</p>{#if action}<Button data-focus onclick={onaction} {disabled} {title}>{action}</Button>{/if}</div>
