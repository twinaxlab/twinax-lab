<script>
  // The quiet line under the drawing (row 52): whether what you changed is kept, the server's load, what is being done, what is
  // missing, and who else is here. How many devices run is in the header, once. A batch that had failures keeps saying so until the next one or until it is closed (row 12).
  import { i_check as Check, i_loader_circle as Busy, i_x as X, i_triangle_exclamation_point as Warn } from "./lib/lucide.js";
  import Button from "./ds/Button.svelte";
  import { measured, count } from "./lib/format.js";
  let { counts = null, pending = 0, unsaved = "", online = true, presence = [], me = "", host = null, job = "", powerProgress = null, missing = 0,
        onMissing = () => {}, onStatus = () => {}, onStatusWarm = () => {}, onProgressClose = () => {}, kept = true, onClose = () => {} } = $props();
  const whole = (v) => (v == null ? v : Math.round(v));
  const lost = $derived(counts?.unreachable || 0);            // devices whose machine does not answer: neither running nor stopped
  const others = $derived(presence.filter((p) => p !== me));
</script>

<footer class="bar" data-pane="status">
  <span class="save" class:warn={!online || unsaved} data-saved role="status">{#if !online}<span class="spin"><Busy size={16} aria-hidden="true" /></span>Reconnecting{:else if unsaved}<Warn size={16} aria-hidden="true" />Not saved: {unsaved}{:else if pending}Saving{:else}<Check size={16} aria-hidden="true" />Saved{/if}</span>
  {#if host}<button data-tool="panel:status" title="Server status" onpointerenter={onStatusWarm} onfocus={onStatusWarm} onclick={onStatus}>Server: CPU {measured(whole(host.cpu_pct), "%")}, memory {measured(whole(host.mem_pct), "%")}</button>{/if}
  {#if powerProgress}
    {@const p = powerProgress}
    <span class="now" role="status" data-progress>
      {#if p.done < p.total}<span>{p.label} {p.done} of {p.total}</span><progress value={p.done} max={p.total} aria-label={`${p.label} devices`}></progress>{:else if !p.failed}<span>{p.label} {p.done} of {p.total}</span>{/if}
      {#if p.failed}<b class="bad">{p.failed} failed</b>{/if}
      {#if p.failed && p.done >= p.total}<button class="x" aria-label="Close" title="Close" onclick={onProgressClose}><X size={16} /></button>{/if}
    </span>
  {/if}
  {#if job}<span class="now"><span class="spin"><Busy size={16} aria-hidden="true" /></span>{job}</span>{/if}
  {#if lost}<span class="warn">{count(lost, "device")} not reachable</span>{/if}
  {#if missing}<button class="warn" data-missing onclick={onMissing}><Warn size={16} aria-hidden="true" />{count(missing, "image")} missing</button>{/if}
  <span class="sp"></span>
  {#if others.length}<span data-here>Also here: {others.join(", ")}</span>{/if}
  {#if kept}<Button variant="quiet" size="s" data-status-hide aria-label="Hide this line" title="Hide this line (View menu, Status line brings it back)" onclick={onClose}><X size={16} /></Button>{/if}
</footer>

<style>
  .bar { min-height: 2rem; flex: none; display: flex; flex-wrap: wrap; align-items: center; gap: 0 var(--sp-4); padding: 0 var(--sp-4); background: var(--panel); border-top: 1px solid var(--border); font-size: var(--fs-sm); color: var(--muted); overflow-wrap: anywhere; font-variant-numeric: tabular-nums; }
  button { outline-offset: -2px; display: inline-flex; align-items: center; gap: var(--sp-1); min-height: 28px; text-align: left; padding: 0; border: 0; background: none; color: inherit; font: inherit; cursor: pointer; } button:hover { color: var(--text); text-decoration: underline; text-underline-offset: 3px; }
  .now, .save { display: inline-flex; align-items: center; gap: var(--sp-2); } .now { color: var(--text); } .x { width: 24px; justify-content: center; }
  .warn { color: var(--warn-text); } .bad { color: var(--bad-text); font-weight: var(--fw-strong); } .sp { flex: 1; }
  .spin { display: grid; animation: twinax-turn 1.2s linear infinite; }
  progress { width: 80px; height: 5px; accent-color: var(--accent); }
</style>
