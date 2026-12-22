<script>
  // Logs (admin): twinax's own logs on every machine of the cluster, the journal of its services and its job logs; search,
  // and follow a log as it is written. Nothing here changes anything.
  import { onMount } from "svelte";
  import { get } from "../lib/api.js";
  import { LINES, logQuery, mergeTail, prioClass, stamp } from "../lib/l6g.js";
  import { logName } from "../lib/admin.js";
  import { count } from "../lib/format.js";
  import { lget, peek } from "../panels/kit.js";
  import Field from "../ds/Field.svelte";
  import Message from "../ds/Message.svelte";
  import Segmented from "../ds/Segmented.svelte";
  import Select from "../ds/Select.svelte";
  import Wait from "../ds/Wait.svelte";
  import { i_search as Search, i_play as Play, i_pause as Pause } from "../lib/lucide.js";

  let nodes = $state(peek(null, "/manage/l6g/logs/sources")?.nodes || null), node = $state("master"), source = $state(""), lines = $state(200), q = $state(""), shown = $state("");
  let rows = $state([]), after = $state(""), follow = $state(false), msg = $state(null), busy = $state(false), box = $state(null);
  const here = $derived((nodes || []).find((n) => n.id === node));
  // Each read belongs to the choice it was asked for: `asked` grows at every new choice, and an answer that comes back
  // for an older one is dropped (a slow machine's lines were shown under the next machine's name; audit 12-08, M89).
  // One follow look at a time. `failed`: the list of logs itself could not be read; said, with Retry (M90).
  let asked = 0, tailing = false, failed = $state(false);

  async function loadSources() {
    failed = false; msg = null;
    try {
      nodes = (await lget(null, "/manage/l6g/logs/sources")).nodes;
      const n = nodes.find((x) => x.id === node) || nodes[0];
      node = n.id;
      if (!n.sources.some((s) => s.id === source)) source = n.sources[0]?.id || "";
      if (source) read();
    } catch (e) { failed = true; msg = { bad: true, text: e.message }; }
  }
  async function read() {
    if (!source) return;
    const mine = ++asked;
    busy = true; msg = null;
    try {
      const r = await get(logQuery({ node, source, lines, q: shown }));
      if (mine !== asked) return;                    // another machine or log was chosen meanwhile
      rows = r.lines; after = r.after || "";
      scrollEnd();
    } catch (e) { if (mine === asked) { msg = { bad: true, text: e.message }; rows = []; } }
    finally { if (mine === asked) busy = false; }
  }
  async function tail() {
    if (!follow || !source || busy || shown || tailing) return;
    const mine = asked;
    tailing = true;
    try {
      const r = await get(logQuery({ node, source, lines: 2000, after }));
      if (mine !== asked) return;
      if (r.lines.length) { rows = mergeTail(rows, r.lines, 2000); scrollEnd(); }
      after = r.after || after;
    } catch (e) { if (mine === asked) { follow = false; msg = { bad: true, text: e.message }; } }
    finally { tailing = false; }
  }
  function scrollEnd() { queueMicrotask(() => { if (box) box.scrollTop = box.scrollHeight; }); }
  const pickNode = (id) => { node = id; const n = nodes.find((x) => x.id === id); source = n?.sources[0]?.id || ""; rows = []; read(); };
  const pickSource = (id) => { source = id; rows = []; read(); };
  // the search runs as one types, a moment after the last key
  let wait = 0;
  const search = () => { clearTimeout(wait); wait = setTimeout(() => { if (shown === q.trim()) return; shown = q.trim(); if (shown) follow = false; read(); }, 250); };
  const named = (n) => (n.id === "master" ? "This server" : n.name) + (n.sources.length ? "" : " (cannot be read now)");
  const units = $derived(new Set(rows.map((r) => r.unit)).size > 1);      // which service wrote a line is said only where there are several
  onMount(() => { loadSources(); const t = setInterval(tail, 2000); return () => { clearInterval(t); clearTimeout(wait); }; });
</script>

<div class="ad logs">
  <div class="ad-head"><h3>Logs</h3></div>
  {#if msg}<Message tone={msg.bad ? "bad" : "info"}>{msg.text}</Message>{/if}
  {#if !nodes && failed}<div><button class="ds-btn" onclick={loadSources}>Retry</button></div>
  {:else if !nodes}<Wait rows={6} />
  {:else}
    <div class="ad-line">
      {#if nodes.length > 1}<Field label="Machine" id="lg-node"><Select id="lg-node" value={node} options={nodes.map((n) => ({ value: n.id, label: named(n) }))} onchange={(e) => pickNode(e.currentTarget.value)} /></Field>{/if}
      {#if here?.sources?.length}
        <Field label="Log" id="lg-log"><Select id="lg-log" value={source} options={here.sources.map((s) => ({ value: s.id, label: logName(s) }))} onchange={(e) => pickSource(e.currentTarget.value)} /></Field>
        <label class="ds-find"><Search size={16} /><input type="search" placeholder="Search this log" aria-label="Search this log" bind:value={q} oninput={search} maxlength="200" /></label>
        <Segmented label="Newest lines" value={lines} options={LINES.map((n) => ({ value: n, label: `${n} lines` }))} onchange={(n) => { lines = n; read(); }} />
        <button type="button" class="ds-btn" aria-pressed={follow} disabled={!!shown} title={shown ? "Clear the search to follow the log" : ""} onclick={() => (follow = !follow)}>
          {#if follow}<Pause size={16} />Stop following{:else}<Play size={16} />Follow{/if}
        </button>
      {/if}
    </div>
    {#if here?.sources?.length}
      {#if shown}<p class="ad-note" role="status">{busy ? "Searching" : `${count(rows.length, "line")} with “${shown}”`}</p>{/if}
      <div class="log" tabindex="0" role="region" aria-label="Log lines" bind:this={box} aria-busy={busy} aria-live={follow ? "polite" : "off"} data-log>
        {#each rows as r, i (i)}
          <div class="row" class:bad={prioClass(r.prio) === "bad"} class:warn={prioClass(r.prio) === "warn"}><time>{stamp(r.t)}</time>{#if r.who || units}<span class="unit">{r.who || r.unit}</span>{/if}<span class="text">{r.text}</span></div>
        {:else}{#if !busy && !shown}<p class="none">This log is empty.</p>{/if}{/each}
      </div>
    {:else}<p class="ad-note">{here?.reason ? `Its logs cannot be read now. ${here.reason}` : "This machine has no log to read."}</p>{/if}
  {/if}
</div>

<style>
  .logs { height: 100%; min-height: 420px; box-sizing: border-box; } .ad-line > .ds-find { flex: 1 1 200px; margin-top: calc(var(--fs-sm) * 1.3 + var(--sp-1)); } .ad-line > :global(.ds-seg) { margin-top: calc(var(--fs-sm) * 1.3 + var(--sp-1)); }
  .log { flex: 1; min-height: 0; overflow: auto; border: 1px solid var(--border); border-radius: var(--r-box); background: var(--term-bg); color: var(--term-text); font: var(--fs-xs) / 1.5 var(--font-mono); padding: var(--sp-2) var(--sp-3); }
  .row { display: flex; gap: var(--sp-3); white-space: pre-wrap; overflow-wrap: anywhere; } .row > * { flex: none; } .row > .text { flex: 1; min-width: 0; }
  .row time, .unit, .none { color: var(--term-muted); } .none { margin: 0; } .unit { max-width: 220px; }
  .row.bad .text { color: var(--term-del); } .row.warn .text { color: var(--term-warn); }
</style>
