<script>
  // The lab's one countdown, shown in Schedule and, as one line, over the Workbook's tasks (an exercise often has a time).
  import Segmented from "../ds/Segmented.svelte";
  import Field from "../ds/Field.svelte";
  import Wait from "../ds/Wait.svelte";
  import { onMount, untrack } from "svelte";
  import { lget, peek, lpost, act, poll } from "./kit.js";

  let { labPath, line = false, say = () => {} } = $props();
  let lab = $state(peek(untrack(() => labPath), "/lab") || null), now = $state(Date.now() / 1000), pickMin = $state(60), other = $state(45), setting = $state(false);
  const minutes = $derived(pickMin || +other || 0);
  async function load() { try { lab = await lget(labPath, "/lab"); } catch (e) { say({ bad: true, text: e.message }); } }
  onMount(() => { const a = poll(load, 5000), t = setInterval(() => (now = Date.now() / 1000), 1000); return () => { a(); clearInterval(t); }; });
  const left = $derived(lab?.timer ? Math.max(0, lab.timer.ends - Math.floor(now)) : null);
  const p2 = (n) => String(n).padStart(2, "0");
  const clock = (s) => `${s >= 3600 ? `${Math.floor(s / 3600)}:` : ""}${p2(Math.floor((s % 3600) / 60))}:${p2(s % 60)}`;
  async function set(m) { if (await act(say, () => lpost(labPath, "/timer", { minutes: m }), m ? "Timer started" : "Timer cancelled")) setting = false; load(); }
</script>

{#if !lab}{#if !line}<Wait rows={1} />{/if}
{:else}
  <div class="top" class:line>
    {#if left != null}<div class="clock" data-timer="on" role="timer" aria-label="Time left"><b>{clock(left)}</b><span>left, until {new Date(lab.timer.ends * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}{line ? ". Then every device of this lab stops." : ""}</span></div>
      {#if line}<button class="ds-btn s" onclick={() => set(0)}>Cancel timer</button>{/if}
    {:else if !line}<p class="idle" data-timer="off">No timer running.</p>
    {:else if !setting}<button class="ds-btn s" data-timer="off" onclick={() => (setting = true)}>Set a time</button>{/if}
  </div>
  {#if !line || (setting && left == null)}
    <p class="ad-note">At zero, every device of this lab stops.</p>
    <div class="ad-line">
      <div class="ds-field"><span>Minutes</span><Segmented label="Minutes" bind:value={pickMin} attr="data-min" options={[15, 30, 60, 90, 120, 0].map((m) => ({ value: m, label: m ? String(m) : "Other" }))} /></div>
      {#if !pickMin}<div class="short"><Field label="How many" id="tm-min"><input id="tm-min" class="ds-input" type="number" min="1" max="10080" bind:value={other} /></Field></div>{/if}
      <button class="ds-btn" class:primary={!line} disabled={minutes < 1} onclick={() => set(minutes)}>{left == null ? "Start timer" : "Start again"}</button>
      {#if left != null}<button class="ds-btn" onclick={() => set(0)}>Cancel timer</button>{:else if line}<button class="ds-btn quiet" onclick={() => (setting = false)}>Cancel</button>{/if}
    </div>
  {/if}
{/if}

<style>
  .idle { margin: 0; font-size: var(--fs-lg); }
  .clock { display: flex; align-items: baseline; gap: var(--sp-2); } .clock b { font: var(--fw-strong) var(--fs-title)/1.1 var(--font-mono); font-variant-numeric: tabular-nums; } .clock span { color: var(--muted); }
  .line { display: flex; align-items: center; justify-content: space-between; gap: var(--sp-3); } .line .clock b { font-size: var(--fs-lg); }
  .short :global(.ds-input) { width: 110px; }
</style>
