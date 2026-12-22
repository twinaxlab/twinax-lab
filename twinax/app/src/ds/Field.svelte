<script>
  // A label, the control (children), and a hint or an error in plain words under it.
  let { label = "", id, hint = "", error = "", children } = $props();
</script>
<div class="ds-field" class:invalid={!!error}>
  {#if label}<label for={id}>{label}</label>{/if}
  {@render children?.()}
  {#if error}<span class="err" role="alert">{error}</span>{:else if hint}<span class="hint">{hint}</span>{/if}
</div>
