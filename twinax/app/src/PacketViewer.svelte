<script>
  // Wireshark-like viewer for one capture: filter bar, virtualised packet list (pages of 100 loaded as you scroll),
  // layer tree and bytes of the packet chosen (row 78). A live capture refreshes every 2 s while "Follow" is on.
  import Message from "./ds/Message.svelte";
  import Dialog from "./ds/Dialog.svelte";
  import Chip from "./ds/Chip.svelte";
  import Field from "./ds/Field.svelte";
  import Empty from "./ds/Empty.svelte";
  import { count } from "./lib/format.js";
  import { deviceFilter } from "./lib/captures.js";
  import { get } from "./lib/api.js";
  import { lget } from "./panels/kit.js";
  import { i_download as Download, i_square as Square } from "./lib/lucide.js";

  let { cap, labPath = null, onStop = null, onClose = () => {} } = $props();

  const PAGE = 100, ROW = 22;
  const PRESETS = [["All", ""], ["ARP", "arp"], ["ICMP", "icmp || icmpv6"], ["DNS", "dns"], ["HTTP", "http"], ["TCP SYN", "tcp.flags.syn == 1 && tcp.flags.ack == 0"]];

  let filter = $state(""), applied = $state(""), error = $state("");
  let total = $state(0), truncated = $state(false), ver = $state(0);
  let scrollTop = $state(0), viewH = $state(400);
  let selected = $state(null), detail = $state(null), detailErr = $state("");
  let follow = $state(true), devFilter = $state("");
  let listEl = $state(null);
  let rows = [], loaded = new Set(), gen = 0;

  const id = $derived(cap.id);
  const first = $derived(Math.max(0, Math.floor(scrollTop / ROW) - 6));
  const last = $derived(Math.min(total, Math.ceil((scrollTop + viewH) / ROW) + 6));
  const visible = $derived.by(() => { ver; const out = []; for (let i = first; i < last; i++) out.push(rows[i] || { skeleton: i }); return out; });

  // the columns of text: as wide as the longest one read so far (the rows are drawn one by one, so each needs the same width)
  const cols = $derived.by(() => { ver; const w = { src: 15, dst: 15, proto: 9, info: 20 };
    for (const r of rows) if (r) for (const k in w) w[k] = Math.max(w[k], String(r[k] ?? "").length);
    return `--src:calc(${w.src} * 1ch);--dst:calc(${w.dst} * 1ch);--proto:calc(${w.proto} * 1ch);--info:calc(${w.info} * 1ch)`; });

  let asked = 0;                                             // answers still on their way
  async function fetchPage(p, g) {
    asked++;
    try {
      const r = await get(`/capture/packets?id=${encodeURIComponent(id)}&offset=${p * PAGE}&limit=${PAGE}&filter=${encodeURIComponent(applied)}`);
      if (g !== gen) return;
      r.rows.forEach((row, i) => { rows[p * PAGE + i] = row; });
      const grew = r.total !== total;
      total = r.total; truncated = r.truncated; error = ""; ver++;
      if (grew && follow && cap.running && listEl) queueMicrotask(() => { listEl.scrollTop = listEl.scrollHeight; });
    } catch (e) {
      if (g !== gen) return;
      loaded.delete(p);
      error = e.message;
    } finally { asked--; }
  }
  function need() {
    if (error && !loaded.size) return;
    const to = Math.max(last, Math.min(PAGE, total || PAGE));
    for (let p = Math.floor(first / PAGE); p <= Math.floor(Math.max(0, to - 1) / PAGE); p++) {
      if (!loaded.has(p)) { loaded.add(p); fetchPage(p, gen); }
    }
  }
  $effect(() => { first; last; total; applied; need(); });

  function reset(keep) {
    gen++; loaded.clear(); error = "";                      // one failed refresh never ends the list
    if (!keep) { rows = []; total = 0; ver++; if (listEl) listEl.scrollTop = 0; }
    need();
  }
  function apply(f = filter) {
    filter = f; applied = f.trim(); error = ""; selected = null; detail = null;
    reset(false);
  }
  $effect(() => {
    if (!(cap.running && follow)) return;
    const t = setInterval(() => asked || reset(true), 2000);
    return () => clearInterval(t);
  });

  async function select(row) {
    if (!row || row.skeleton !== undefined) return;
    selected = row.no; detailErr = ""; detail = null;
    const n = row.no;
    try {
      const d = await get(`/capture/packet?id=${encodeURIComponent(id)}&n=${n}`);
      if (selected === n) detail = d;
    } catch (e) { if (selected === n) detailErr = e.message; }
  }

  // "Only this device": every address learned for the node this capture was taken on (id = time-node-interface)
  $effect(() => {
    const [, node, port] = String(id).split("-");
    if (!labPath || node === undefined) return;
    lget(labPath, "/lab/addrs").then((a) => {
      const ifs = a?.[node] || {};
      devFilter = deviceFilter(Object.values(ifs), ifs[port]);
    }).catch(() => { devFilter = ""; });
  });

  function kind(r) {
    const p = (r.proto || "").toUpperCase();
    if (p === "ARP") return "arp";
    if (p.startsWith("ICMP")) return "icmp";
    if (p === "DNS" || p === "MDNS" || p === "LLMNR") return "dns";
    if (p.startsWith("HTTP")) return "http";
    return "";
  }
  const secs = (t) => t.toFixed(6);
</script>

<Dialog open title={cap.label} size="xl" tall flush data-packet-viewer onclose={onClose}>
  <div class="viewer">
    <form class="bar" onsubmit={(e) => { e.preventDefault(); apply(); }}>
      <div class="flt"><Field label="Filter" id="pv-filter">
        <input id="pv-filter" class="ds-input" bind:value={filter} placeholder="for example tcp.port == 80" maxlength="200" spellcheck="false" autocomplete="off" aria-invalid={error ? "true" : undefined} /></Field></div>
      <button class="ds-btn" type="submit">Apply</button>
      <span class="sp"></span>
      <Chip tone={cap.running ? "bad" : "neutral"}>{cap.running ? "Live" : "Stopped"}</Chip>
      {#if cap.running}
        <label class="ds-check"><input type="checkbox" bind:checked={follow} />Follow</label>
        {#if onStop}<button type="button" class="ds-btn" data-capture-stop onclick={onStop}><Square size={16} />Stop capture</button>{/if}
      {/if}
      <a class="ds-btn" href="/api/twinax/capture/download?id={encodeURIComponent(id)}"><Download size={16} />Download</a>
    </form>
    <div class="quick" role="group" aria-label="Ready filters">
      {#each devFilter ? [...PRESETS, ["Only this device", devFilter]] : PRESETS as [name, f]}
        <button type="button" class="ds-btn s quiet" aria-pressed={applied === f} onclick={() => apply(f)}>{name}</button>
      {/each}
    </div>

    {#if error}<Message tone="bad">{error}</Message>{/if}
    <div class="list" style={cols} bind:this={listEl} bind:clientHeight={viewH} onscroll={(e) => (scrollTop = e.currentTarget.scrollTop)}>
    <div class="grid head"><span>Number</span><span>Time</span><span>Source</span><span>Destination</span><span>Protocol</span><span>Length</span><span>Info</span></div>
      <div style="height:{total * ROW}px; position:relative">
        <div style="position:absolute; top:{first * ROW}px; left:0; min-width:100%">
          {#each visible as r (r.no ?? `s${r.skeleton}`)}
            {#if r.skeleton !== undefined}
              <div class="grid row skel"><span></span></div>
            {:else}
              <div class="grid row {kind(r)}" class:sel={selected === r.no} onclick={() => select(r)} role="row" tabindex="-1"
                   onkeydown={(e) => { if (e.key === "Enter") select(r); }}>
                <span>{r.no}</span><span>{secs(r.time)}</span><span>{r.src}</span><span>{r.dst}</span><span>{r.proto}</span><span>{r.len}</span><span>{r.info}</span>
              </div>
            {/if}
          {/each}
        </div>
      </div>
      {#if !total && !error}<div class="empty"><Empty text={applied ? "No packet matches this filter." : cap.running ? "No packets yet." : "This capture holds no packets."} /></div>{/if}
    </div>
    <div class="count">{count(total, "packet")}{applied ? " shown" : ""}{truncated ? ". The list is cut short: narrow the filter." : ""}</div>

    {#if selected}<div class="detail">
      {#snippet node(n, depth)}
        {#if n.c.length}
          <details open={depth === 0 && n.k !== "frame"}><summary>{n.k}</summary>
            {#each n.c as ch}{@render node(ch, depth + 1)}{/each}
          </details>
        {:else}
          <div class="leaf"><span class="k">{n.k}</span>{#if n.v !== null}<span class="v">{n.v}</span>{/if}</div>
        {/if}
      {/snippet}
      <div class="tree">
        {#if detail}
          {#each detail.layers as l}{@render node(l, 0)}{/each}
        {:else if detailErr}<Message tone="bad">{detailErr}</Message>
        {/if}
      </div>
      <pre class="hex" aria-label="Bytes of packet {selected}">{detail?.hex || ""}</pre>
    </div>{/if}
  </div>
</Dialog>

<style>
  .viewer { height: 100%; min-height: 0; display: flex; flex-direction: column; color: var(--text); }   /* inside the shared Dialog */
  .bar { display: flex; flex-wrap: wrap; align-items: flex-end; gap: var(--sp-2); padding: var(--sp-3) var(--sp-4) var(--sp-2); flex: none; }
  .bar > :global(.ds-chip), .bar > label { align-self: center; margin-top: var(--sp-5); }
  .flt { flex: 1 1 260px; max-width: 440px; } .flt input { font-family: var(--font-mono); } .sp { flex: 1; }
  .quick { display: flex; flex-wrap: wrap; gap: var(--sp-1); padding: 0 var(--sp-4) var(--sp-2); flex: none; }
  .quick [aria-pressed="true"] { background: var(--accent-soft); color: var(--accent-text); }
  .grid { display: grid; grid-template-columns: 64px 92px var(--src) var(--dst) var(--proto) 64px var(--info); gap: 0 var(--sp-3); padding: 0 var(--sp-4); align-items: center; font-family: var(--font-mono); font-size: var(--fs-xs); }
  .grid span { white-space: nowrap; }
  .head { position: sticky; top: 0; z-index: 1; width: max-content; min-width: 100%; padding-top: var(--sp-1); padding-bottom: var(--sp-1); background: var(--panel-2); border-bottom: 1px solid var(--border); font-weight: 700; color: var(--muted); }
  .list { flex: 1 1 45%; min-height: 120px; overflow: auto; position: relative; }
  .row { height: 22px; cursor: default; user-select: none; }
  .row.skel { color: var(--faint); }
  .row.arp { background: var(--warn-soft); }
  .row.icmp { background: var(--info-soft); }
  .row.dns { background: var(--accent-soft); }
  .row.http { background: var(--ok-soft); }
  .row:hover { box-shadow: inset 0 0 0 1px var(--border-strong); }
  .row.sel { background: var(--accent); color: var(--on-accent); }
  .empty { padding: var(--sp-4); }
  .count { flex: none; padding: var(--sp-1) var(--sp-4); font-size: var(--fs-xs); color: var(--muted); border-top: 1px solid var(--border); border-bottom: 1px solid var(--border); background: var(--panel-2); }
  .detail { flex: 1 1 40%; min-height: 120px; display: grid; grid-template-columns: 1fr 1fr; min-width: 0; }
  .tree, .hex { overflow: auto; padding: var(--sp-2) var(--sp-4); font: var(--fs-xs) var(--font-mono); margin: 0; }
  .tree { border-right: 1px solid var(--border); }
  .hex { white-space: pre; color: var(--muted); }
  details { margin-left: var(--sp-4); }
  .tree > details { margin-left: 0; }
  summary { cursor: pointer; font-weight: 700; padding: 0; }
  .leaf { margin-left: var(--sp-4); padding: 0; overflow-wrap: anywhere; }
  .leaf .k { color: var(--muted); }
  .leaf .v { margin-left: var(--sp-2); color: var(--accent-text); }
</style>
