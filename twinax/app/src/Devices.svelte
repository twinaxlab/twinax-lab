<script>
  // The one device picker (row 44): tiles over the drawing, under its tools, so the topology never moves (F13). The search is
  // ready to type in and looks through every kind; Enter adds the first match. A tile is added by a click, Enter or Space, or
  // dragged onto the drawing (F21); the picker stays open for the next one. Inside a kind the types fastest to ready on this
  // cluster come first and the order changes only when the picker opens. A type whose image is missing opens its get popup
  // (onGet). Until the palette has answered, the list of templates is shown the same way.
  import { search, groupOf, ORDER, paletteSections, tileFacts } from "./lib/catalog.js";
  import { onPalette, openPalette } from "./lib/palette.js";
  import DeviceIcon from "./DeviceIcon.svelte";
  import Button from "./ds/Button.svelte";
  import Chip from "./ds/Chip.svelte";
  import Segmented from "./ds/Segmented.svelte";
  import { i_x as X, i_plus as Plus, i_search as SearchIcon, i_pin as Pin } from "./lib/lucide.js";

  let { devices = [], onAdd = () => {}, onTemplates = () => {}, onGet = () => {}, onClose = () => {}, pinned = false, onPin = () => {}, blocked = "", over = () => false } = $props();      // blocked: why nothing can be added now (a locked lab)
  const KINDS = [{ value: "All devices", label: "All" }, { value: "Routers", label: "Routers" }, { value: "Switches", label: "Switches" },
    { value: "End devices", label: "Hosts" }, { value: "Security devices", label: "Security" }, { value: "Services", label: "Services" }];
  // what a device is, in words, from its template's type (never a list of today's devices)
  const TYPE = { qemu: "Virtual machine", iol: "IOL", dynamips: "Dynamips", docker: "Container", vpcs: "PC simulator" };
  let open = $state("All devices");
  let q = $state("");
  let grid = $state(null);
  let palette = $state.raw(null);
  openPalette();                                              // the newest reading, fixed while the picker is open
  $effect(() => onPalette((p) => (palette = p)));
  // the template list (until the palette answers): typed words search every kind; with no words, the picked kind
  const pool = $derived(q.trim() || open === "All devices" ? devices : devices.filter((d) => groupOf(d) === open));
  const rows = $derived([...search(pool, q)].sort((a, b) => a.name.localeCompare(b.name))
    .map((d) => ({ id: d.template, label: d.name, note: d.note, icon: d.icon, installed: true, group: groupOf(d), word: TYPE[d.type] })));
  const sections = $derived(paletteSections(palette, open, q) ?? (open === "All devices" || q.trim()
    ? ORDER.map((g) => ({ g, items: rows.filter((d) => d.group === g) })).filter((s) => s.items.length)
    : [{ g: null, items: rows }]));
  const flat = $derived(sections.flatMap((x) => x.items));

  function dragstart(e, d) {
    if (!d.installed || blocked) { e.preventDefault(); return; }
    e.dataTransfer.setData("application/x-twinax-template", d.id);
    e.dataTransfer.setData("text/plain", d.id);
    e.dataTransfer.effectAllowed = "copy";
  }
  // a type on the server is added; one whose image is missing opens its get popup. The second press of a double-click is not
  // a second device.
  const press = (d) => { if (!blocked) (d.installed ? onAdd : (id) => onGet(d))(d.id); };
  const tiles = () => [...(grid?.querySelectorAll("[data-device]") || [])];
  // arrows move between tiles as they are laid out: up and down go to the nearest tile of the next row
  function tileKey(e) {
    const all = tiles(), i = all.indexOf(e.currentTarget);
    let to = { ArrowLeft: all[i - 1], ArrowRight: all[i + 1], Home: all[0], End: all.at(-1) }[e.key];
    if (e.key === "ArrowUp" || e.key === "ArrowDown") {
      const me = e.currentTarget.getBoundingClientRect(), down = e.key === "ArrowDown";
      const far = all.map((el) => ({ el, r: el.getBoundingClientRect() })).filter(({ r }) => (down ? r.top >= me.bottom : r.bottom <= me.top));
      const line = down ? Math.min(...far.map(({ r }) => r.top)) : Math.max(...far.map(({ r }) => r.top));
      to = far.filter(({ r }) => Math.abs(r.top - line) < 4).sort((a, b) => Math.abs(a.r.left - me.left) - Math.abs(b.r.left - me.left))[0]?.el;
    }
    if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"].includes(e.key)) return;
    e.preventDefault();
    to?.focus();
  }
  function searchKey(e) {
    if (e.key === "ArrowDown") { e.preventDefault(); tiles()[0]?.focus(); }
    else if (e.key === "Enter" && q.trim() && flat[0]) { e.preventDefault(); press(flat[0]); }
  }
  const short = (label) => label.replace(/\s*[,(].*$/, "") || label;        // the whole name is in its title
  const ready = (node) => { if (!pinned) node.focus(); };               // pinned it is there when the lab opens: the keyboard stays with the drawing
</script>

<svelte:document onkeydown={(e) => { if (e.key === "Escape" && (!pinned || over()) && !document.querySelector("dialog[open]")) { onClose(); e.stopImmediatePropagation(); } }} />

<div class="dock" class:pinned data-pane="devices" role={pinned ? "region" : "dialog"} aria-label="Add a device">
  <header>
    <label class="filter"><SearchIcon size={16} /><input placeholder={pinned ? "Find a device" : "Find a device to add"} bind:value={q} onkeydown={searchKey} aria-label="Find a device to add" use:ready /></label>
    <Button variant="quiet" data-pin aria-pressed={pinned} aria-label="Keep open" title={pinned ? "Stop keeping it open" : "Keep it open beside the drawing"} onclick={onPin}><Pin size={16} /></Button>
    <Button variant="quiet" aria-label="Close" title="Close" onclick={onClose}><X size={16} /></Button>
  </header>
  <div class="kinds"><Segmented label="Kind of device" bind:value={open} options={KINDS} onchange={() => (q = "")} /></div>
  <div class="view" bind:this={grid}>
    {#each sections as s (s.g)}
      {#if s.g}<h2>{s.g}</h2>{/if}
      <div class="grid">
        {#each s.items as d (d.id)}
          {@const facts = d.word ?? tileFacts(d)}
          <button class="tile" class:missing={!d.installed} aria-disabled={!!blocked} draggable={d.installed && !blocked ? "true" : "false"} data-device={d.id} onkeydown={tileKey}
                  title={blocked || d.note || (d.installed ? `${d.label}. Click to add it, or drag it onto the drawing` : `${d.label}. Click to get its image`)}
                  ondragstart={(e) => dragstart(e, d)} onclick={(e) => { if (e.detail < 2) press(d); }}>
            <DeviceIcon name={d.icon || d.id} size={40} />
            <span class="nm">{short(d.label)}</span>
            {#if !d.installed}<Chip tone="warn">Needs its image</Chip>{:else if facts}<small data-facts>{facts}</small>{/if}
          </button>
        {/each}
      </div>
    {:else}<p class="none">No device matches "{q}".</p>{/each}
    {#if flat.length === 0 && !q && sections.length}<p class="none">No devices of this kind yet.</p>{/if}
  </div>
  <footer><Button variant="quiet" onclick={onTemplates}><Plus size={16} /> New device type</Button></footer>
</div>

<style>
  .dock { display: flex; flex-direction: column; width: min(580px, 94cqw); height: 100%; background: var(--panel); border: 1px solid var(--border-strong); border-radius: var(--r-box); box-shadow: var(--shadow-2); overflow: hidden; }
  .dock.pinned { width: auto; border-width: 0 1px 0 0; border-radius: 0; box-shadow: none; } .pinned .kinds :global(.ds-seg) { flex-wrap: wrap; height: auto; }
  header { display: flex; align-items: center; gap: var(--sp-2); padding: var(--sp-3) var(--sp-3) var(--sp-2); }
  .filter { flex: 1; display: flex; align-items: center; gap: var(--sp-2); min-width: 0; padding: 0 var(--sp-2); height: var(--ctl-h); border: 1px solid var(--border-control); border-radius: var(--r-ctl); color: var(--muted); }
  .filter:focus-within { border-color: var(--focus); box-shadow: 0 0 0 1px var(--focus); }
  .filter input { flex: 1; min-width: 0; border: 0; background: none; color: var(--text); font: var(--fs-md) var(--font-ui); outline: none; }
  .kinds { padding: 0 var(--sp-3) var(--sp-2); border-bottom: 1px solid var(--border); overflow-x: auto; }
  .view { flex: 1; min-height: 0; overflow: auto; padding: var(--sp-2) var(--sp-3) var(--sp-3); }
  h2 { margin: var(--sp-3) 0 var(--sp-1); font: var(--fw-strong) var(--fs-sm) var(--font-ui); color: var(--muted); }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(124px, 1fr)); gap: var(--sp-1); }
  .tile { display: flex; flex-direction: column; align-items: center; gap: var(--sp-1); min-width: 0; padding: var(--sp-3) var(--sp-1) var(--sp-2); border: 1px solid transparent; border-radius: var(--r-ctl); background: none; color: var(--text); font: var(--fs-sm)/1.3 var(--font-ui); text-align: center; cursor: grab; user-select: none; }
  .tile:hover { background: var(--panel-2); } .tile:focus-visible { outline: 2px solid var(--focus); outline-offset: -2px; } .tile:active { background: var(--accent-soft); }
  .tile.missing { cursor: pointer; } .tile[aria-disabled="true"] { opacity: .5; cursor: not-allowed; }
  .nm { max-width: 100%; overflow-wrap: anywhere; }
  small { font-size: var(--fs-xs); color: var(--muted); font-variant-numeric: tabular-nums; }
  .none { color: var(--muted); font-size: var(--fs-sm); }
  footer { padding: var(--sp-2) var(--sp-3); border-top: 1px solid var(--border); }
</style>
