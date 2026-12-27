<script module>
  // The last listing of each disk: a popup opened again shows it at once and reads it anew underneath (row 15).
  const kept = new Map();                 // "<whose>" -> its disks | "<whose> <disk>" -> { fsList, fs, dir, entries }
</script>

<script>
  // Disk files (lane L6e): the files inside a stopped device's own disk, or inside an image, looked at and changed without
  // starting anything. Each step opens the disk on the machine that holds it, does one thing and closes it again (a few
  // seconds each). An image that devices in labs use opens read only: its devices' disks are built over it.
  import Message from "./ds/Message.svelte";
  import Wait from "./ds/Wait.svelte";
  import { untrack } from "svelte";
  import { get, post } from "./lib/api.js";
  import { crumbs, parentOf, joinPath, rows, decodeText, encodeText, bytesToB64, b64ToBytes, fmtBytes, fsWord, nameOk, EDIT_MAX } from "./lib/l6e.js";
  import { i_folder as FolderIcon, i_file_pen as FileIcon, i_external_link as LinkIcon, i_upload as UploadIcon, i_trash as TrashIcon,
           i_download as DownloadIcon, i_plus as PlusIcon, i_arrow_right as Arrow } from "./lib/lucide.js";

  // target: {node: id} or {image: name}; files: the image's disk files (an image); readOnly: why it opens read only, or ""
  let { target, labPath = "", files = null, readOnly = "", confirm = (t, f) => f(), setGuard = () => {} } = $props();
  let disks = $state(files), why = $state(""), disk = $state(""), fsList = $state(null), fs = $state(""), dir = $state("/");
  let entries = $state([]), open = $state(null), text = $state(""), busy = $state(""), err = $state(""), newName = $state(null);
  const dirty = () => open && !open.binary && text !== open.text;
  const ask = (body) => post("/l6e/edit", { ...target, disk, ...body });

  $effect(() => {
    setGuard(() => (!dirty() ? true : new Promise((done) => confirm("Discard the changes to this file?", () => done(true), () => done(false), { ok: "Discard", danger: true }))));
    return () => setGuard(null);
  });

  async function step(label, fn) {
    busy = label; err = "";
    try { return await fn(); } catch (e) { err = e.message; return null; } finally { busy = ""; }
  }
  async function start() {
    if (!disks) {
      const was = kept.get(whose);
      if (was) { disks = was; fill(was[0]); }
      const pre = await step("Reading the device's disks", () => get(`/l6e/save?node=${encodeURIComponent(target.node)}`));
      if (!pre) { drop(disk); return; }
      disks = (pre.files || []).filter((f) => pre.disks?.[f]?.overlay);
      if (!disks.length) { drop(disk); why = "This device never started, so it has no disk of its own yet."; return; }
      kept.set(whose, disks);
    }
    if (disks.length) pickDisk(disks[0]);
  }
  // Every way away from an open file with unsaved changes asks first, as Back and closing do: the disk and filesystem
  // choices and the folder links dropped the changes without a word (Codex part 3, C11)
  const leave = (go, undo) => (dirty() ? confirm("Discard the changes to this file?", go, undo || (() => {}), { ok: "Discard", danger: true }) : go());
  async function pickDisk(d) {
    fill(d); open = null;
    const r = await step("Opening the disk", () => ask({ op: "filesystems" }));
    if (!r) { drop(d); return; }
    fsList = r.filesystems || [];
    if (!fsList.length) { drop(d); why = "No filesystem this machine can read is on this disk."; return; }
    if (fs && fsList.some((f) => f.fs === fs)) { if (!(await list(dir)) && dir !== "/") list("/"); }   // the folder it was left in may be gone
    else pickFs(fsList[0].fs);
  }
  const whose = untrack(() => (target.image ? `image ${target.image}` : `${labPath} ${target.node}`));
  function fill(d) { const k = kept.get(`${whose} ${d}`); disk = d; fsList = k?.fsList ?? null; fs = k?.fs ?? ""; dir = k?.dir ?? "/"; entries = k?.entries ?? []; }
  function drop(d) { kept.delete(whose); kept.delete(`${whose} ${d}`); fs = ""; entries = []; }
  function pickFs(f) { fs = f; entries = []; list("/"); }
  async function list(path, typing = false) {        // typing: after a save, what is typed on meanwhile stays open
    const r = await step("Reading the folder", () => ask({ op: "ls", fs, path }));
    if (r) { dir = r.path; entries = rows(dir, r.entries); if (!(typing && dirty())) open = null; kept.set(`${whose} ${disk}`, { fsList, fs, dir, entries }); }
    return !!r;
  }
  async function openFile(e) {
    if (e.size > EDIT_MAX) { err = `${e.name} is ${fmtBytes(e.size)}: files up to ${fmtBytes(EDIT_MAX)} are opened here.`; return; }
    const r = await step("Reading the file", () => ask({ op: "read", fs, path: e.path }));
    if (!r) return;
    const got = decodeText(r.data);
    open = { path: r.path, ...got }; text = got.text ?? "";
  }
  async function saveFile() {
    const sent = text;
    const r = await step("Writing the file", () => ask({ op: "write", fs, path: open.path, data: encodeText(sent, open.bom, open.crlf) }));
    if (!r) return;
    open = { ...open, text: sent, size: r.size };
    if (text === sent) list(dir, true);                            // typed on meanwhile: the file stays open, that part unsaved (Duet C-302)
  }
  function removeFile(e) {
    confirm(`Delete ${e.path} from the disk?`, async () => {
      const r = await step("Deleting the file", () => ask({ op: "remove", fs, path: e.path }));
      if (r) list(dir);
    }, () => {}, { ok: "Delete", danger: true });
  }
  async function upload(ev) {
    const f = ev.currentTarget.files?.[0];
    ev.currentTarget.value = "";
    if (!f) return;
    if (!nameOk(f.name)) { err = "That file name cannot be used inside the disk."; return; }
    if (f.size > EDIT_MAX) { err = `Files up to ${fmtBytes(EDIT_MAX)} are added here.`; return; }
    const data = bytesToB64(new Uint8Array(await f.arrayBuffer()));
    const put = async () => { const r = await step("Adding the file", () => ask({ op: "write", fs, path: joinPath(dir, f.name), data })); if (r) list(dir); };
    // a file of that name is there: replaced only when the user says so (Codex part 3, C10)
    if (entries.some((e) => e.name === f.name)) confirm(`Replace ${joinPath(dir, f.name)} on the disk?`, put, () => {}, { ok: "Replace", danger: true });
    else put();
  }
  async function create() {
    if (!nameOk(newName)) { err = "A file name: no slash, quote or backslash."; return; }
    const path = joinPath(dir, newName);
    const r = await step("Adding the file", () => ask({ op: "write", fs, path, data: "", new: true }));   // never over one that is there
    if (r) { newName = null; await list(dir); open = { path, binary: false, text: "", size: 0 }; text = ""; }
  }
  function download() {
    const url = URL.createObjectURL(new Blob([open.binary ? open.bytes : b64ToBytes(encodeText(open.text, open.bom, open.crlf))]));
    const a = Object.assign(document.createElement("a"), { href: url, download: open.path.split("/").pop() });
    a.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  start();
</script>

<div class="files" data-diskfiles>
  {#if readOnly}<p class="muted" data-readonly>{readOnly}</p>{/if}
  {#if why}<p class="muted" data-why>{why}</p>{/if}
  {#if disks?.length > 1 || fsList?.length > 1}
    <div class="pick">
      {#if disks?.length > 1}<label class="ds-field"><span>Disk</span><select class="ds-input" value={disk} disabled={!!busy} onchange={(e) => { const v = e.currentTarget.value, el = e.currentTarget; leave(() => pickDisk(v), () => (el.value = disk)); }}>
        {#each disks as d, i}<option value={d}>Disk {i + 1}</option>{/each}</select></label>{/if}
      {#if fsList?.length > 1}<label class="ds-field"><span>Part of the disk</span><select class="ds-input" value={fs} disabled={!!busy} onchange={(e) => { const v = e.currentTarget.value, el = e.currentTarget; leave(() => pickFs(v), () => (el.value = fs)); }}>
        {#each fsList as f}<option value={f.fs}>{fsWord(f, fsList)}</option>{/each}</select></label>{/if}
    </div>
  {/if}
  {#if fs}
    <nav class="crumbs" aria-label="Folder">{#each crumbs(open ? parentOf(open.path) : dir) as c, i}{#if i > 1}<span class="sep">/</span>{/if}<button type="button" class="ds-btn quiet s" disabled={!!busy} onclick={() => leave(() => list(c.path))}>{c.name}</button>{/each}
      {#if open}<span class="sep">/</span><b>{open.path.split("/").pop()}</b>{/if}</nav>
    {#if open}
      {#if open.binary}<p class="muted">Not a text file ({fmtBytes(open.size)}).</p>
      {:else}<textarea class="ds-input edit" data-text bind:value={text} spellcheck="false" readonly={!!readOnly} aria-label="File content"></textarea>{/if}
      <div class="row">
        <button type="button" class="ds-btn" disabled={!!busy} onclick={() => (dirty() ? confirm("Discard the changes to this file?", () => (open = null), () => {}, { ok: "Discard", danger: true }) : (open = null))}>Back to the folder</button>
        <span class="sp"></span>
        {#if open.binary || !dirty()}<button type="button" class="ds-btn" onclick={download}><DownloadIcon size={16} />Download</button>{/if}
        {#if !readOnly && !open.binary}<button type="button" class="ds-btn primary" data-save disabled={!!busy || !dirty()} onclick={saveFile}>Save</button>{/if}
      </div>
    {:else}
      <ul class="list">
        {#each entries as e (e.name)}
          <li data-entry={e.name}>
            {#if e.kind === "dir"}<button type="button" class="ent" disabled={!!busy} onclick={() => list(e.path)}><FolderIcon size={16} /><span>{e.name}</span></button>
            {:else if e.kind === "file"}<button type="button" class="ent" disabled={!!busy} onclick={() => openFile(e)}><FileIcon size={16} /><span>{e.name}</span><small>{fmtBytes(e.size)}</small></button>
            {:else}<span class="ent ro">{#if e.kind === "link"}<LinkIcon size={16} />{/if}<span>{e.name}</span>{#if e.target}<Arrow size={16} /><span>{e.target}</span>{/if}</span>{/if}
            {#if !readOnly && e.kind === "file"}<button type="button" class="ds-btn quiet s" title="Delete" aria-label={`Delete ${e.name}`} disabled={!!busy} onclick={() => removeFile(e)}><TrashIcon size={16} /></button>{/if}
          </li>
        {:else}{#if busy}<li class="wait"><Wait rows={6} /></li>{:else}<li class="muted">This folder is empty.</li>{/if}{/each}
      </ul>
      {#if !readOnly}
        <div class="row">
          {#if newName !== null}<input class="ds-input" data-newname bind:value={newName} placeholder="File name" aria-label="New file name" onkeydown={(e) => { if (e.key === "Enter") create(); }} />
            <button type="button" class="ds-btn" onclick={() => (newName = null)}>Cancel</button><button type="button" class="ds-btn primary" disabled={!!busy} onclick={create}>Add</button>
          {:else}<button type="button" class="ds-btn" disabled={!!busy} onclick={() => (newName = "")}><PlusIcon size={16} />New file</button>
            <label class="ds-btn up"><UploadIcon size={16} />Upload a file<input type="file" onchange={upload} disabled={!!busy} /></label>{/if}
        </div>
      {/if}
    {/if}
  {/if}
  {#if busy && !fs}<Wait rows={6} />{/if}
  <span class="sr" aria-live="polite" data-busy={busy || undefined}>{busy}</span>
  {#if err}<Message tone="bad">{err}</Message>{/if}
</div>

<style>
  .files { display: flex; flex-direction: column; gap: var(--sp-3); min-height: 260px; }
  .pick { display: flex; gap: var(--sp-3); }
  .crumbs { display: flex; flex-wrap: wrap; align-items: center; gap: 2px; font-size: var(--fs-sm); }
  .sep { color: var(--muted); }
  .list { list-style: none; margin: 0; padding: 0; max-height: 46vh; overflow: auto; border: 1px solid var(--border); border-radius: var(--r-ctl); }
  .list li { display: flex; align-items: center; gap: var(--sp-2); padding: 0 var(--sp-2); border-bottom: 1px solid var(--border); min-height: 34px; }
  .list .wait { display: block; padding: var(--sp-3); } .list .muted { padding: 0 var(--sp-3); }
  .list li:last-child { border-bottom: 0; }
  .ent { flex: 1; display: flex; align-items: center; gap: var(--sp-2); background: none; border: 0; padding: 6px 0; color: var(--text); font: inherit; text-align: left; cursor: pointer; min-width: 0; }
  .ent span { min-width: 0; overflow-wrap: anywhere; } .ent :global(svg), .ent small { flex: none; }
  .ent small { margin-left: auto; color: var(--muted); font-size: var(--fs-xs); }
  .ent.ro { cursor: default; color: var(--muted); }
  .edit { min-height: 280px; max-height: 50vh; font: var(--fs-sm)/1.45 var(--font-mono, monospace); resize: vertical; }
  .row { display: flex; align-items: center; gap: var(--sp-2); } .row input { flex: 1; }
  .sp { flex: 1; } .sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); }
  .up { position: relative; overflow: hidden; } .up input { position: absolute; inset: 0; opacity: 0; cursor: pointer; }
  .muted { color: var(--muted); font-size: var(--fs-sm); margin: 0; }
</style>
