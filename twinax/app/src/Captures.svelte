<script>
  // The captures of this server, named by the cable end they record (rows 13, 78): plain rows, stopped, read and downloaded here.
  import PacketViewer from "./PacketViewer.svelte";
  import Chip from "./ds/Chip.svelte";
  import Message from "./ds/Message.svelte";
  import Empty from "./ds/Empty.svelte";
  import { get, post } from "./lib/api.js";
  import { captureName } from "./lib/captures.js";
  import { i_square as Square, i_list as List, i_download as Download, i_trash as Trash } from "./lib/lucide.js";
  let { labPath = null, lab = null, active = false, ask = () => {} } = $props();
  let disk = $state(null), caps = $state([]), viewing = $state(null), err = $state(""), refused = $state(""), asked = $state(false);
  // the server keeps every lab's captures: this lab's come first, the rest are one line away
  const isMine = (c) => (c.lab && lab?.id ? c.lab === lab.id : !!lab?.nodes?.[String(c.id).split("-")[1]]);
  const mine = $derived(caps.filter(isMine)), others = $derived(caps.filter((c) => !isMine(c)));
  const viewed = $derived(caps.find((c) => c.id === viewing));
  async function load() { try { caps = await get("/capture"); err = ""; } catch (e) { err = e.message; } asked = true; disk = await get("/capture/disk").catch(() => null); }
  $effect(() => { if (!active && !viewing) return; load(); const t = setInterval(load, 3000); return () => clearInterval(t); });
  // the list's next good answer clears the list's own fault, never what the server said to a Stop or a Delete
  async function stop(id) { refused = ""; try { await post("/capture/stop", { id }); } catch (e) { refused = e.message; } load(); }
  const drop = (c) => ask({ title: `Delete the capture of ${captureName(c, lab)}?`, text: "The file is removed from the server.", ok: "Delete", danger: true,
    fn: async () => { refused = ""; try { await post("/capture/stop", { id: c.id, delete: true }); } catch (e) { refused = e.message; } load(); } });
  const size = (b) => (b > 1048576 ? `${(b / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(b / 1024))} KB`);
  const at = (c) => { const t = c.started || Number(String(c.id).split("-")[0]); if (!(t > 1e9)) return "";
    const d = new Date(t * (t < 1e12 ? 1000 : 1)), day = d.toDateString() === new Date().toDateString() ? "" : `${d.toLocaleDateString([], { day: "numeric", month: "short" })}, `;
    return `${day}${d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}, `; };
</script>

{#snippet line(c)}
    <div class="cap" data-cap={c.id}>
      <div class="what"><b>{captureName(c, lab)}</b><small>{at(c)}{size(c.bytes)}{c.filter ? `, filter ${c.filter}` : ""}{c.why ? `. It ended early: ${c.why}.` : ""}</small></div>
      <Chip tone={c.running ? "bad" : "neutral"}>{c.running ? "Recording" : "Stopped"}</Chip>
      {#if c.running}<button class="ds-btn s" onclick={() => stop(c.id)}><Square size={16} />Stop</button>{/if}
      <button class="ds-btn s" onclick={() => (viewing = c.id)}><List size={16} />View</button>
      <a class="ds-btn s" href="/api/twinax/capture/download?id={encodeURIComponent(c.id)}"><Download size={16} />Download</a>
      {#if !c.running}<button class="ds-btn s quiet icon" title="Delete" aria-label="Delete the capture of {captureName(c, lab)}" onclick={() => drop(c)}><Trash size={16} /></button>{/if}
    </div>
{/snippet}

<div class="caps" data-captures>
  {#if refused || err}<Message tone="bad">{refused || err}</Message>{/if}
  {#if disk?.warn}<Message tone="warn">The server's disk is nearly full ({size(disk.free)} free). Captures here use {size(disk.used)}: delete the ones you no longer need.</Message>{/if}
  {#each mine as c (c.id)}{@render line(c)}
  {:else}{#if asked && !err}<div class="none"><Empty text="No captures of this lab yet. Right-click a cable and choose Start capture." /></div>{/if}{/each}
  {#if others.length}<details class="others ds-details"><summary>{others.length} of other labs</summary>{#each others as c (c.id)}{@render line(c)}{/each}</details>{/if}
</div>
{#if viewed}<PacketViewer cap={{ ...viewed, label: captureName(viewed, lab) }} {labPath} onStop={() => stop(viewed.id)} onClose={() => (viewing = null)} />{/if}

<style>
  .caps { position: absolute; inset: 0; overflow: auto; }
  .cap { display: flex; flex-wrap: wrap; align-items: center; gap: var(--sp-2); min-height: 52px; padding: var(--sp-2) var(--sp-4); border-bottom: 1px solid var(--border); }
  .what { flex: 1 1 12rem; min-width: 0; display: flex; flex-direction: column; } b, small { overflow-wrap: anywhere; } small { color: var(--muted); font-size: var(--fs-sm); font-variant-numeric: tabular-nums; }
  .others summary { padding: var(--sp-3) var(--sp-4); } .none { padding: var(--sp-5); }
</style>
