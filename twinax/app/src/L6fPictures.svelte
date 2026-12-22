<script>
  // Edit > Picture (brief L6f): the lab's pictures (a diagram, a floor plan) with clickable spots. A click on a spot opens
  // that device's console; Edit draws spots (rectangles, circles) and picks the device each one opens. Stored in the lab
  // file in the `.unl` map form, so a lab moved either way keeps its spots. Every change is a lab op.
  import Message from "./ds/Message.svelte";
  import { untrack } from "svelte";
  import { get, post, labUrl } from "./lib/api.js";
  import { areaAt, areaFromDrag, areaPath, centre } from "./lib/l6f.js";
  import { i_upload as UploadIcon, i_square as RectIcon, i_circle as CircleIcon, i_mouse_pointer_2 as PointerIcon,
           i_pencil as EditIcon, i_trash as TrashIcon } from "./lib/lucide.js";

  let { lab, editable = true, act = () => {}, onClose = () => {}, setGuard = () => {}, confirm = () => {} } = $props();
  let pics = $state([]), sel = $state(null), loaded = $state(false), err = $state(""), busy = $state(false);
  let editing = $state(false), areas = $state([]), name = $state(""), tool = $state("rect"), pick = $state(-1), drag = $state(null);
  let hover = $state(-1), svg = $state(null), fileInput = $state(null);
  const locked = $derived(!!lab?.meta?.locked);
  const canEdit = $derived(editable && !locked);
  const cur = $derived(pics.find((p) => p.id === sel) || null);
  const devices = $derived(Object.values(lab?.nodes || {}).sort((a, b) => String(a.name).localeCompare(String(b.name))));
  const devName = (id) => lab?.nodes?.[String(id)]?.name;
  const label = (a) => (a.node != null ? devName(a.node) || "Deleted device" : a.title || a.href || "Spot");

  async function load(keep = sel) {
    try { pics = await get("/lab/pictures"); err = ""; } catch (e) { err = e.message; pics = []; }
    loaded = true;
    sel = pics.some((p) => p.id === keep) ? keep : pics[0]?.id ?? null;
  }
  untrack(() => load(null));

  const dirty = () => editing && (name !== (cur?.name || "") || JSON.stringify(areas) !== JSON.stringify(cur?.areas || []));
  $effect(() => {
    setGuard(() => (!dirty() ? true : new Promise((done) => confirm("Discard the changes to this picture?", () => done(true), () => done(false), { ok: "Discard", danger: true }))));
    return () => setGuard(null);
  });

  function choose(id) { if (dirty()) return; editing = false; sel = id; pick = -1; }
  function startEdit() { if (!cur || !canEdit) return; areas = $state.snapshot(cur.areas).map(({ shape, coords, node, href, title }) => ({ shape, coords: [...(coords || [])], node, href, title }));   /* a plain copy: structuredClone refuses the reactive arrays, and Edit spots threw on any picture with a spot (Codex part 3, C16) */ name = cur.name; pick = -1; tool = "rect"; editing = true; }
  function cancelEdit() { editing = false; pick = -1; drag = null; }

  async function op(o) {
    busy = true; err = "";
    try { await post("/lab/op", { op: o }); return true; } catch (e) { err = e.message; return false; } finally { busy = false; }
  }
  async function save() {
    if (areas.some((a) => a.node == null && !a.href)) { err = "Every spot opens a device: pick one for each, or delete the spot."; return; }
    const o = { op: "set_picture", id: cur.id, areas: areas.map((a) => ({ shape: a.shape, coords: a.coords, ...(a.node != null ? { node: a.node } : { href: a.href }), ...(a.title ? { title: a.title } : {}) })) };
    if (name.trim() && name.trim() !== cur.name) o.name = name.trim();
    if (await op(o)) { editing = false; await load(cur.id); }
  }
  function remove() {
    const p = cur;
    confirm(`Delete the picture “${p.name}” and its spots?`, async () => { if (await op({ op: "delete_picture", id: p.id })) await load(null); }, null, { ok: "Delete", danger: true });
  }
  async function upload(e) {
    const f = e.target.files?.[0];
    e.target.value = "";
    if (!f) return;
    if (!/^image\/(png|jpeg|gif)$/.test(f.type)) { err = "A picture is a PNG, JPEG or GIF file."; return; }
    if (f.size > 8 * 1024 * 1024) { err = "A picture is at most 8 MB."; return; }
    busy = true; err = "";
    try {
      const data = await new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(String(r.result).split(",")[1] || ""); r.onerror = () => no(new Error("The file could not be read.")); r.readAsDataURL(f); });
      const ev = await post("/lab/pictures", { name: f.name.replace(/\.[^.]+$/, "").slice(0, 120) || "Picture", data });
      await load(ev?.op?.id ?? null);
    } catch (er) { err = er.message; } finally { busy = false; }
  }

  // ---- the picture's own pixels from a pointer position
  function at(e) {
    const r = svg.getBoundingClientRect();
    return [((e.clientX - r.left) * cur.width) / r.width, ((e.clientY - r.top) * cur.height) / r.height];
  }
  function down(e) {
    if (!cur) return;
    const [x, y] = at(e);
    if (!editing) { const i = areaAt(cur.areas, x, y); if (i >= 0) openSpot(cur.areas[i]); return; }
    if (tool === "select") { pick = areaAt(areas, x, y); return; }
    svg.setPointerCapture?.(e.pointerId);
    drag = { x0: x, y0: y, x1: x, y1: y };
  }
  function move(e) {
    if (!cur) return;
    const [x, y] = at(e);
    if (drag) { drag = { ...drag, x1: x, y1: y }; return; }
    hover = areaAt(editing ? areas : cur.areas, x, y);
  }
  function up() {
    if (!drag) return;
    const a = areaFromDrag(tool, drag.x0, drag.y0, drag.x1, drag.y1);
    drag = null;
    if (!a) return;
    areas = [...areas, { ...a, node: null, href: "", title: "" }];
    pick = areas.length - 1;
  }
  function openSpot(a) {
    if (a.node != null && lab?.nodes?.[String(a.node)]) { act("console", lab.nodes[String(a.node)]); onClose(); }
    else if (a.href && /^https?:/i.test(a.href)) window.open(a.href, "_blank", "noopener");
  }
  const preview = $derived(drag ? areaFromDrag(tool, drag.x0, drag.y0, drag.x1, drag.y1, 1) : null);
</script>

<div class="pics" data-pictures>
  <aside class="list" aria-label="Pictures">
    {#each pics as p (p.id)}
      <button type="button" class="pic" class:on={p.id === sel} data-pic={p.id} onclick={() => choose(p.id)} disabled={editing && p.id !== sel}>
        <img src={labUrl(`/lab/picture?id=${p.id}`)} alt="" loading="lazy" /><span>{p.name}</span><small>{p.areas.length} {p.areas.length === 1 ? "spot" : "spots"}</small>
      </button>
    {:else}
      {#if loaded}<p class="muted">No pictures yet.</p>{/if}
    {/each}
    {#if canEdit}
      <input bind:this={fileInput} type="file" accept="image/png,image/jpeg,image/gif" hidden onchange={upload} />
      <button type="button" class="ds-btn" data-upload disabled={busy || editing} onclick={() => fileInput.click()}><UploadIcon size={16} /> Add picture</button>
    {/if}
  </aside>

  <section class="view" aria-label="Picture">
    {#if cur}
      <div class="bar">
        {#if editing}
          <input class="ds-input nm" aria-label="Picture name" bind:value={name} maxlength="120" />
          <div class="ds-seg" role="radiogroup" aria-label="Tool">
            <button type="button" role="radio" aria-checked={tool === "rect"} title="Rectangle" aria-label="Rectangle" onclick={() => (tool = "rect")}><RectIcon size={16} /></button>
            <button type="button" role="radio" aria-checked={tool === "circle"} title="Circle" aria-label="Circle" onclick={() => (tool = "circle")}><CircleIcon size={16} /></button>
            <button type="button" role="radio" aria-checked={tool === "select"} title="Select" aria-label="Select" onclick={() => (tool = "select")}><PointerIcon size={16} /></button>
          </div>
          <span class="sp"></span>
          <button type="button" class="ds-btn s" onclick={cancelEdit} disabled={busy}>Cancel</button>
          <button type="button" class="ds-btn s primary" data-save onclick={save} disabled={busy}>Save</button>
        {:else}
          <b class="title">{cur.name}</b><small class="muted">{cur.width} × {cur.height}</small><span class="sp"></span>
          {#if canEdit}
            <button type="button" class="ds-btn s" data-edit onclick={startEdit}><EditIcon size={16} /> Edit spots</button>
            <button type="button" class="ds-btn s danger" data-delete onclick={remove} disabled={busy}><TrashIcon size={16} /> Delete</button>
          {/if}
        {/if}
      </div>
      <div class="stage">
        <div class="frame" style="aspect-ratio: {cur.width} / {cur.height}; width: min(100%, calc(60vh * {cur.width} / {cur.height}))">
          <img src={labUrl(`/lab/picture?id=${cur.id}`)} alt={cur.name} draggable="false" />
          <svg bind:this={svg} viewBox="0 0 {cur.width} {cur.height}" preserveAspectRatio="none" class:drawing={editing && tool !== "select"} role="application" aria-label="Spots of {cur.name}"
               onpointerdown={down} onpointermove={move} onpointerup={up} onpointerleave={() => (hover = -1)}>
            {#each editing ? areas : cur.areas as a, i}
              <path d={areaPath(a)} class="spot" class:hot={i === hover} class:picked={editing && i === pick} vector-effect="non-scaling-stroke" />
            {/each}
            {#if preview}<path d={areaPath(preview)} class="spot picked" vector-effect="non-scaling-stroke" />{/if}
          </svg>
          {#each editing ? areas : cur.areas as a, i}
            {@const c = centre(a)}
            <span class="tag" class:hot={i === hover} style="left:{(c[0] / cur.width) * 100}%; top:{(c[1] / cur.height) * 100}%">{label(a)}</span>
          {/each}
        </div>
      </div>
      {#if editing && pick >= 0 && areas[pick]}
        <div class="spotrow" data-spot>
          <label class="ds-field"><span>Opens</span>
            <select class="ds-select" data-spot-device value={areas[pick].node == null ? "" : String(areas[pick].node)}
                    onchange={(e) => { areas[pick] = { ...areas[pick], node: e.target.value === "" ? null : Number(e.target.value), href: "" }; }}>
              <option value="">Pick a device</option>
              {#each devices as d (d.id)}<option value={String(d.id)}>{d.name}</option>{/each}
            </select></label>
          <button type="button" class="ds-btn s danger" onclick={() => { areas = areas.filter((_, i) => i !== pick); pick = -1; }}><TrashIcon size={16} /> Delete spot</button>
        </div>
      {:else if editing}
        <p class="muted">Drag on the picture to draw a spot, then pick the device it opens.</p>
      {/if}
    {:else if loaded}
      <p class="muted empty">{canEdit ? "Add a picture of the lab." : "This lab has no pictures."}</p>
    {/if}
    {#if err}<Message tone="bad">{err}</Message>{/if}
  </section>
</div>

<style>
  .pics { display: grid; grid-template-columns: 200px 1fr; min-height: 420px; }
  .list { display: flex; flex-direction: column; gap: var(--sp-2); padding: var(--sp-3); border-right: 1px solid var(--border); overflow: auto; max-height: 70vh; }
  .pic { display: grid; grid-template-columns: 1fr auto; gap: var(--sp-1); padding: var(--sp-2); border: 1px solid var(--border); border-radius: var(--r-ctl);
    background: var(--panel); color: var(--text); text-align: left; cursor: pointer; font: var(--fs-sm) var(--font-ui); }
  .pic img { grid-column: 1 / -1; width: 100%; height: 90px; object-fit: contain; background: var(--panel-2); border-radius: var(--r-ctl); }
  .pic span { min-width: 0; overflow-wrap: anywhere; }
  .pic small { color: var(--muted); font-size: var(--fs-xs); }
  .pic.on { border-color: var(--accent); background: var(--sel-bg); }
  .pic:disabled { opacity: .5; cursor: not-allowed; }
  .view { display: flex; flex-direction: column; gap: var(--sp-2); padding: var(--sp-3); min-width: 0; }
  .bar { display: flex; align-items: center; gap: var(--sp-2); }
  .bar .title { font: var(--fw-strong) var(--fs-md) var(--font-ui); }
  .nm { width: 220px; }
  .sp { flex: 1; }
  .stage { display: flex; justify-content: center; background: var(--panel-2); border-radius: var(--r-ctl); padding: var(--sp-2); }
  .frame { position: relative; }
  .frame img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: fill; user-select: none; }
  .frame svg { position: absolute; inset: 0; width: 100%; height: 100%; cursor: pointer; touch-action: none; }
  .frame svg.drawing { cursor: crosshair; }
  .spot { fill: var(--accent-soft); fill-opacity: .35; stroke: var(--accent); stroke-width: 2; }
  .spot.hot { fill-opacity: .6; }
  .spot.picked { stroke: var(--focus); stroke-width: 3; stroke-dasharray: 6 3; }
  .tag { position: absolute; transform: translate(-50%, -50%); padding: 1px var(--sp-2); border-radius: var(--r-pill); background: var(--panel); color: var(--text);
    border: 1px solid var(--border-strong); font: var(--fw-strong) var(--fs-xs) var(--font-ui); pointer-events: none; white-space: nowrap; }
  .tag.hot { border-color: var(--accent); }
  .spotrow { display: flex; align-items: flex-end; gap: var(--sp-3); }
  .spotrow .ds-field { min-width: 240px; }
  .ds-field > span { font: var(--fw-strong) var(--fs-xs)/1.3 var(--font-ui); color: var(--muted); }
  .muted { margin: 0; color: var(--muted); font-size: var(--fs-sm); display: flex; align-items: center; gap: var(--sp-1); }
  .empty { padding: var(--sp-6) 0; justify-content: center; }
</style>
