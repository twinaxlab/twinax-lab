<script>
  let { checked = $bindable(false), label = "", disabled = false, onchange, ...rest } = $props();
  function flip() { if (disabled) return; checked = !checked; onchange?.(checked); }
</script>
<button type="button" class="ds-switch" role="switch" aria-checked={checked} {disabled} onclick={flip} {...rest}><span class="track"></span>{label}</button>
