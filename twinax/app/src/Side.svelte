<script>
  // The right side of a lab: what is selected on top, then its consoles, its details, the captures or the activity. One panel
  // beside the drawing instead of a pane and a drawer. Open consoles stay connected whatever is shown, and while the side is
  // hidden. The border is dragged (or moved with the arrow keys); a double-click gives the usual width back.
  import Console from "./Console.svelte";
  import L6bScreen from "./L6bScreen.svelte";
  import Told from "./Told.svelte";
  import Facts from "./Facts.svelte";
  import Captures from "./Captures.svelte";
  import Activity from "./Activity.svelte";
  import Inspector from "./Inspector.svelte";
  import Button from "./ds/Button.svelte";
  import Empty from "./ds/Empty.svelte";
  import { deviceState } from "./lib/devstate.js";
  import { modelKind } from "./lib/devicons.js";
  import { i_x as X, i_external_link as ExternalLink, i_rows_2 as Split, i_square_terminal as Terminal } from "./lib/lucide.js";
  import { templateLabel } from "./lib/format.js";
  import { isSwitch } from "./lib/l6f.js";
  import { SIDE_MIN } from "./lib/layout.js";

  let { lab, labPath = null, links = [], running = new Set(), selection = [], runtime = null, rows = {}, live = {}, machines = null, placement = {}, engine = null, pins = {},
        symbolStyle = "icons", models = null, devices = [], catOf = () => "router", commands = [], ctx, layout = {}, setLayout = () => {}, consoles = [], active = null, asked = { key: null, n: 0 }, online = true, log = [], linkLabel = () => "", act = () => {},
        onActive = () => {}, onCloseConsole = () => {}, onSelect = () => {}, onAction = () => {}, openConsole = () => {} } = $props();
  const one = $derived(selection.length === 1 ? selection[0] : null);
  const node = $derived(one?.startsWith("n:") ? lab.nodes[one.slice(2)] || null : null);
  const link = $derived(one?.startsWith("l:") ? links.find((l) => l.id === one.slice(2)) || null : null);
  const net = $derived(one?.startsWith("w:") ? lab.networks[one.slice(2)] || null : null);
  const stateOf = (id) => deviceState(live, id);                        // live: the sets and reasons the app holds
  const isUp = (s) => ["running", "booting"].includes(s?.name);
  const how = $derived(node ? stateOf(node.id) : null);
  const ready = $derived(Object.values(lab?.nodes || {}).filter((n) => isUp(stateOf(n.id)) && !isSwitch(n)).sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true })));
  const pic = $derived(node ? (symbolStyle === "real3d" && models ? models[modelKind(node, catOf(node))] || models.router : "") : "");
  const recording = $derived((runtime?.links || []).filter((l) => l.capturing).length);

  const tab = $derived(layout.sideTab || "console");
  const setTab = (id) => setLayout({ sideTab: id });
  const TABS = $derived([["console", "Consoles", consoles.length], ["details", "Details", 0], ["captures", "Captures", recording], ["log", "Activity", 0]]);
  function tabKey(e, i) {
    const d = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
    if (!d) return;
    e.preventDefault();
    const j = (i + d + TABS.length) % TABS.length;
    setTab(TABS[j][0]); e.currentTarget.parentElement.querySelectorAll("[role=tab]")[j]?.focus();
  }
  // a cable, a network or a drawing has no console: its details show; a device picked after it brings the consoles back. Once the click
  // is over (App's onPick, the same wait): the tabs are not equally wide, and nothing may move under a pressed button
  let back = false, was = null, turn = 0;
  $effect(() => () => clearTimeout(turn));
  $effect(() => { if (!layout.side) back = false; });                 // closed: what is picked later opens as it is asked
  $effect(() => {
    const key = one;
    if (key === was) return;
    was = key;
    clearTimeout(turn);
    turn = setTimeout(() => { if (one && !node && tab === "console") { back = true; setTab("details"); } else if (node && back) { back = false; setTab("console"); } }, 280);
  });

  // ---- consoles: the selected device's, or the one last looked at; two under each other when split
  const own = $derived(node ? consoles.find((c) => c.key === active && c.node === Number(node.id)) || consoles.find((c) => c.node === Number(node.id) && !c.share) || null : null);
  const shown = $derived(node ? own : consoles.find((c) => c.key === active) || null);
  let before = $state(null), last = null;                              // the console looked at before this one: the split's lower half
  $effect(() => { const k = shown?.key; if (k && k !== last) { if (last) before = last; last = k; } });
  const second = $derived(layout.split && shown ? consoles.find((c) => c.key === before && c.key !== shown.key) || consoles.find((c) => c.key !== shown.key) || null : null);
  const place = (c) => (c.key === shown?.key ? (second ? "top" : "all") : c.key === second?.key ? "low" : "off");
  const devOf = (c) => (lab.nodes[String(c.node)] ? stateOf(c.node) : null);
  const startOf = (id) => { const n = lab.nodes[String(id)], c = commands.find((x) => x.id === "node.start"), r = n && c ? c.enabled(ctx, n) : "not here"; return { whyStart: r === true ? "" : r, onStart: n ? () => ctx.send({ op: "start", node: n.id }) : null }; };
  const told = (id) => ({ ...startOf(id), record: { lab: runtime?.id, node: id }, onImage: () => act("missingimages"), onConfig: ctx?.role !== "user" ? () => ctx.open("config", { node: lab.nodes[String(id)] }) : null });
  function popout(c) {
    const q = new URLSearchParams({ node: String(c.node), mode: c.mode, name: lab.nodes[String(c.node)]?.name || c.name || "", ...(c.mode === "screen" ? { kind: c.kind || "vnc" } : {}), ...(c.part ? { part: c.part } : {}), ...(labPath ? { lab: labPath } : {}) });
    window.open(`/console?${q}`, `twinax-console-${labPath || ""}-${c.node}-${c.mode}${c.part ? `-${c.part}` : ""}`, c.mode === "screen" ? "width=1080,height=800" : "width=900,height=560");
    onCloseConsole(c);
  }
  const MARK = { running: "run", booting: "boot", starting: "boot", failed: "fail", unavailable: "warn", stopped: "off" };

  // ---- the border
  let root = $state(null), dragging = $state(false);
  const max = () => Math.max(SIDE_MIN, (root?.parentElement?.clientWidth || 1200) - SIDE_MIN);
  const wide = (px) => setLayout({ sheetWidth: Math.round(Math.min(Math.max(px, SIDE_MIN), max())) });
  function grip(e) {
    e.preventDefault();
    const g = e.currentTarget, right = root.getBoundingClientRect().right;
    g.setPointerCapture(e.pointerId); dragging = true;
    let x = e.clientX, frame = 0, moved = false;
    const mv = (m) => { x = m.clientX; moved ||= Math.abs(m.clientX - e.clientX) > 2; if (!frame && moved) frame = requestAnimationFrame(() => { frame = 0; wide(right - x); }); };
    g.addEventListener("pointermove", mv);
    g.addEventListener("lostpointercapture", () => { g.removeEventListener("pointermove", mv); dragging = false; }, { once: true });
  }
  function gripKey(e) {
    const d = { ArrowLeft: 24, ArrowRight: -24 }[e.key];
    if (d) { e.preventDefault(); wide(root.offsetWidth + d); }
  }
</script>

<!-- the open consoles; they stand in the row of the console in front, so one row lies over its lines (owner 12-20) -->
{#snippet ctabs()}
  <div class="many">
    {#each consoles as c (c.key)}
      {@const s = devOf(c)}
      <span class="ctab" class:on={c.key === shown?.key} data-console={c.node}>
        <button class="name" title={c.name} aria-pressed={c.key === shown?.key} onclick={() => onActive(c.key)}><span class="ds-state {s ? MARK[s.name] : 'run'}">{c.name}{c.mode === "shell" ? " shell" : ""}</span></button>
        <button class="shut" title="Close {c.name}" aria-label="Close {c.name}" onclick={() => onCloseConsole(c)}><X size={16} /></button>
      </span>
    {/each}
  </div>
{/snippet}
{#snippet cmore()}
  <button class="ds-btn s quiet icon" data-split aria-pressed={!!layout.split} disabled={consoles.length < 2} title={consoles.length < 2 ? "Open a second console to see two at once" : "Two consoles, one under the other"} aria-label="Two consoles" onclick={() => setLayout({ split: !layout.split })}><Split size={16} /></button>
  <button class="ds-btn s quiet icon" data-popout disabled={!shown || !!shown.share} title="Open it in its own window" aria-label="Open it in its own window" onclick={() => popout(shown)}><ExternalLink size={16} /></button>
{/snippet}

<aside class="side" class:gone={!layout.side} bind:this={root} data-pane="side" aria-label="Consoles and details" inert={!layout.side}>
  <!-- svelte-ignore a11y_no_noninteractive_tabindex, a11y_no_noninteractive_element_interactions (a separator that moves is a control) -->
  <div class="grip" class:on={dragging} role="separator" tabindex="0" aria-orientation="vertical" aria-label="Width of this side" aria-valuenow={layout.sheetWidth || 0} title="Drag to resize, double-click for the usual width"
       onpointerdown={grip} ondblclick={() => setLayout({ sheetWidth: 0 })} onkeydown={gripKey}></div>
  <Facts {node} {link} {net} many={selection.length > 1 ? selection.length : 0} {how} row={node ? rows[node.id] : null} {pic} title={link ? linkLabel(link) : ""} {devices} {commands} {ctx} onHide={() => setLayout({ side: false })} />
  <div class="tabs" role="tablist" aria-label="This side">
    {#each TABS as [id, label, n], i (id)}
      <button role="tab" data-side-tab={id} aria-selected={tab === id} tabindex={tab === id ? 0 : -1} onclick={() => setTab(id)} onkeydown={(e) => tabKey(e, i)}>{label}{#if n}<i>{n}</i>{/if}</button>
    {/each}
  </div>

  <div class="view" class:off={tab !== "console"} data-drawer>
    {#if consoles.length && !shown}<div class="ctabs">{@render ctabs()}</div>{/if}
    <div class="panes">
      {#each consoles as c (c.key)}
        <div class="pane {place(c)}" inert={place(c) === "off"}>
          {#if c.mode === "screen"}<L6bScreen node={c.node} kind={c.kind || "vnc"} lab={labPath} name={c.name} share={c.share} active={c.key === shown?.key && tab === "console"} grab={c.key === asked.key ? asked.n : 0} dev={c.share ? null : devOf(c)} {online} told={told(c.node)} alone={!second} tabs={c.key === shown?.key ? ctabs : null} more={c.key === shown?.key ? cmore : null} />
          {:else}<Console node={c.node} mode={c.mode} part={c.part || ""} lab={labPath} name={c.name} share={c.share} active={c.key === shown?.key && tab === "console"} grab={c.key === asked.key ? asked.n : 0} dev={c.share ? null : devOf(c)} {online} told={told(c.node)} alone={!second} tabs={c.key === shown?.key ? ctabs : null} more={c.key === shown?.key ? cmore : null} />{/if}
        </div>
      {/each}
      {#if !shown}
        <div class="instead">
          {#if node && !isUp(how)}<Told name={node.name} state={how} {...told(node.id)} />
          {:else if node}<div class="pad"><h3>{node.name} is {how.name === "booting" ? "booting" : "running"}</h3><Button variant="primary" data-open-console onclick={() => openConsole(node)}><Terminal size={16} />Open its console</Button></div>
          {:else if ready.length}
            <div class="pad"><h3>Open a console</h3><ul class="ready">{#each ready as n (n.id)}<li><button class="ds-btn quiet" data-open={n.id} onclick={() => openConsole(n)}><Terminal size={16} />{n.name}<small>{templateLabel(n.template, devices, n.image)}</small></button></li>{/each}</ul></div>
          {:else}<div class="pad"><Empty text={Object.keys(lab.nodes).length ? "Nothing runs yet. Start all, or select a device to start it." : "No devices yet. Pick Device in the row above."} /></div>{/if}
        </div>
      {/if}
    </div>
  </div>
  {#if tab === "details"}
    <div class="view"><Inspector {lab} {commands} {ctx} {links} {running} {placement} {machines} {engine} {pins} {selection} {runtime} {symbolStyle} {models} {devices} {catOf} {...live} told={node ? told(node.id) : {}} {onAction} {onSelect} /></div>
  {/if}
  <div class="view" class:off={tab !== "captures"}><Captures {labPath} {lab} active={tab === "captures" && layout.side} ask={(q) => ctx.open("confirm", q)} /></div>
  {#if tab === "log"}<div class="view"><Activity {labPath} {log} nodes={lab?.nodes || {}} active={layout.side} /></div>{/if}
</aside>

<style>
  .side { container: side / inline-size; position: relative; display: flex; flex-direction: column; min-width: 0; min-height: 0; background: var(--panel); border-left: 1px solid var(--border-strong); font-size: var(--fs-md); }
  .side.gone { display: none; }
  .grip { position: absolute; left: -6px; top: 0; bottom: 0; width: 11px; cursor: col-resize; z-index: 12; touch-action: none; }
  .grip::after { content: ""; position: absolute; left: 5px; top: 0; bottom: 0; width: 1px; } .grip:is(:hover, .on, :focus-visible)::after { width: 3px; left: 4px; background: var(--accent); } .grip:focus-visible { outline: none; }
  .tabs { display: flex; gap: var(--sp-1); height: 2.375rem; padding: 0 var(--sp-3); border-bottom: 1px solid var(--border); flex: none; overflow-x: auto; scrollbar-width: none; }
  .tabs button { position: relative; padding: 0 var(--sp-2); border: 0; background: none; color: var(--muted); font: var(--fw-medium) var(--fs-md) var(--font-ui); cursor: pointer; white-space: nowrap; }
  .tabs button:hover { color: var(--text); } .tabs button[aria-selected="true"] { color: var(--text); } .tabs button[aria-selected="true"]::after { content: ""; position: absolute; inset: auto var(--sp-2) 0; height: 2px; background: var(--accent); }
  .tabs button:focus-visible { outline-offset: -2px; } .tabs i { font-style: normal; color: var(--muted); margin-left: var(--sp-1); font-size: var(--fs-sm); font-variant-numeric: tabular-nums; }
  .view { flex: 1; min-height: 0; position: relative; display: flex; flex-direction: column; } .view.off { display: none; }
  .ctabs { display: flex; align-items: center; min-height: 2.25rem; padding-right: var(--sp-2); background: var(--panel-2); border-bottom: 1px solid var(--border); flex: none; }
  .many { flex: 1 1 auto; min-width: min(10rem, 100%); display: flex; flex-wrap: wrap; align-self: stretch; max-height: 6.75rem; overflow-y: auto; scrollbar-width: thin; }   /* a second row of tabs, never one off the edge */
  .ctab { display: flex; align-items: center; flex: 0 1 auto; min-height: 2.25rem; max-width: 100%; border-right: 1px solid var(--border); } .ctab.on { background: var(--panel); }
  .ctab .name { height: 100%; min-width: 0; text-align: left; padding: 0 var(--sp-1) 0 var(--sp-3); border: 0; background: none; color: var(--muted); font: var(--fs-sm) var(--font-ui); cursor: pointer; } .ctab.on .name { color: var(--text); font-weight: var(--fw-medium); }
  .ctab .name .ds-state { color: inherit; font-weight: inherit; white-space: normal; overflow-wrap: anywhere; }
  .shut { display: grid; place-items: center; width: 24px; height: 24px; margin-right: var(--sp-1); border: 0; border-radius: var(--r-ctl); background: none; color: var(--muted); cursor: pointer; } .shut:hover { background: var(--panel-2); color: var(--text); }
  .panes { flex: 1; min-height: 0; position: relative; }
  .pane { position: absolute; inset: 0; } .pane.off { visibility: hidden; } .pane.top { bottom: 50%; border-bottom: 1px solid var(--border-strong); } .pane.low { top: 50%; }
  .instead { position: absolute; inset: 0; background: var(--panel); overflow: auto; } .pad { display: flex; flex-direction: column; align-items: flex-start; gap: var(--sp-3); padding: var(--sp-5); } .ready { list-style: none; margin: 0; padding: 0; align-self: stretch; } .ready button { width: 100%; justify-content: flex-start; } .ready small { color: var(--muted); font-size: var(--fs-sm); font-weight: var(--fw-regular); margin-left: var(--sp-2); } h3 { margin: 0; font: var(--fw-strong) var(--fs-lg)/1.3 var(--font-ui); }
</style>
