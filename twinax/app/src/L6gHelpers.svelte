<script>
  // Settings > Consoles: the desktop helper for Windows or Linux that makes console and capture links open in the
  // programs on this computer (no macOS helper: owner's decision).
  import { HELPERS, helperUrl } from "./lib/l6g.js";
  import { i_download as Download } from "./lib/lucide.js";
</script>

<div class="helpers">
  <p>Install it once. Consoles, screens and live captures then open in your own programs.</p>
  <table class="ds-table"><tbody>
    {#each HELPERS as [os, label, tools]}<tr><td><b>{label}</b><span class="sub">{tools}</span></td><td class="acts"><a class="ds-btn s" href={helperUrl(os)} download><Download size={16} />Download</a></td></tr>{/each}
  </tbody></table>
</div>

<style>
  .helpers { width: 100%; } p { margin: 0 0 var(--sp-2); }
</style>
