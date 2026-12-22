<script>
  // What is selected, in one strip above the side panel: its picture, its name (a device's is edited in place), how it stands,
  // and what can be done with it. The actions are the right-click menu's own commands, never copies.
  import { untrack } from "svelte";
  import Button from "./ds/Button.svelte";
  import Menu from "./Menu.svelte";
  import DeviceIcon from "./DeviceIcon.svelte";
  import { LABEL } from "./lib/devstate.js";
  import { glyphIcon, isOutside, netGlyph, netWord } from "./lib/glyphs.js";
  import { count, templateLabel } from "./lib/format.js";
  import { dur } from "./panels/kit.js";
  import { i_pencil as Pencil, i_play as Play, i_square as Square, i_ellipsis as More, i_x as Hide, i_globe as Globe } from "./lib/lucide.js";
  // node | link | net | null (nothing): what is selected. how: the device's (lib/devstate.js). row: its /lab row
  let { node = null, link = null, net = null, many = 0, how = null, row = null, pic = "", title = "", devices = [], commands = [], ctx, onHide = () => {} } = $props();
  const editable = $derived(ctx?.role !== "user");
  let naming = $state(false), v = $state(""), err = $state(""), open = $state(false), wrap = $state(null);
  $effect(() => { node?.id; link?.id; untrack(() => { naming = false; err = ""; open = false; }); });
  function startName() { if (!editable) return; v = node.name; err = ""; naming = true; }
  function saveName() {
    const t = v.trim();
    if (!t) { err = "A device needs a name"; return; }
    if (t !== node.name) ctx.send({ op: "set_node", id: node.id, attrs: { name: t } });     // one step for Ctrl+Z
    naming = false;
  }
  const focusSelect = (el) => { el.focus(); el.select(); };
  const MARK = { running: "run", booting: "boot", starting: "boot", failed: "fail", unavailable: "warn", stopped: "off" };
  const isUp = $derived(["running", "booting"].includes(how?.name));
  const going = $derived(isUp || how?.name === "starting");
  const cmd = (id) => commands.find((c) => c.id === id);
  const why = (c, t) => { const r = c?.enabled(ctx, t); return r === true ? "" : r || ""; };
  const target = $derived(node || link);
  const items = $derived(commands.filter((c) => c.scope === (node ? "node" : "link") && !["node.start", "node.stop"].includes(c.id)));
  const page = $derived(node ? cmd("node.web") : null);       // a device with a web page has it one click away (batch 3 design)
  const power = $derived(node ? cmd(going ? "node.stop" : "node.start") : null);
  function done() { open = false; wrap?.querySelector("button")?.focus(); }
</script>

<svelte:document onpointerdown={(e) => { if (open && !wrap?.contains(e.target)) open = false; }} />

<header class="facts" data-facts-strip>
  {#if node}
    <span class="pic"><DeviceIcon name={node.icon || node.template} src={pic} size={36} /></span>
    <div class="who">
      {#if naming}
        <input class="ds-input" data-rename bind:value={v} use:focusSelect aria-label="Device name"
               onkeydown={(e) => { if (e.key === "Enter") { e.preventDefault(); saveName(); } else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); naming = false; } }} onblur={() => { if (naming) saveName(); }} />
        {#if err}<small class="bad" role="alert">{err}</small>{/if}
      {:else}
        <h2><button data-name title={editable ? `Rename ${node.name}` : node.name} disabled={!editable} onclick={startName}><span>{node.name}</span>{#if editable}<Pencil size={16} />{/if}</button></h2>
        <span class="type">{templateLabel(node.template, devices, node.image)}</span>
      {/if}
      <span class="ds-state {MARK[how.name]} how" data-state={how.name}>{LABEL[how.name]}{#if isUp && row?.uptime_s != null}{` for ${dur(row.uptime_s)}`}{/if}</span>
    </div>
  {:else if link}
    <div class="who"><h2 class="long">{title}</h2><span class="type">Cable</span></div>
  {:else if net}
    <span class="pic"><DeviceIcon net name={glyphIcon(netGlyph(net))} size={36} /></span><div class="who"><h2>{net.name}</h2><span class="type">{isOutside(net) ? "Cloud, leads out of the lab" : net.type === "ovs" ? "Open vSwitch" : netWord(net) === "cloud" ? "Cloud, stays inside the lab" : "Unmanaged switch"}</span></div>
  {:else if many}<div class="who"><h2>{count(many, "item")} selected</h2></div>
  {:else}
    <div class="who"><h2>Nothing selected</h2><span class="type">Click a device, a cable or a switch</span></div>
  {/if}
  <div class="do">
  {#if node}
    {#if power}<Button size="s" data-cmd={power.id} disabled={!!why(power, node)} title={why(power, node) || power.label} onclick={() => power.run(ctx, node)}>{#if going}<Square size={16} class="stop" />{:else}<Play size={16} />{/if}{power.label}</Button>{/if}
    {#if page?.visible(ctx, node)}<Button size="s" class="ds-btn s icon" data-cmd={page.id} disabled={!!why(page, node)} aria-label={page.label} title={why(page, node) || page.label} onclick={() => page.run(ctx, node)}><Globe size={16} /></Button>{/if}
  {/if}
  {#if target}
    <div class="wrap" bind:this={wrap}>
      <Button size="s" class="ds-btn s icon" data-facts-more aria-label="More for this {node ? "device" : "cable"}" title="More" aria-haspopup="menu" aria-expanded={open} onclick={() => (open = !open)}><More size={16} /></Button>
      {#if open}<div class="drop"><Menu plain {items} {ctx} {target} onDone={done} /></div>{/if}
    </div>
  {/if}
  <Button size="s" class="ds-btn s icon" data-side-hide aria-label="Hide this side" title="Hide this side" onclick={onHide}><Hide size={16} /></Button>
  </div>
</header>

<style>
  .facts { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; align-items: center; align-content: center; min-height: 3.5rem; padding: var(--sp-2) var(--sp-3) var(--sp-2) var(--sp-4); background: var(--panel); border-bottom: 1px solid var(--border); flex: none; }
  /* the buttons stand beside the name; what is under it has the whole width (a type took three lines in a narrow side) */
  .who { display: contents; } .who > * { grid-column: 2 / -1; } .who > :first-child { grid-column: 2; grid-row: 1; } .pic { grid-column: 1; grid-row: 1 / span 3; margin-right: var(--sp-3); line-height: 0; }
  .do { grid-column: 3; grid-row: 1; display: flex; gap: var(--sp-2); margin-left: var(--sp-3); }
  h2 { margin: 0; font: var(--fw-strong) var(--fs-lg)/1.3 var(--font-display); overflow-wrap: anywhere; }
  h2.long { font-size: var(--fs-md); }
  h2 button { display: flex; align-items: center; gap: var(--sp-1); max-width: 100%; padding: 0; border: 0; background: none; color: var(--text); font: inherit; text-align: left; cursor: text; } h2 button:disabled { cursor: default; }
  h2 button span { min-width: 0; } h2 button :global(svg) { color: var(--muted); flex: none; opacity: 0; } h2 button:is(:hover, :focus-visible) :global(svg) { opacity: 1; }
  .type { display: block; color: var(--muted); font-size: var(--fs-sm); overflow-wrap: anywhere; }
  .how { white-space: normal; font-size: var(--fs-sm); font-variant-numeric: tabular-nums; }
  .bad { color: var(--bad-text); } .do > :global(.ds-btn), .wrap { flex: none; }
  .wrap { position: relative; } .drop { position: absolute; right: 0; top: calc(100% + var(--sp-1)); z-index: 30; padding: var(--sp-1); max-height: min(560px, calc(100vh - 140px)); overflow: auto; background: var(--panel); border: 1px solid var(--border); border-radius: var(--r-box); box-shadow: var(--shadow-2); }
</style>
