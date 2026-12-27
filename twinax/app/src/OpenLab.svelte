<script>
  // Open lab, and Recent labs (look list row 7): one table over the overview the Labs page reads too, so it opens filled and
  // a search looks in every folder. recent: the paths this browser opened last, or null.
  import { lget, lpost, peek } from "./panels/kit.js";
  import { ALL, TRASH_LIST, dirOf, folderName, viewOf, within } from "./lib/homedata.js";
  import { TRASH } from "./lib/api.js";
  import { count } from "./lib/format.js";
  import Empty from "./ds/Empty.svelte";
  import Message from "./ds/Message.svelte";
  import Wait from "./ds/Wait.svelte";
  import { i_search as Search, i_folder as Folder, i_trash as Trash, i_chevron_right as Chevron, i_arrow_up as Up, i_arrow_down as Down, i_undo_2 as Undo } from "./lib/lucide.js";
  let { recent = null, canEdit = true, onopen = () => {} } = $props();

  let all = $state.raw(peek(null, ALL) || null), trash = $state.raw(peek(null, TRASH_LIST) || null), failed = $state(""), refused = $state("");      // refused: a Restore's answer, kept when the lists are read again (V-42)
  let q = $state(""), folder = $state("/"), by = $state("name"), down = $state(false);
  const load = (path, keep) => lget(null, path).then((d) => { keep(d); failed = ""; }, (e) => (failed = e.message));
  load(ALL, (d) => (all = d));
  const inTrash = $derived((folder === TRASH || folder.startsWith(`${TRASH}/`)) && !q.trim());
  // a lab in the Trash is brought back, never opened there: the next Empty trash would take it with its running devices (Duet C-216)
  async function restore(l) {
    refused = "";
    try { await lpost(null, "/labs/restore", { path: l.path }); } catch (e) { refused = e.message; }
    load(TRASH_LIST, (d) => (trash = d)); load(ALL, (d) => (all = d));
  }
  $effect(() => { if (inTrash) load(TRASH_LIST, (d) => (trash = d)); });
  const source = $derived(inTrash ? trash : all);
  const view = $derived(viewOf(all, { view: inTrash ? "trash" : recent && !q.trim() ? "recent" : "folder", folder, q, recent: recent || [], trash }));
  const KEY = { name: (l) => l.name.toLowerCase(), nodes: (l) => l.nodes, mtime: (l) => l.mtime || 0 };
  const labs = $derived(recent && !q.trim() ? view.labs : [...view.labs].sort((a, b) => { const x = KEY[by](a), y = KEY[by](b); return (x < y ? -1 : x > y ? 1 : 0) * (down ? -1 : 1); }));
  const nested = $derived(!!q.trim() || !!recent);
  const sort = (k) => { if (by === k) down = !down; else { by = k; down = k !== "name"; } };
  const parts = $derived(folder.split("/").filter(Boolean));
  const changed = (t) => (t ? new Date(t * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "–");
  const COLS = [["name", "Name"], ["nodes", "Devices"], ["mtime", "Changed"]];
</script>

<div class="head">
  <label class="ds-find"><Search size={16} /><input type="search" bind:value={q} data-focus placeholder="Find a lab" aria-label="Find a lab in every folder" onkeydown={(e) => { if (e.key === "Enter" && q.trim() && labs[0]) { e.preventDefault(); onopen(labs[0].path); } }} /></label>
  {#if !recent && !q.trim() && parts.length}
    <nav aria-label="Folder"><button class="ds-btn quiet s" onclick={() => (folder = "/")}>{folderName("/")}</button>{#each parts as p, i}<Chevron size={16} /><button class="ds-btn quiet s" disabled={i === parts.length - 1} onclick={() => (folder = "/" + parts.slice(0, i + 1).join("/"))}>{p}</button>{/each}</nav>
  {/if}
</div>
{#if refused || failed}<Message tone="bad">{refused || failed}</Message>{/if}
{#if !source}{#if !failed}<Wait rows={6} />{/if}
{:else if labs.length || view.folders.length || (folder === "/" && !nested && all.trash)}
  <div class="list"><table class="ds-table">
    <thead><tr>{#each COLS as [k, label]}<th class:num={k === "nodes"} aria-sort={by === k && !recent ? (down ? "descending" : "ascending") : undefined}>{#if recent}{label}{:else}<button class="ds-th" onclick={() => sort(k)}>{label}{#if by === k}{#if down}<Down size={16} />{:else}<Up size={16} />{/if}{/if}</button>{/if}</th>{#if k === "name" && nested}<th>Folder</th>{/if}{/each}</tr></thead>
    <tbody>
      {#each view.folders as f (f.path)}<tr data-folder={f.path} onclick={() => (folder = f.path)}><td><button class="ds-name"><Folder size={16} /><span>{f.name}</span></button> <span class="muted">{count(within(all, f.path), "lab")}</span></td><td class="num"></td><td></td></tr>{/each}
      {#each labs as l (l.path)}<tr data-lab={l.path} onclick={() => inTrash || onopen(l.path)}><td>{#if inTrash}<span class="back"><span class="wrap">{l.name}</span>{#if canEdit}<button class="ds-btn s" data-restore onclick={() => restore(l)}><Undo size={16} />Restore</button>{/if}</span>{:else}<button class="ds-name" title={l.name}><span>{l.name}</span></button>{/if}</td>{#if nested}<td class="muted">{folderName(dirOf(l.path))}</td>{/if}<td class="num">{l.nodes}</td><td class="muted">{changed(l.mtime)}</td></tr>{/each}
      {#if folder === "/" && !nested && all.trash}<tr data-folder={TRASH} onclick={() => (folder = TRASH)}><td class="muted"><button class="ds-name dim"><Trash size={16} /><span>Trash</span></button> {count(all.trash, "lab")}</td><td class="num"></td><td></td></tr>{/if}
    </tbody>
  </table></div>
{:else}<Empty text={q.trim() ? `No lab has "${q.trim()}" in its name.` : recent ? "No lab opened on this computer yet." : "No labs here."} />{/if}

<style>
  .head { display: flex; align-items: center; gap: var(--sp-3); flex-wrap: wrap; } .ds-find { width: 320px; max-width: 100%; }
  nav { display: flex; align-items: center; color: var(--muted); }
  .back { display: flex; align-items: center; justify-content: space-between; gap: var(--sp-3); } .wrap { overflow-wrap: anywhere; }
  .list { flex: 1; min-height: 0; overflow: auto; } tr { cursor: pointer; } .muted { color: var(--muted); } .dim { color: var(--muted); font-weight: var(--fw-regular); }
</style>
