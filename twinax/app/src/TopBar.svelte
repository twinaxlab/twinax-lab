<script>
  // A lab's header: where you are (Labs, then the lab's name), how the lab stands, the search in the middle, and the three actions of
  // the whole lab. Drawn whole from the first frame, its buttons off until the lab is here (row 51). Everything else a lab does is in
  // the row under it (DrawTools.svelte).
  import Find from "./Find.svelte";
  import Button from "./ds/Button.svelte";
  import { i_chevron_right as ChevronRight, i_lock as LockIcon, i_save as Save, i_square as Square, i_play as Play } from "./lib/lucide.js";
  import { count } from "./lib/format.js";

  let { commands = [], ctx, name = "", hasLab = true, up = 0, total = 0, failed = 0, typeOf = () => "", onHome = () => {}, onDevice = () => {}, onWarm = () => {} } = $props();
  const by = (id) => commands.find((c) => c.id === id);
  const why = (id) => { if (!hasLab) return "The lab is opening"; const r = by(id)?.enabled(ctx); return r === true ? "" : r || ""; };
  const press = (id) => { const c = by(id); if (hasLab && c?.enabled(ctx) === true) c.run(ctx); };
</script>

<header class="top" data-twinax="topbar">
  <div class="at">
    <button class="back" data-all-labs onclick={onHome}>Labs</button><ChevronRight size={16} aria-hidden="true" />
    <h1>{name}</h1>
    {#if hasLab}<span class="marks"><span class="how ds-state {up ? 'run' : 'off'}" data-running>{total ? (up ? `${up} of ${total} running` : count(total, "device")) : "Empty"}</span>
      {#if failed}<b class="bad" data-failed>{failed} failed</b>{/if}
      {#if ctx?.locked}<span class="lock" data-lab-locked title="Nothing on the drawing can be changed. Lab menu, Lock lab opens it again."><LockIcon size={16} />Locked</span>{/if}</span>{/if}
  </div>
  <Find {commands} {ctx} nodes={Object.values(ctx?.lab?.nodes || {})} {typeOf} disabled={!hasLab} {onDevice} {onWarm} />
  <div class="do" role="toolbar" aria-label="The whole lab">
    <Button data-tool="file.savepoint" disabled={!!why("file.savepoint")} title={why("file.savepoint") || "Save point"} onclick={() => press("file.savepoint")}><Save size={16} /><span>Save point</span></Button>
    <Button data-tool="lab.stopall" disabled={!!why("lab.stopall")} title={why("lab.stopall") || "Stop all"} onclick={() => press("lab.stopall")}><Square size={16} class="stop" /><span>Stop all</span></Button>
    <!-- the one filled button, and only while there is something to start -->
    <Button variant={up < total ? "primary" : undefined} data-tool="lab.startall" disabled={!!why("lab.startall")} title={why("lab.startall") || "Start all"} onclick={() => press("lab.startall")}><Play size={16} /><span>Start all</span></Button>
  </div>
</header>

<style>
  .top { min-height: 3rem; flex: none; display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 24rem) minmax(max-content, 1fr); align-items: center; gap: var(--sp-4); padding: var(--sp-1) calc(var(--sp-4) + var(--win-w)) var(--sp-1) var(--sp-4); background: var(--top); color: var(--top-text);
         border-bottom: 1px solid var(--top-border); position: relative; z-index: 21; }
  .at { display: flex; align-items: center; gap: var(--sp-2); min-width: 0; color: var(--top-muted); white-space: nowrap; } .at > :global(svg) { flex: none; }
  .back { border: 0; background: none; padding: var(--sp-1) 0; color: var(--top-muted); font: var(--fs-md) var(--font-ui); cursor: pointer; } .back:hover { color: var(--top-text); text-decoration: underline; text-underline-offset: 3px; }
  /* a long name and many marks share the room: each goes on a second line before either is squeezed */
  .marks { display: flex; flex-wrap: wrap; align-items: center; gap: 0 var(--sp-2); flex: 0 1 auto; min-width: min-content; }
  h1 { margin: 0 var(--sp-1) 0 0; min-width: 8ch; font: var(--fw-strong) var(--fs-lg)/1.3 var(--font-display); color: var(--top-text); white-space: normal; overflow-wrap: anywhere; }
  .how { flex: none; font-variant-numeric: tabular-nums; } .bad { flex: none; color: var(--bad-text); font-weight: var(--fw-medium); }
  .lock { display: inline-flex; align-items: center; gap: var(--sp-1); flex: none; }
  .do { display: flex; justify-content: flex-end; gap: var(--sp-2); min-width: 0; }
  /* no room for the three side by side: the search has a line of its own (12-21: at 480 px it lay on the lab's name) */
  /* A30 (12-21): at 480 px the running count ran on under the buttons; there it goes on a line of its own under the name */
  @media (max-width: 860px) { .top.top { grid-template-columns: minmax(0, 1fr) max-content; } .top > :global(.find) { grid-row: 2; grid-column: 1 / -1; }
                              .at { flex-wrap: wrap; row-gap: 0; } .marks { min-width: 0; } }
  @media (max-width: 1180px) { .do span { display: none; } .top { grid-template-columns: minmax(0, 1fr) minmax(0, 18rem) max-content; } }
</style>
