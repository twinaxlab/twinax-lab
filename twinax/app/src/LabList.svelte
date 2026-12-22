<script>
  // One of the lab's two lists, over the drawing (which stays as it was behind it). The selection is the lab's own: what is
  // picked here is picked in the topology and shown beside it. A click picks a row, Ctrl or Shift and the boxes pick several,
  // a double-click opens a console (a device) or its quality (a cable), a right-click gives the same menu as on the drawing.
  import { onMount, untrack, tick as drawn } from "svelte";
  import DeviceIcon from "./DeviceIcon.svelte";
  import Segmented from "./ds/Segmented.svelte";
  import Empty from "./ds/Empty.svelte";
  import { deviceRows, cableRows, SHOWS, attention, sift, deviceWords, cableWords, order, pick, STEP } from "./lib/lablist.js";
  import { measured, templateLabel, machineName, count, NONE } from "./lib/format.js";
  import { isSwitch } from "./lib/l6f.js";
  import { dur } from "./panels/kit.js";
  import { i_search as SearchIcon, i_play as Play, i_square as Square, i_square_terminal as Terminal, i_gauge as Gauge, i_radio as Radio, i_chevron_up as Up, i_chevron_down as Down } from "./lib/lucide.js";
  // what: "devices" | "cables". live: the state sets the app holds; rows: each device's /lab row
  let { what = "devices", lab, links = [], live = {}, rows = {}, runtime = null, running = new Set(), placement = {}, machines = null, devices = [], selection = [], commands = [], ctx, onSelect = () => {}, onPick = () => {}, onMenu = () => {}, onConsole = () => {} } = $props();
  const isDev = $derived(what === "devices"), kind = $derived(isDev ? "n" : "l");
  // one view for as long as it lives (App keys it by the view), so these start from it and are never reset
  let q = $state(""), show = $state("all"), key = $state(untrack(() => (what === "devices" ? "name" : "from"))), down = $state(false), shown = $state(STEP), from = null;

  const many = $derived((machines?.length || 0) > 1);
  const cabled = $derived.by(() => { const m = new Map(); for (const l of links) for (const e of [l.a, l.b]) if (e.node !== undefined) m.set(Number(e.node), (m.get(Number(e.node)) || 0) + 1); return m; });
  const all = $derived(isDev
    ? deviceRows(lab, live, rows, { type: (n) => templateLabel(n.template, devices, n.image), where: (n) => machineName(placement[n.id]?.id ? placement[n.id] : { id: "master" }), wired: (n) => cabled.get(Number(n.id)) || 0 })
    : cableRows(lab, links, runtime, running));
  const KEYS = { from: (r) => `${r.a.name} ${r.a.port}`, to: (r) => `${r.b.name} ${r.b.port}`, rec: (r) => (r.capturing ? "a" : "") };
  const list = $derived(order(sift(isDev ? all.filter(SHOWS[show]) : all, q, isDev ? deviceWords : cableWords), KEYS[key] || key, down));
  const bad = $derived(isDev ? all.filter(attention).length : 0), on = $derived(isDev ? all.filter(SHOWS.up).length : 0);
  const sel = $derived(selection.filter((k) => k.startsWith(`${kind}:`)).map((k) => (isDev ? Number(k.slice(2)) : k.slice(2))));
  const set = $derived(new Set(sel));
  const choose = (ids) => onSelect(ids.map((id) => `${kind}:${id}`));
  function click(e, r) { choose(pick(sel, list.map((x) => x.id), r.id, { ctrl: e.ctrlKey || e.metaKey, shift: e.shiftKey, from })); if (!e.shiftKey) from = r.id; if (isDev && !e.ctrlKey && !e.metaKey && !e.shiftKey) onPick(`n:${r.id}`); }
  const tick = (r) => { choose(pick(sel, [], r.id, { ctrl: true })); from = r.id; };
  function sort(k) { if (key === k) down = !down; else { key = k; down = false; } }
  let rowsEl = $state(null);
  onMount(() => {                                           // opened with something chosen on the drawing: the list opens at it
    const i = sel.length ? list.findIndex((r) => r.id === sel[0]) : -1;
    if (i < 0) return;
    while (shown <= i) shown += STEP;
    drawn().then(() => rowsEl?.querySelector("tr.on")?.scrollIntoView({ block: "nearest" }));
  });
  const more = (e) => { const el = e.currentTarget; if (el.scrollTop + el.clientHeight > el.scrollHeight - 400 && shown < list.length) shown += STEP; };
  function menu(e, r) { e.preventDefault(); if (!set.has(r.id)) choose([r.id]); onMenu(isDev ? "node" : "link", isDev ? r.node : r.link, e); }

  // ---- what can be done with the picked rows; the reason is said when a button is off
  const picked = $derived(all.filter((r) => set.has(r.id)));
  const why = (c, t) => { const x = c?.enabled(ctx, t); return x === true || x === undefined ? "" : x || ""; };
  const cmd = (id) => commands.find((c) => c.id === id);
  const none = $derived(picked.length ? "" : `Pick one or more ${isDev ? "devices" : "cables"} first`);
  const toStart = $derived(isDev ? picked.filter((r) => ["stopped", "failed"].includes(r.state)) : []), toStop = $derived(isDev ? picked.filter(SHOWS.up) : []);
  const toOpen = $derived(isDev ? picked.filter((r) => ["running", "booting"].includes(r.state) && !isSwitch(r.node)) : []);
  const power = (op, rs) => ctx.send({ op, nodes: rs.map((r) => r.id) });
  const shape = $derived(isDev ? [] : picked.filter((r) => !r.link.serial)), rec = $derived(shape.filter((r) => r.capturing));
  // the traffic switch says what the server last said, never what was pressed; a pulled cable has no traffic to stop
  const flow = $derived(shape.filter((r) => r.state !== "pulled")), carries = $derived(flow.length > 0 && flow.every((r) => r.state !== "held"));
  let switching = $state(false);
  async function traffic() {
    const up = !carries;
    switching = true;
    try { for (const r of flow) if ((r.state !== "held") !== up) await ctx.act("linkstate", { link: r.link, up }); } finally { switching = false; }
  }
</script>

{#snippet sorter(k, label, cls = "")}<button class="ds-th {cls}" onclick={() => sort(k)}>{label}{#if key === k}{#if down}<Down size={16} />{:else}<Up size={16} />{/if}{/if}</button>{/snippet}
{#snippet head(k, label, cls = "")}
  <th class={cls} aria-sort={key === k ? (down ? "descending" : "ascending") : undefined}>{@render sorter(k, label)}</th>
{/snippet}

<section class="list" data-lablist={what} aria-label={isDev ? "Devices" : "Cables"}>
  <div class="bar">
    <label class="ds-find s"><SearchIcon size={16} /><input placeholder={isDev ? "Find a device" : "Find a cable"} aria-label={isDev ? "Find a device" : "Find a cable"} bind:value={q} data-lablist-find /></label>
    {#if isDev}<Segmented label="Which devices" bind:value={show} options={[{ value: "all", label: `All ${all.length}` }, { value: "up", label: `Running ${on}` }, { value: "bad", label: `Needs attention ${bad}` }]} />{/if}
    <span class="sp"></span>
    {#if isDev}
      <button class="ds-btn s" data-do="start" disabled={!toStart.length} title={none || (toStart.length ? "" : "They run already")} onclick={() => power("start", toStart)}><Play size={16} />Start</button>
      <button class="ds-btn s" data-do="stop" disabled={!toStop.length} title={none || (toStop.length ? "" : "None of them runs")} onclick={() => power("stop", toStop)}><Square size={16} class="stop" />Stop</button>
      <button class="ds-btn s" data-do="console" disabled={!toOpen.length} title={none || (toOpen.length ? "" : "None of them runs")} onclick={() => onConsole(toOpen.map((r) => r.node))}><Terminal size={16} />Open console</button>
    {:else}
      <button type="button" class="ds-switch" data-do="traffic" role="switch" aria-checked={carries} disabled={!flow.length || switching} title={none || (flow.length ? "" : shape.length ? "A pulled cable carries nothing: plug it back first" : "A serial cable has no traffic to stop")} onclick={traffic}><span class="track"></span>Carries traffic</button>
      <button class="ds-btn s" data-do="quality" disabled={!shape.length} title={none || (shape.length ? "" : "A serial cable has no quality to set")} onclick={() => ctx.open("quality", { link: shape[0].link, links: shape.map((r) => r.link) })}><Gauge size={16} />Quality</button>
      {#if rec.length}<button class="ds-btn s" data-do="capstop" onclick={() => rec.forEach((r) => ctx.act("capstop", r.link))}><Square size={16} />Stop capture</button>
      {:else}<button class="ds-btn s" data-do="capture" disabled={!shape.length} title={none} onclick={() => ctx.open("capture", { links: shape.map((r) => r.link) })}><Radio size={16} />Start capture</button>{/if}
    {/if}
  </div>
  <div class="rows" bind:this={rowsEl} onscroll={more} role="region" tabindex="0" aria-label={isDev ? "Devices list" : "Cables list"}>
    <table class="ds-table">
      <thead><tr>
        <th class="tick"><input type="checkbox" aria-label="Pick all" checked={list.length > 0 && list.every((r) => set.has(r.id))} indeterminate={sel.length > 0 && !list.every((r) => set.has(r.id))} onchange={(e) => choose(e.currentTarget.checked ? list.map((r) => r.id) : [])} /></th>
        {#if isDev}<th aria-sort={key === "name" || key === "type" ? (down ? "descending" : "ascending") : undefined}>{@render sorter("name", "Device")}{@render sorter("type", "Type", "second")}</th>{@render head("label", "State")}{@render head("up", "Running for", "num")}{@render head("cpu", "CPU", "num")}{@render head("mem", "Memory", "num")}{#if many}{@render head("where", "Runs on", "wide")}{/if}{@render head("cables", "Cables", "num wide")}
        {:else}{@render head("from", "From")}{@render head("to", "To")}{@render head("label", "State")}{@render head("quality", "Quality")}{@render head("rec", "Capture")}{/if}
      </tr></thead>
      <tbody>
        {#each list.slice(0, shown) as r (r.id)}
          <tr class:on={set.has(r.id)} data-row={r.id} onclick={(e) => click(e, r)} ondblclick={() => (isDev ? onConsole([r.node]) : !r.link.serial && cmd("link.quality").run(ctx, r.link))} oncontextmenu={(e) => menu(e, r)}>
            <td class="tick"><input type="checkbox" aria-label="Pick {isDev ? r.name : `${r.a.name} to ${r.b.name}`}" checked={set.has(r.id)} onclick={(e) => e.stopPropagation()} onchange={() => tick(r)} /></td>
            {#if isDev}
              <td><button class="ds-name" onclick={(e) => { e.stopPropagation(); click(e, r); }}><DeviceIcon name={r.node.icon || r.node.template} size={22} /><span class="two">{r.name}<small>{r.type}</small></span></button></td>
              <td title={r.why}><span class="ds-state {{ running: "run", booting: "boot", starting: "boot", failed: "fail", unavailable: "warn", stopped: "off" }[r.state]}">{r.label}</span></td>
              <td class="num">{r.up == null ? NONE : dur(r.up)}</td><td class="num">{measured(r.cpu, "%")}</td><td class="num">{measured(r.mem, " MB")}</td>
              {#if many}<td class="muted wide">{r.where || NONE}</td>{/if}<td class="num muted wide">{r.cables} of {r.ports}</td>
            {:else}
              {#each [r.a, r.b] as e, i (i)}<td>{#if i === 0}<button class="ds-name" onclick={(ev) => { ev.stopPropagation(); click(ev, r); }}>{e.name}</button>{:else}<b>{e.name}</b>{/if} <span class="muted">{e.port}</span></td>{/each}
              <td><span class="ds-state {{ up: "run", held: "fail", pulled: "warn", off: "off" }[r.state]}">{r.label}</span></td>
              <td class:muted={r.quality === NONE}>{r.quality}</td><td class:muted={!r.capturing}>{#if r.capturing}<span class="ds-chip info">Recording</span>{:else}{NONE}{/if}</td>
            {/if}
          </tr>
        {/each}
      </tbody>
    </table>
    {#if !list.length}<div class="none"><Empty text={!all.length ? (isDev ? "No devices yet. Pick Device in the topology." : "No cables yet. Pick Cable in the topology.") : q ? `Nothing matches "${q}".` : show === "bad" ? "No device needs attention." : "No device is running."} /></div>{/if}
  </div>
  {#if sel.length > 1}<p class="said" role="status">{count(sel.length, isDev ? "device" : "cable")} picked</p>{/if}
</section>

<style>
  .list { position: absolute; inset: 0; z-index: 8; display: flex; flex-direction: column; background: var(--panel); }
  .bar { display: flex; align-items: center; flex-wrap: wrap; gap: var(--sp-2); padding: var(--sp-3); } .sp { flex: 1; }
  .rows { flex: 1; min-height: 0; overflow: auto; border-top: 1px solid var(--border); --row-h: 36px; }
  /* the type is the device's second line, muted and whole (row 21); the list's rows are taller for it */
  .rows:has(.two) { --row-h: 48px; } .two { display: flex; flex-direction: column; align-items: flex-start; line-height: 1.3; text-align: left; }
  .two small { color: var(--muted); font: var(--fw-regular) var(--fs-sm)/1.3 var(--font-ui); }
  th .second { display: flex; padding-top: 0; font-weight: var(--fw-regular); }   /* the heading stands as its cells do: the type under the device */
  tbody tr { cursor: default; } .tick { width: 36px; padding-right: 0; } .tick input { display: block; width: 16px; height: 16px; margin: 0; accent-color: var(--accent); }
  td { white-space: nowrap; } td.wide { max-width: 220px; white-space: normal; overflow-wrap: anywhere; } .muted { color: var(--muted); }
  th.num button { justify-content: flex-end; width: 100%; }
  .none { padding: var(--sp-5); } .said { margin: 0; padding: var(--sp-2) var(--sp-3); border-top: 1px solid var(--border); color: var(--muted); font-size: var(--fs-sm); }
  @container stage (width < 53.75rem) { .wide { display: none; } }
</style>
