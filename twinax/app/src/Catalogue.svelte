<script module>
  let imageRequest, imageRequestAt = 0;
  function cachedImages(get) {
    if (!imageRequest || Date.now() - imageRequestAt > 30000) {
      imageRequestAt = Date.now();
      const request = get("/catalogue/images").catch((e) => {
        if (imageRequest === request) imageRequest = null;
        throw e;
      });
      imageRequest = request;
    }
    return imageRequest;
  }
</script>

<script>
  // Example labs (decision D8): ready-made labs that install with one click. A card shows the topology first, then what
  // the lab needs and whether this server has it, then its author and licence. The server keeps the download address;
  // "Add to labs" fetches the lab from its source and imports it (with the credit its licence asks for).
  import Message from "./ds/Message.svelte";
  import { onMount } from "svelte";
  import { get, post } from "./lib/api.js";
  import { lget, peek } from "./panels/kit.js";
  import Wait from "./ds/Wait.svelte";
  import { count } from "./lib/format.js";
  import { labTitle } from "./lib/homedata.js";
  import { readiness, order, STATE_WORD, OWN_IMAGE } from "./lib/examples.js";
  import { i_search as Search } from "./lib/lucide.js";
  import { i_download as Download } from "./lib/lucide.js";
  import { i_external_link as External } from "./lib/lucide.js";
  import { i_check as Check } from "./lib/lucide.js";
  import TopoThumb from "./TopoThumb.svelte";
  import Select from "./ds/Select.svelte";

  let { folder = "/", act = () => {} } = $props();
  let labs = $state(peek(null, "/catalogue/labs")?.labs || null), err = $state(""), imageFailed = $state(false), imageData = $state(null), q = $state(""), tag = $state(""), busy = $state(""), done = $state({}), last = $state(null);

  const tags = $derived.by(() => {
    const n = {};
    for (const l of labs || []) for (const t of new Set(l.tags || [])) n[t] = (n[t] || 0) + 1;
    return Object.entries(n).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).map((x) => x[0]);
  });
  const ready = $derived(Object.fromEntries((labs || []).map((l) => [l.id, readiness(l, imageData, imageFailed)])));
  const shown = $derived(order((labs || []).filter((l) => {
    if (tag && !(l.tags || []).includes(tag)) return false;
    const s = q.trim().toLowerCase();
    return !s || [l.title, l.author, l.licence, ...(l.tags || []), ...(l.words || []), ...(l.images || [])].join(" ").toLowerCase().includes(s);
  }), ready));

  async function getLab(l) {
    busy = l.id; err = "";
    try {
      const r = await post("/catalogue/labs/get", { id: l.id, folder });
      done = { ...done, [l.id]: r.imported };
      last = { title: l.title, path: r.imported[0], count: r.imported.length };
    } catch (e) { err = `${l.title}: ${e.message}`; } finally { busy = ""; }
  }
  function openLab() {
    try { sessionStorage.setItem("twinax.imgcheck", "1"); } catch (e) { /* only skips the images popup */ }
    act("openlab", last.path);
  }
  onMount(() => {                                   // Escape and an outside click are the popup's own (ds/Dialog)
    lget(null, "/catalogue/labs").then((r) => { labs = r.labs; }).catch((e) => { err = e.message; labs ||= []; });
    cachedImages(get).then((r) => { imageData = r.images; }).catch(() => { imageFailed = true; });
  });
</script>

<div class="cat" data-catalogue>
  <div class="find">
    <label class="search"><Search size={16} /><input type="search" placeholder="Search by title, topic or author" bind:value={q} data-cat-search aria-label="Search example labs" /></label>
    {#if tags.length}<Select bind:value={tag} label="Filter by topic" options={[{ value: "", label: "All topics" }, ...tags.map((t) => ({ value: t, label: t }))]} />{/if}
  </div>
  {#if err}<Message tone="bad">{err}</Message>{/if}
  {#if last}
    <div class="got" data-cat-done role="status">
      <Check size={16} />
      <span>{last.count > 1 ? `${count(last.count, "lab")} added (first: ${labTitle(last.path)}).` : `Added as ${labTitle(last.path)}.`}</span>
      <span class="sp"></span>
      <button class="ds-btn s primary" onclick={openLab}>Open it</button>
    </div>
  {/if}
  {#if labs === null}<Wait rows={8} />
  {:else if !shown.length}<p class="muted">{labs.length ? "No example lab matches." : "No example labs are available."}</p>
  {:else}
    <div class="grid">
      {#each shown as l (l.id)}
        {@const r = ready[l.id]}
        <article class="card" data-cat-card={l.id}>
          <TopoThumb thumb={l.thumb} empty="Picture not loaded yet" />
          <div class="body">
            <b class="title">{l.title}</b>
            {#if l.own_image && !(r.rows.length && r.all)}<span class="ds-chip warn own" data-cat-own>{OWN_IMAGE}</span>{/if}
            <span class="meta">{#if l.thumb}<span data-cat-nodes>{count(l.nodes, "device")}</span>{/if}{#each (l.tags || []).slice(0, 3) as t}<span>{t}</span>{/each}</span>
            {#if r.rows.length}
              <ul class="needs" aria-label="Images it needs">
                {#each r.rows as image (image.key)}
                  <li title={image.image}><span class="name">{image.name}</span>{#if image.status !== "checking"}<span class="ds-chip {image.tone}">{STATE_WORD[image.status]}</span>{/if}</li>
                {/each}
              </ul>
            {/if}
            <div class="foot">
              <span class="lic" title="{l.author} · {l.licence}">{l.author} ·<a href={l.licence_url} target="_blank" rel="noopener noreferrer">{l.licence}</a>
                <a class="src" href={l.repo} target="_blank" rel="noopener noreferrer" aria-label="Source of this lab" title="Source of this lab"><External size={16} /></a></span>
              {#if done[l.id]}<span class="ok"><Check size={16} />Added</span>{/if}
              <button class="ds-btn s {done[l.id] ? '' : 'primary'}" data-cat-get disabled={!!busy} onclick={() => getLab(l)}><Download size={16} />{busy === l.id ? "Adding" : done[l.id] ? "Add again" : "Add to labs"}</button>
            </div>
          </div>
        </article>
      {/each}
    </div>
  {/if}
</div>

<style>
  .cat { display: flex; flex-direction: column; gap: var(--sp-3); min-width: 0; flex: 1; min-height: 0; padding: var(--sp-4) var(--sp-5) var(--sp-5); }
  p { margin: 0; }
  .muted { color: var(--muted); font-size: var(--fs-sm); }
  .find { display: flex; gap: var(--sp-2); align-items: center; flex: none; }
  .search { flex: 1; display: flex; align-items: center; gap: var(--sp-2); height: var(--ctl-h); padding: 0 var(--sp-3); border: 1px solid var(--border-control); border-radius: var(--r-ctl); background: var(--panel); color: var(--muted); }
  .search:focus-within { border-color: var(--focus); box-shadow: 0 0 0 1px var(--focus); }
  .search input { flex: 1; min-width: 0; border: 0; outline: 0; background: transparent; color: var(--text); font: var(--fs-md) var(--font-ui); }
  .got { display: flex; align-items: center; gap: var(--sp-2); padding: var(--sp-2) var(--sp-3); border-radius: var(--r-ctl); background: var(--ok-soft); color: var(--ok-text); font-size: var(--fs-sm); flex: none; }
  .got span:not(.sp) { color: var(--text); }
  /* rows take their content's height: the cards clip (overflow: hidden), which let a height-capped grid squash them to bars */
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); grid-auto-rows: max-content; align-content: start; gap: var(--sp-3); overflow: auto; flex: 1; min-height: 0; padding: 2px; }
  .card { display: flex; flex-direction: column; border: 1px solid var(--border); border-radius: var(--r-box); background: var(--panel); min-width: 0; overflow: hidden; }
  .card > :global(.art) { border-bottom: 1px solid var(--border); }
  .body { display: flex; flex-direction: column; gap: var(--sp-2); padding: var(--sp-3); flex: 1; min-width: 0; }
  .title { overflow-wrap: anywhere; font-size: var(--fs-md); }
  .meta { display: block; overflow-wrap: anywhere; color: var(--muted); font-size: var(--fs-xs); }
  .meta span + span::before { margin-left: var(--sp-2); }
  .meta span + span::before { content: "·"; margin-right: var(--sp-2); }
  .own { align-self: flex-start; }
  .needs { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: var(--sp-1); }
  .needs li { display: flex; align-items: center; justify-content: space-between; gap: var(--sp-2); font-size: var(--fs-xs); }
  .needs .name { min-width: 0; overflow-wrap: anywhere; }
  .needs .ds-chip { flex: none; }
  .foot { margin-top: auto; padding-top: var(--sp-1); display: flex; align-items: center; gap: var(--sp-2); }
  .lic { flex: 1; min-width: 0; color: var(--muted); font-size: var(--fs-xs); overflow-wrap: anywhere; }
  .lic a { color: var(--text); }
  .src { margin-left: var(--sp-1); vertical-align: -2px; }
  .ok { display: inline-flex; align-items: center; gap: var(--sp-1); font-size: var(--fs-xs); font-weight: var(--fw-strong); color: var(--ok-text); }
  .sp { flex: 1; }
</style>
