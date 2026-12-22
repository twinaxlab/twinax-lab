<script>
  // One meter for every load figure (Home, Server status): a label, a bar, the number and an optional detail line.
  // No value yet reads as a dash and "unknown" to a screen reader (meterOf). The bar's edge is 3:1 on the panel.
  import { meterOf } from "./logic.js";
  let { label, value = null, detail = "", bare = false } = $props();   // bare: in a table, whose column already says the label
  const m = $derived(meterOf(label, value));
</script>
<div class="ds-meter" class:bare {...m.attrs}>
  {#if !bare}<span class="lbl">{label}</span>{/if}
  <i class="track" class:hot={m.value >= 85} class:max={m.value >= 95} style="--w:{m.value ?? 0}%"></i>
  <b>{m.text}</b>
  {#if detail}<span class="detail">{detail}</span>{/if}
</div>
