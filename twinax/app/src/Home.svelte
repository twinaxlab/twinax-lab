<script>
  // The Labs page (look work 2026-12-19): the labs as a list, or as pictures; folders first; one status line above the list.
  // A click on a row opens the lab; its actions (More) show on hover and on keyboard focus, and a right click holds them too.
  import { onMount, untrack } from "svelte";
  import { get, post } from "./lib/api.js";
  import { requests, viewOf, totalsOf, restoreTo, dirOf, folderName, within, ALL, TRASH_LIST, STATUS } from "./lib/homedata.js";
  import { day0Said } from "./lib/day0.js";
  import { count } from "./lib/format.js";
  import Menu from "./Menu.svelte";
  import PageHead from "./PageHead.svelte";
  import TopoThumb from "./TopoThumb.svelte";
  import HomeStatus from "./HomeStatus.svelte";
  import Button from "./ds/Button.svelte";
  import Empty from "./ds/Empty.svelte";
  import Tabs from "./ds/Tabs.svelte";
  import Message from "./ds/Message.svelte";
  import { i_chevron_right as ChevronRight, i_ellipsis as More, i_folder as Folder, i_folder_plus as FolderPlus, i_layout_grid as Grid, i_list as List,
    i_plus as Plus, i_search as Search, i_trash as Trash, i_undo_2 as Undo, i_upload as Upload } from "./lib/lucide.js";

  // folder: kept by the app, so the list comes back to it after another page, and an example lab is made in it
  let { me, role = "", ctx, status: boot = null, folder = $bindable("/"), open = () => {}, act = () => {}, say = () => {} } = $props();
  let view = $state("folder");                     // folder | recent | running | trash
  let q = $state("");
  const searching = $derived(!!q.trim());
  let menu = $state(null);
  let all = $state(null);                          // the one deep answer every view, folder and count is read from (F38)
  let trashList = $state(null);
  let failed = $state("");                         // why the labs could not be read; shown once, in place, until it recovers (F74)
  let st = $state(untrack(() => boot)), stAt = $state(untrack(() => (boot ? Date.now() : null))), stErr = $state("");   // the system status, opened filled with the sign-in answer
  const recent = () => { try { return JSON.parse(localStorage.getItem(`twinax.recent.${me}`) || "[]"); } catch (e) { return []; } };

  // One refresh: each address once (lib/homedata.js requests), never two at a time; a slower, older answer never
  // overwrites a newer one. The status pane is asked only while it is shown.
  let busy = false, seq = 0;
  async function refresh(force = false) {
    if (busy && !force) return;
    busy = true;
    const fresh = stAt && Date.now() - stAt < 4000;     // the sign-in answer of this page load: not asked again at once
    const my = ++seq, want = requests({ view, status: force || !fresh });
    const got = await Promise.allSettled(want.map((u) => get(u)));
    busy = false;
    if (my !== seq) return;
    want.forEach((u, i) => {
      const r = got[i], okv = r.status === "fulfilled";
      if (u === ALL) { if (okv) { if (!all && r.value.home && folder === "/") folder = r.value.home; all = r.value; failed = ""; } else failed = r.reason?.message || "no answer"; }
      else if (u === TRASH_LIST) { if (okv) trashList = r.value; else failed = r.reason?.message || "no answer"; }
      else if (u === STATUS) { if (okv) { st = r.value; stAt = Date.now(); stErr = ""; } else stErr = r.reason?.message || "no answer"; }
    });
  }
  const shownView = $derived(viewOf(all, { view, folder, q, recent: view === "recent" ? recent() : [], trash: trashList }));
  const totals = $derived(totalsOf(all, recent()));
  const loading = $derived(view === "trash" ? !trashList && !failed : !all && !failed);
  $effect(() => { if (view === "trash") untrack(() => refresh(true)); });    // the one view with its own listing: asked when opened
  onMount(() => {                                  // one timer for the page (F38); a hidden tab asks nothing and catches up when shown
    refresh();
    const t = setInterval(() => { if (!document.hidden) refresh(); }, 5000);
    const seen = () => { if (!document.hidden) refresh(); };
    document.addEventListener("visibilitychange", seen);
    return () => { clearInterval(t); document.removeEventListener("visibilitychange", seen); };
  });
  const crumbs = $derived(folder === "/" ? [] : folder.split("/").filter(Boolean).map((p, i, a) => ({ name: p, path: "/" + a.slice(0, i + 1).join("/") })));

  // one way to open a lab (App): its address, and Back returns here (F28). A click opens it, so a double click must not open it twice.
  let opening = "";
  let down = null;                                          // a row pressed and dragged over is text being picked, not a lab being opened
  const dragged = (e) => !!down && Math.hypot(e.clientX - down.clientX, e.clientY - down.clientY) > 5;
  const openLab = async (l) => { if (opening || l.unreadable) return; opening = l.path; try { await act("openlab", l.path); } finally { opening = ""; } };

  let shape = $state((() => { try { return localStorage.getItem(`twinax.home.shape.${me}`) || "list"; } catch (e) { return "list"; } })());
  $effect(() => { try { localStorage.setItem(`twinax.home.shape.${me}`, shape); } catch (e) { /* this browser only */ } });
  const shown = $derived(shownView.labs);
  const n = (v) => (totals ? v : "–");
  const others = (l) => l.users.filter((u) => u !== me);
  const anyOpen = $derived(shown.some((l) => others(l).length));
  const nested = $derived(view !== "folder" || searching);      // labs of several folders in one list: the folder is a column
  const folders = $derived(view === "folder" && !searching ? shownView.folders : []);
  const nothing = $derived(searching ? `No lab matches "${q.trim()}".` : view === "trash" ? "The trash is empty." : view === "running" ? "No device is running."
    : folder !== "/" ? "This folder is empty." : "No labs yet.");
  const dir = (l) => folderName(dirOf(l.path));
  const when = (t) => {
    const d = new Date(t * 1000), clock = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    return d.toDateString() === new Date().toDateString() ? `Today, ${clock}` : `${d.toLocaleDateString([], { day: "numeric", month: "short" })}, ${clock}`;
  };
  const inTrash = $derived(view === "trash");
  const canEdit = $derived(role !== "user");                  // a student runs labs and exports them, never changes or deletes them
  // every way to act on a lab ends with one refresh; a failure is said in a sentence (F25)
  const doing = (fn, done) => async (...a) => { try { const r = await fn(...a); refresh(true); if (done) say(done(r, ...a)); } catch (e) { say(e.message, true); } };
  const asked = (fn) => async (v) => { await fn(v); refresh(true); };        // a prompt's: refused, it says why itself and keeps what was typed
  const NAME_HINT = "Letters without accents, digits, spaces and - _ . +";
  const restore = doing((l) => post("/labs/restore", { path: l.path }), (r) => `Restored to ${r.path}`);
  const whole = (c, l) => !l?.unreadable;                     // a file nobody can read has one thing to do: go
  const cardItems = $derived([
    { id: "card.open", label: "Open", icon: "folder-open", group: 1, enabled: () => true, run: (c, l) => openLab(l), visible: (c, l) => !inTrash && whole(c, l) },
    { id: "card.rename", label: "Rename", icon: "pencil", group: 2, enabled: (c, l) => (l.running ? "stop its devices first" : true), visible: (c, l) => !inTrash && canEdit && whole(c, l),
      run: (c, l) => open("prompt", { title: `Rename ${l.name}`, ok: "Rename", value: l.name, hint: NAME_HINT, fn: asked((v) => post("/labs/rename", { path: l.path, name: v })) }) },
    { id: "card.move", label: "Move to folder", icon: "file-output", group: 2, enabled: (c, l) => (l.running ? "stop its devices first" : true), visible: (c, l) => !inTrash && canEdit && whole(c, l),
      run: (c, l) => open("prompt", { title: `Move ${l.name}`, label: "Folder", ok: "Move", folders: true, value: dirOf(l.path), fn: asked((v) => post("/labs/move", { path: l.path, folder: v })) }) },
    { id: "card.clone", label: "Clone", icon: "copy", group: 2, enabled: () => true, visible: (c, l) => !inTrash && canEdit && whole(c, l),
      run: doing((c, l) => post("/labs/clone", { path: l.path }), (r, c, l) => `Cloned ${l.name}.${day0Said(r)}${r.left_out ? ` Left out: ${r.left_out.join("; ")}.` : ""}`) },   // and what became of its day-0 texts (step 7)
    { id: "card.export", label: "Export lab file", icon: "download", group: 3, enabled: () => true, run: (c, l) => act("exportlab", l), visible: (c, l) => !inTrash && whole(c, l) },
    { id: "card.trash", label: "Put in the trash", icon: "trash", group: 4, enabled: (c, l) => (l.running ? "stop its devices first" : true), visible: () => !inTrash && canEdit,
      run: (c, l) => open("confirm", { text: `Put ${l.name} in the trash? You can still bring it back until the trash is emptied.`, ok: "Put in trash", danger: true,
        fn: doing(() => post("/labs/trash", { path: l.path })) }) },
    { id: "card.restore", label: "Restore", icon: "undo-2", group: 1, enabled: () => true, visible: () => inTrash && canEdit, run: (c, l) => restore(l) },
  ]);

  // a folder goes with its labs put in the trash first (each comes back to this folder, which Restore makes again); a lab that
  // runs keeps it; stopped half-way, the labs already in the trash stay there and the folder stays (owner 12-24: no way to delete one)
  const labsOf = (f) => (all?.labs || []).filter((l) => l.path.startsWith(`${f.path}/`));
  const folderItems = $derived([
    { id: "folder.open", label: "Open", icon: "folder-open", group: 1, enabled: () => true, run: (c, f) => (folder = f.path) },
    { id: "folder.delete", label: "Delete folder", icon: "trash", group: 4, visible: () => canEdit,
      enabled: (c, f) => (labsOf(f).some((l) => l.running) ? "stop the devices of its labs first" : true),
      run: (c, f) => { const ls = labsOf(f);
        open("confirm", { text: ls.length ? `Delete the folder ${f.name}? Its ${count(ls.length, "lab")} go to the trash first; you can bring them back until the trash is emptied.` : `Delete the empty folder ${f.name}?`,
          ok: "Delete folder", danger: true, fn: doing(async () => { for (const l of ls) await post("/labs/trash", { path: l.path }); return post("/labs/folder/delete", { path: f.path }); }) }); } },
  ]);
  function newFolder() {
    open("prompt", { title: "New folder", ok: "Create", value: "", hint: NAME_HINT, fn: asked((v) => post("/labs/folder", { path: `${folder === "/" ? "" : folder}/${v}` })) });
  }
  function emptyTrash() {
    open("confirm", { text: "Delete every lab in the trash for good? This cannot be undone.", ok: "Empty trash", danger: true, fn: doing(() => post("/labs/empty-trash", {})) });
  }
  function moreOf(e, l) { e.stopPropagation(); const r = e.currentTarget.getBoundingClientRect(); menu = { target: l, x: r.left, y: r.bottom + 4 }; }
  const byHand = (e, l) => { e.preventDefault(); if (l.unreadable && !canEdit) return; menu = { target: l, x: e.clientX, y: e.clientY }; };
  const dirMenu = (e, f, at) => { e.preventDefault(); e.stopPropagation(); const r = at && e.currentTarget.getBoundingClientRect(); menu = { dir: true, target: f, x: at ? r.left : e.clientX, y: at ? r.bottom + 4 : e.clientY }; };
</script>

<svelte:document onpointerdown={(e) => { if (menu && !e.target.closest?.("[data-menu]")) menu = null; }} onkeydown={(e) => { if (e.key === "Escape") menu = null; }} />

{#snippet stateOf(l)}{#if l.unreadable}<span class="ds-state fail" data-unreadable>Cannot be read: {l.unreadable}</span>{:else}<span class="ds-state {l.running ? "run" : "off"}">{l.running ? `${l.running} running` : "Stopped"}</span>{/if}{/snippet}
{#snippet more(l)}{#if !l.unreadable || canEdit}<button class="ds-btn quiet icon s" data-more aria-label="More for {l.name}" title="More" aria-haspopup="menu" onclick={(e) => moreOf(e, l)}><More size={16} /></button>{/if}{/snippet}
{#snippet back(l)}<Button size="s" data-restore title="Back to {restoreTo(l)}" onclick={(e) => { e.stopPropagation(); restore(l); }}><Undo size={16} />Restore</Button>{/snippet}

<section class="outer" data-home aria-label="Labs">
  <PageHead title="Labs">
    {#snippet after()}<label class="ds-find"><Search size={16} /><input type="search" data-find-lab placeholder="Find a lab" aria-label="Find a lab in every folder" bind:value={q} /></label>{/snippet}
    {#if view === "trash"}{#if canEdit && !trashList?.partly}<Button variant="danger" onclick={emptyTrash} disabled={!trashList?.labs?.length}><Trash size={16} />Empty trash</Button>{/if}
    {:else if canEdit}
      {#if role === "admin"}<Button data-home-movein onclick={() => open("settings", { tab: "movein" })}>Move labs here</Button>{/if}
      <Button data-import onclick={() => act("import", folder)}><Upload size={16} />Import</Button>
      {#if view === "folder"}<Button data-newfolder onclick={newFolder}><FolderPlus size={16} />New folder</Button>{/if}
      <Button variant="primary" data-newlab onclick={() => open("newlab", { folder })}><Plus size={16} />New lab</Button>
    {/if}
  </PageHead>

  <div class="work">
    <div class="main">
      <div class="bar">
        <Tabs label="Labs" attr="data-home-view" bind:active={view} onchange={(v) => { if (v === "folder") folder = all?.home || "/"; }}
          tabs={[{ id: "folder", label: `All labs ${n(totals?.labs)}` }, { id: "running", label: `Running ${n(totals?.runningLabs)}` }, { id: "trash", label: `Trash ${n(totals?.trash)}` }]} />
        <span class="sp"></span>
        <HomeStatus {role} onManage={() => open("settings", { tab: "cluster" })} onUpdates={() => open("settings", { tab: "updates" })} s={st} at={stAt} err={stErr} retry={() => refresh(true)} />
        <div class="ds-seg" role="radiogroup" aria-label="Show as">
          <button role="radio" aria-checked={shape === "list"} title="List" aria-label="List" onclick={() => (shape = "list")}><List size={16} /></button>
          <button role="radio" aria-checked={shape === "grid"} title="Pictures" aria-label="Pictures" onclick={() => (shape = "grid")}><Grid size={16} /></button>
        </div>
      </div>

      <div class="scroll" role="region" tabindex="0" aria-label="Labs list"><div class="wide">
        {#if failed}<div class="fail" role="alert"><Message tone="bad">The labs could not be read ({failed}).{shown.length ? " This list may be out of date." : ""} <Button size="s" onclick={() => refresh(true)}>Retry</Button></Message></div>{/if}
        {#if view === "folder" && !searching && crumbs.length}
          <nav class="crumbs" aria-label="Folder"><button onclick={() => (folder = "/")}>Labs</button>{#each crumbs as c, i}<ChevronRight size={16} /><button aria-current={i === crumbs.length - 1 ? "page" : undefined} title={c.name} onclick={() => (folder = c.path)}>{c.name}</button>{/each}</nav>
        {/if}
        {#if folders.length && shape === "grid"}
          <div class="folders">{#each folders as f (f.path)}<button class="folder" data-folder={f.path} title={f.name} onclick={() => (folder = f.path)} oncontextmenu={(e) => !inTrash && dirMenu(e, f)}><Folder size={20} /><b>{f.name}</b><small>{count(within(all, f.path), "lab")}</small></button>{/each}</div>
        {/if}
        {#if (shown.length || folders.length) && shape === "list"}
          <table class="ds-table">
            <thead><tr><th>Lab</th>{#if nested}<th>{inTrash ? "Comes from" : "Folder"}</th>{/if}<th class="num">Devices</th><th>State</th>{#if anyOpen}<th>Open by</th>{/if}<th>Changed</th><th class="go"><span class="sr">Actions</span></th></tr></thead>
            <tbody>
              {#each folders as f (f.path)}
                <tr class="dir" data-folder={f.path} class:keep={menu?.target === f} onpointerdown={(e) => (down = e)} onclick={(e) => !dragged(e) && (folder = f.path)} oncontextmenu={(e) => dirMenu(e, f)}><td class="name"><button class="ds-name" onclick={(e) => { e.stopPropagation(); folder = f.path; }}><Folder size={16} /><span>{f.name}</span></button> <span class="muted">{count(within(all, f.path), "lab")}</span></td><td class="num"></td><td></td>{#if anyOpen}<td></td>{/if}<td></td><td class="go"><button class="ds-btn quiet icon s" data-folder-more aria-label="More for {f.name}" title="More" aria-haspopup="menu" onclick={(e) => dirMenu(e, f, true)}><More size={16} /></button></td></tr>
              {/each}
              {#each shown as l (l.path)}
                <tr data-card={l.path} class:live={!inTrash && !l.unreadable} class:keep={menu?.target === l} onpointerdown={(e) => (down = e)} onclick={(e) => !inTrash && !dragged(e) && openLab(l)} oncontextmenu={(e) => byHand(e, l)}>
                  <td class="name">{#if inTrash || l.unreadable}<b class="plain" title={l.name}>{l.name}</b>{:else}<button class="ds-name" title="Open {l.name}" onclick={(e) => { e.stopPropagation(); openLab(l); }}><span>{l.name}</span></button>{/if}</td>
                  {#if nested}<td class="muted cut" title={inTrash ? restoreTo(l) : dir(l)}>{inTrash ? restoreTo(l) : dir(l)}</td>{/if}
                  <td class="num">{l.nodes}</td><td>{@render stateOf(l)}</td>
                  {#if anyOpen}<td class="muted cut" title={others(l).join(", ")}>{others(l).join(", ")}</td>{/if}
                  <td class="muted">{when(l.mtime)}</td>
                  <td class="go">{#if inTrash}{#if canEdit}{@render back(l)}{/if}{:else}{@render more(l)}{/if}</td>
                </tr>
              {/each}
            </tbody>
          </table>
        {:else if shown.length}
          <div class="grid">
            {#each shown as l (l.path)}
              <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
              <div class="card" class:live={!inTrash && !l.unreadable} class:keep={menu?.target === l} data-card={l.path} onpointerdown={(e) => (down = e)} onclick={(e) => !inTrash && !dragged(e) && openLab(l)} oncontextmenu={(e) => byHand(e, l)}>
                <TopoThumb thumb={l.thumb} running={l.running} />
                <div class="meta">
                  {#if inTrash || l.unreadable}<b class="plain" title={l.name}>{l.name}</b>{:else}<button class="ds-name" title="Open {l.name}" onclick={(e) => { e.stopPropagation(); openLab(l); }}><span>{l.name}</span></button>{/if}
                  {#if inTrash}{#if canEdit}{@render back(l)}{/if}{:else}{@render more(l)}{/if}
                  {@render stateOf(l)}<span class="muted">{count(l.nodes, "device")}</span>
                  {#if others(l).length}<span class="muted full">Open by {others(l).join(", ")}</span>{/if}
                  {#if nested}<span class="muted full">{inTrash ? restoreTo(l) : dir(l)}</span>{/if}
                </div>
              </div>
            {/each}
          </div>
        {/if}
        {#if !shown.length && !folders.length && !loading && !failed}
          <div class="none">{#if canEdit && view === "folder" && !searching && folder === "/"}<Empty text={nothing} action="Start from an example" onaction={() => open("catalogue", { folder })} />{:else}<Empty text={nothing} />{/if}</div>
        {/if}
      </div></div>
    </div>

  </div>
</section>
{#if menu}<Menu items={menu.dir ? folderItems : cardItems} {ctx} target={menu.target} x={menu.x} y={menu.y} fixed onDone={() => (menu = null)} />{/if}

<style>
  .outer { display: flex; flex-direction: column; height: 100%; min-height: 0; background: var(--panel); }
  .work { position: relative; flex: 1; min-height: 0; display: flex; }
  .main { flex: 1; min-width: 0; display: flex; flex-direction: column; container: labs / inline-size; }
  .sp { flex: 1; } .muted { color: var(--muted); } .sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
  .bar { flex: none; display: flex; align-items: center; gap: var(--sp-5); height: 46px; padding: 0 var(--sp-5); border-bottom: 1px solid var(--border); }
  .bar > :global(.ds-tabs) { align-self: flex-end; border-bottom: 0; } .bar .ds-seg button { display: grid; place-items: center; height: 26px; padding: 0 var(--sp-2); }
  /* read across, never across a whole wide screen (row 57) */
  .scroll { flex: 1; overflow: auto; } .wide { padding: 0 var(--sp-2) var(--sp-6); }
  .fail { margin: var(--sp-3); }
  .crumbs { display: flex; flex-wrap: wrap; align-items: center; gap: var(--sp-1); padding: var(--sp-3) var(--sp-3) var(--sp-1); color: var(--muted); }
  .crumbs button { text-align: left; overflow-wrap: anywhere; border: 0; background: none; padding: 0; color: var(--muted); font: var(--fs-md) var(--font-ui); cursor: pointer; }
  .crumbs button:hover { color: var(--text); text-decoration: underline; text-underline-offset: 2px; } .crumbs button[aria-current="page"] { color: var(--text); font-weight: var(--fw-strong); }
  .ds-table tr { cursor: default; } .ds-table .dir { cursor: pointer; } .ds-table td, .ds-table th { white-space: nowrap; }
  .ds-table td:is(.name, .cut) { white-space: normal; padding-block: var(--sp-1); overflow-wrap: anywhere; } .name { width: 45%; min-width: 14ch; } .ds-name { white-space: normal; text-align: left; } .ds-name span, .plain { min-width: 0; overflow-wrap: anywhere; } .plain { display: block; font-weight: var(--fw-strong); } .dir :global(svg) { flex: none; color: var(--muted); }
  .cut { max-width: 180px; min-width: 10ch; } .go { width: 1%; text-align: right; }
  .folders { display: flex; flex-wrap: wrap; gap: var(--sp-2); padding: var(--sp-4) var(--sp-3) 0; }
  .folder { display: flex; align-items: center; gap: var(--sp-2); max-width: 280px; min-height: 40px; padding: var(--sp-1) var(--sp-3); text-align: left; border: 1px solid var(--border); border-radius: var(--r-ctl); background: none; color: var(--text); font: var(--fs-md) var(--font-ui); cursor: pointer; }
  .folder b { min-width: 0; overflow-wrap: anywhere; font-weight: var(--fw-strong); } .folder small { color: var(--muted); white-space: nowrap; } .folder:hover { border-color: var(--accent); } .folder :global(svg) { flex: none; color: var(--muted); }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: var(--sp-4); padding: var(--sp-4) var(--sp-3); }
  .card { min-width: 0; border: 1px solid var(--border); border-radius: var(--r-box); overflow: hidden; cursor: default; } .card:hover { border-color: var(--border-strong); }
  .meta { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center; gap: var(--sp-1) var(--sp-2); padding: var(--sp-2) var(--sp-2) var(--sp-3) var(--sp-3); border-top: 1px solid var(--border); font-size: var(--fs-sm); }
  .meta > :global(.icon), .meta > :global(.ds-btn) { justify-self: end; }
  .meta .full { grid-column: 1 / -1; overflow-wrap: anywhere; }
  .none { padding: var(--sp-5) var(--sp-3); }
  /* a row opens its lab: the pointer says so; its actions show on hover and on keyboard focus (always where there is no hover) */
  .ds-table tr.live, .card.live { cursor: pointer; }
  [data-more] { opacity: 0; } .live:hover [data-more], .live:focus-within [data-more], .keep [data-more], [data-more]:focus-visible { opacity: 1; }
  @media (hover: none) { [data-more] { opacity: 1; } }
</style>
