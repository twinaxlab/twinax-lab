<script>
  // The one message of the app (row 14): tone bad | warn | info | ok; details: the server's raw text, one click away.
  // It stays until what it says is no longer true: whoever shows it takes it away, never a timer.
  import { i_circle_x as Bad, i_triangle_exclamation_point as Warn, i_info as Info, i_check as Ok } from "../lib/lucide.js";
  let { tone = "info", details = "", children, ...rest } = $props();
  const Icon = $derived({ bad: Bad, warn: Warn, ok: Ok }[tone] || Info);
</script>
<div class="ds-msg {tone}" role={tone === "bad" ? "alert" : "status"} {...rest}>
  <Icon size={16} aria-hidden="true" />
  <div class="said">{@render children?.()}{#if details}<details class="ds-details"><summary>Details</summary><pre>{details}</pre></details>{/if}</div>
</div>
