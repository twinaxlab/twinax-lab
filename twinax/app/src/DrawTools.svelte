<script>
  // The row under a lab's header: the lab's four menus, the tools of the drawing, the three ways to look at the lab, and the zoom.
  // Each command stands here once (lib/commands.js); on a narrow window the tools keep their picture and drop their word.
  import Menu from "./Menu.svelte";
  import Segmented from "./ds/Segmented.svelte";
  import { ICONS } from "./lib/icons.js";
  import { MENUS, TOOLS } from "./lib/commands.js";
  import { i_chevron_down as Caret, i_mouse_pointer_2 as Pointer, i_panel_right as SideIcon, i_zoom_in as ZoomIn, i_zoom_out as ZoomOut, i_maximize as Maximize } from "./lib/lucide.js";
  let { commands = [], ctx, ready = true, palette = false, pinned = false, shownAs = "topology", counts = {}, zoom = 1, onSelectTool = () => {}, onPalette = () => {}, onWarm = () => {} } = $props();
  const by = (id) => commands.find((c) => c.id === id);
  const why = (c) => { if (!ready) return "The lab is opening"; const r = c?.enabled(ctx); return r === true ? "" : r || ""; };
  const on = (id) => (id === "insert.cable" ? !!ctx.linkMode : id === "insert.text" ? ctx.drawMode === "text" : id === "insert.shape" ? !!ctx.drawMode && ctx.drawMode !== "text" : false);
  const Device = ICONS["monitor"], VIEWS = [["topology", "Topology"], ["devices", "Devices"], ["cables", "Cables"]];

  let open = $state(null), row = $state(null), left = $state(0);            // the open menu: one of MENUS, or the tool whose arrow was pressed
  const items = $derived(!open ? [] : MENUS.includes(open) ? commands.filter((c) => c.menu === open).sort((a, b) => a.group - b.group)
    : TOOLS.find((t) => t.id === open).more.map(by).map((c) => ({ ...c, group: 1 })));
  const opener = (id) => row?.querySelector(`[data-lab-menu="${id}"], [data-tool-more="${id}"]`);
  // one box for all of them: focused without scrolling, and kept inside the window
  $effect(() => {
    if (!open) return;
    const b = opener(open), box = row.querySelector(".drop"), r = row.getBoundingClientRect(), from = (b.closest(".split") || b).getBoundingClientRect().left;
    left = Math.min(from, innerWidth - box.offsetWidth - 8) - r.left;
    box.querySelector("[data-menu]")?.focus({ preventScroll: true });
  });
  // the focus goes back to the menu's own button, so a popup the row opened returns it there (F46)
  function done() { const b = opener(open); open = null; b?.focus(); }
  function key(e) {
    const i = MENUS.indexOf(open ?? document.activeElement?.dataset?.labMenu), d = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
    if (i < 0) return;
    if (!open) { if (e.key === "ArrowDown") { e.preventDefault(); open = MENUS[i]; } else if (d) { e.preventDefault(); opener(MENUS[(i + d + MENUS.length) % MENUS.length])?.focus(); } return; }
    if (d) { e.preventDefault(); open = MENUS[(i + d + MENUS.length) % MENUS.length]; }
  }
</script>

<svelte:document onpointerdown={(e) => { if (open && !e.target.closest?.("[data-lab-menu], [data-tool-more], .bar .drop")) open = null; }} onkeydown={(e) => { if (e.key === "Escape" && open) done(); }} />

{#snippet tool(id, word, extra = "")}
  {@const c = by(id)}{@const Icon = ICONS[c.icon]}{@const w = why(c)}
  <button class="ds-btn quiet {extra}" data-tool={id} aria-label={word} aria-pressed={extra ? undefined : on(id)} disabled={!!w} title={w || c.title?.(ctx) || c.label} onclick={() => c.run(ctx)}><Icon size={16} />{#if !extra}<span>{word}</span>{/if}</button>
{/snippet}

<!-- svelte-ignore a11y_no_noninteractive_element_interactions (the arrow keys walk the menus, as in every menu bar) -->
<div class="bar" role="toolbar" tabindex="-1" aria-label="Menus and tools of this lab" data-drawtools bind:this={row} onkeydown={key}>
  {#each MENUS as m (m)}
    <button class="ds-btn quiet menu-b" data-lab-menu={m} aria-haspopup="menu" aria-expanded={open === m} disabled={!ready} onpointerenter={() => { if (open && open !== m) open = m; }} onclick={() => (open = open === m ? null : m)}>{m}<Caret size={16} /></button>
  {/each}
  <i></i>
  <button class="ds-btn quiet" data-tool="select" aria-label="Select" title="Select and move" disabled={!ready} aria-pressed={!ctx.linkMode && !ctx.drawMode && (!palette || pinned)} onclick={onSelectTool}><Pointer size={16} /><span>Select</span></button>
  <button class="ds-btn quiet" data-tool="devices" aria-label="Device" aria-pressed={palette} disabled={!!why(by("insert.device"))} title={why(by("insert.device")) || "Add a device"} onclick={onPalette}><Device size={16} /><span>Device</span></button>
  {#each TOOLS as t (t.id)}
    {#if t.more?.filter((id) => by(id).visible?.(ctx) ?? true).length > 1}<span class="split">{@render tool(t.id, t.word)}<button class="ds-btn quiet more" data-tool-more={t.id} aria-label="More kinds of {t.word.toLowerCase()}" title="More kinds" aria-haspopup="menu" aria-expanded={open === t.id} disabled={!!why(by(t.id))} onclick={() => (open = open === t.id ? null : t.id)}><Caret size={16} /></button></span>
    {:else}{@render tool(t.id, t.word)}{/if}
  {/each}
  <i></i>
  {@render tool("edit.undo", "Undo", "icon")}{@render tool("edit.redo", "Redo", "icon")}
  <span class="gap"></span>
  <div class="views"><Segmented label="Views of this lab" attr="data-labview" value={shownAs} options={VIEWS.map(([value, label]) => ({ value, label, n: counts[value] }))} onchange={(v) => by(`view.${v}`).run(ctx)} /></div>
  <i></i>
  <div class="zoom" data-zoom>
    <button class="ds-btn quiet icon" data-tool="view.zoomout" aria-label="Zoom out" title="Zoom out" disabled={!ready || shownAs !== "topology"} onclick={() => by("view.zoomout").run(ctx)}><ZoomOut size={16} /></button>
    <input class="at" data-zoom-at aria-label="Zoom in percent" title="Type a zoom, 85 for example" inputmode="numeric" disabled={!ready || shownAs !== "topology"} value="{Math.round(zoom * 100)} %"
           onfocus={(e) => e.currentTarget.select()} onkeydown={(e) => { if (e.key === "Enter" || e.key === "Escape") { if (e.key === "Escape") e.currentTarget.value = ""; e.stopPropagation(); e.currentTarget.blur(); } }}
           onblur={(e) => { const n = parseFloat(e.currentTarget.value.replace(",", ".")); if (n > 0 && Math.round(n) !== Math.round(zoom * 100)) ctx.canvas?.zoomTo(n / 100); e.currentTarget.value = `${Math.round(ctx.canvas?.zoomNow() * 100)} %`; }} />
    <button class="ds-btn quiet icon" data-tool="view.zoomin" aria-label="Zoom in" title="Zoom in" disabled={!ready || shownAs !== "topology"} onclick={() => by("view.zoomin").run(ctx)}><ZoomIn size={16} /></button>
    <button class="ds-btn quiet icon" data-tool="view.fit" aria-label="Fit to window" title="Fit to window" disabled={!ready || shownAs !== "topology"} onclick={() => by("view.fit").run(ctx)}><Maximize size={16} /></button>
  </div>
  <i></i>
  <button class="ds-btn quiet icon" data-side-toggle data-side-show={ctx.layout.side ? undefined : ""} aria-pressed={!!ctx.layout.side} aria-label="Consoles and details" title="{ctx.layout.side ? 'Hide' : 'Show'} consoles and details" disabled={!ready} onclick={() => by("view.drawer").run(ctx)}><SideIcon size={16} /></button>
  {#if open}<div class="drop" data-menu-title={open} style="left:{left}px">{#key open}<Menu plain {items} {ctx} {onWarm} onDone={done} />{/key}</div>{/if}
</div>

<style>
  .bar { min-height: 2.5rem; flex: none; display: flex; flex-wrap: wrap; align-items: center; gap: 2px; padding: 0 var(--sp-3); background: var(--panel); border-bottom: 1px solid var(--border); position: relative; z-index: 20; container: bar / inline-size; white-space: nowrap; outline: none; }
  .bar .ds-btn { height: var(--ctl-h); padding: 0 var(--sp-2); color: var(--text); flex: none; } .bar .ds-btn:disabled { color: var(--disabled); } .bar .ds-btn.icon { padding: 0; }
  .bar .ds-btn[aria-pressed="true"] { color: var(--accent-text); } .bar .menu-b { padding: 0 var(--sp-2); gap: var(--sp-1); } .menu-b :global(svg) { color: var(--muted); } .menu-b[aria-expanded="true"], .more[aria-expanded="true"] { background: var(--panel-2); }
  .split { display: inline-flex; flex: none; } .split :global(.ds-btn:first-child) { padding-right: var(--sp-1); } .bar .ds-btn.more { width: 24px; padding: 0; color: var(--muted); }
  i { width: 1px; height: 1.25rem; flex: none; margin: 0 var(--sp-2); background: var(--border-strong); } .gap { flex: 1; }
  .views { flex: none; } .views :global(button) { height: calc(var(--ctl-h) - var(--sp-2)); } .views :global(small) { margin-left: var(--sp-1); font-size: inherit; font-weight: var(--fw-regular); font-variant-numeric: tabular-nums; }
  .zoom { display: inline-flex; align-items: center; flex: none; } .at { width: 3.6rem; height: calc(var(--ctl-h) - var(--sp-1)); padding: 0; border: 1px solid transparent; border-radius: var(--r-ctl); background: none; text-align: center; color: var(--muted); font-family: var(--font-ui); font-variant-numeric: tabular-nums; font-size: var(--fs-sm); } .at:hover:not(:disabled), .at:focus { border-color: var(--border-control); color: var(--text); }
  .drop { position: absolute; top: calc(100% + 2px); z-index: 60; padding: var(--sp-1); max-height: calc(100vh - 7rem); overflow: auto; background: var(--panel); border: 1px solid var(--border); border-radius: var(--r-box); box-shadow: var(--shadow-2); }
  /* the row wraps last of all (the largest display size in a small window): a second line, never a button out of the window */
  /* what gives way first when the window is narrow: the counts, the air, the menus' arrows, then the words of the tools */
  @container bar (width < 103rem) { .views :global(small) { display: none; } }
  @container bar (width < 97rem) { i { margin: 0 var(--sp-1); } .bar .ds-btn { gap: var(--sp-1); } .bar .menu-b, .views :global(button) { padding: 0 var(--sp-2); } }
  @container bar (width < 91rem) { .bar .ds-btn { padding: 0 calc(var(--sp-2) - 2px); } }
  @container bar (width < 88rem) { i { margin: 0 2px; } .bar .ds-btn.more { width: 20px; } .views :global(button) { padding: 0 var(--sp-1); } .menu-b :global(svg) { display: none; } }
  @container bar (width < 79rem) { .bar .ds-btn[data-tool] span { display: none; } }
  @container bar (width < 65rem) { i { margin: 0 1px; } .at { width: 2.6rem; } .bar { gap: 0; } .bar .menu-b, .views :global(button) { padding: 0 var(--sp-1); } }
</style>
