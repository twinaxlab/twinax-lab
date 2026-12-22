<script>
  // Native select (keyboard, screen readers and long lists work as the system does). options: [{ value, label }]
  let { value = $bindable(), options = [], id, label, disabled = false, onchange } = $props();
</script>
<select class="ds-select" aria-label={label} {id} {disabled} bind:value {onchange}>
  {#each options as o}<option value={o.value}>{o.label}</option>{/each}
</select>
