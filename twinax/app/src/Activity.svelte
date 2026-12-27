<script>
  // What happened in this lab: its history on the server (kept 90 days), newest first, and what happens now on top (row 53).
  import { eventText } from "./lib/events.js";
  import Segmented from "./ds/Segmented.svelte";
  import Empty from "./ds/Empty.svelte";
  import Message from "./ds/Message.svelte";
  import { lget, peek, lurl } from "./panels/kit.js";
  import { i_download as Download, i_monitor as Device, i_cable as Cable, i_flask_conical as Flask, i_triangle_exclamation_point as Alarm, i_pencil as Edit } from "./lib/lucide.js";
  let { labPath = null, log = [], nodes = {}, active = false } = $props();
  const KINDS = [["", "All"], ["devices", "Devices"], ["links", "Cables"], ["experiments", "Experiments"], ["alarms", "Alarms"]];
  let kind = $state(""), past = $state([]), asked = $state(false), failed = $state("");
  const path = (k) => `/events${k ? `?kind=${k}` : ""}`;
  const pastAt = $derived(past.length ? past[0].ts * 1000 : 0);
  // the page's own lines until the server's history holds them
  const rows = $derived([...(kind ? [] : log.filter((l) => l.at > pastAt).reverse().map((l) => ({ at: l.at, by: l.by, text: l.text }))),
    ...past.map((e) => ({ at: e.ts * 1000, by: e.user, text: eventText(e, nodes), kind: e.kind }))]);
  $effect(() => {
    if (!active || !labPath) return;
    const k = kind, n = log.length;
    past = peek(labPath, path(k))?.events || [];
    const t = setTimeout(async () => { try { past = (await lget(labPath, path(k))).events; failed = ""; asked = true; } catch (e) { failed = e.message; } }, n ? 300 : 0);
    return () => clearTimeout(t);
  });
  const bad = (r) => /failed|alarm|not start|did not|unreachable|stopped on its own/i.test(`${r.kind || ""} ${r.text}`);
  const ICON = (r) => (bad(r) ? Alarm : /cable|link|port/i.test(`${r.kind || ""} ${r.text}`) ? Cable : /experiment/i.test(r.kind || "") ? Flask : /start|stop|wipe|reload|running/i.test(r.text) ? Device : Edit);
  const day = (t) => new Date(t).toLocaleDateString([], { day: "numeric", month: "short" });
  const time = (t) => { const s = new Date(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }); return day(t) === day(Date.now()) ? s : `${day(t)} ${s}`; };
</script>

<div class="act" data-activity>
  <div class="bar"><Segmented label="Show" bind:value={kind} options={KINDS.map(([value, label]) => ({ value, label }))} /><span class="sp"></span>
    <span class="two"><a class="ds-btn s quiet" href={lurl(labPath, "/events/export?format=csv")}><Download size={16} />CSV</a><a class="ds-btn s quiet" href={lurl(labPath, "/events/export?format=jsonl")}><Download size={16} />JSON</a></span></div>
  <!-- svelte-ignore a11y_no_noninteractive_tabindex (it scrolls: the keyboard reaches it) -->
  <div class="list" role="log" aria-label="Activity" tabindex="0">
    {#if failed && !rows.length}<Message tone="bad">{failed}</Message>{/if}
    {#each rows as r, i (i)}{@const Icon = ICON(r)}
      <div class="ev" class:bad={bad(r)}><span class="t">{time(r.at)}</span><Icon size={16} aria-hidden="true" /><span class="tx">{r.text}</span><span class="by">{r.by || ""}</span></div>
    {:else}{#if asked && !failed}<div class="none"><Empty text="Nothing has happened here yet." /></div>{/if}{/each}
  </div>
</div>

<style>
  .act { position: absolute; inset: 0; display: flex; flex-direction: column; }
  .bar { display: flex; flex-wrap: wrap; align-items: center; gap: var(--sp-1); padding: var(--sp-2) var(--sp-3); border-bottom: 1px solid var(--border); flex: none; } .sp { flex: 1; } .two { display: inline-flex; flex: none; }   /* both or neither on the second line */
  .list { flex: 1; overflow: auto; }
  .ev { display: grid; grid-template-columns: max-content 16px minmax(0, 1fr) max-content; align-items: start; gap: var(--sp-3); min-height: 28px; padding: var(--sp-1) var(--sp-4); line-height: 1.4; border-bottom: 1px solid var(--border); font-size: var(--fs-sm); }
  .t, .by { color: var(--muted); font-variant-numeric: tabular-nums; } .ev :global(svg) { color: var(--muted); margin-top: 1px; } .tx { overflow-wrap: anywhere; }
  .ev.bad .tx, .ev.bad :global(svg) { color: var(--bad-text); } .none { padding: var(--sp-5); }
</style>
