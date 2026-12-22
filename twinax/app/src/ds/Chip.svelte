<script>
  // tone: neutral | ok | warn | bad | info. State is the only colour in the interface.
  let { tone = "neutral", children } = $props();
</script>
<span class="ds-chip {tone === 'neutral' ? '' : tone}">{@render children?.()}</span>
