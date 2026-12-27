<script>
  // Lab > Lab details (brief L6f): author, version, description, the lab's page (rich text) and the script timeout. Opens
  // filled from the lab the app already holds (its `meta`, kept current by set_meta events); Save is one set_meta op (send
  // answers once the server took it), so
  // every open editor sees it and Undo takes it back. A locked lab (or a role that runs labs only) shows it read only.
  import Message from "./ds/Message.svelte";
  import { onDestroy, untrack } from "svelte";
  import { i_letter_b as BoldIcon, i_italic as ItalicIcon, i_heading_3 as HeadIcon, i_list as ListIcon, i_list_ordered as NumIcon,
           i_link_2 as WebIcon, i_code as CodeIcon, i_lock as LockIcon } from "./lib/lucide.js";
  import { detailsForm, detailsChanged } from "./lib/l6f.js";
  import { saveThenClose } from "./lib/waits.js";
  import LabRights from "./LabRights.svelte";

  let { lab, me = "", setFoot = () => {}, editable = true, send = () => {}, onClose = () => {}, setGuard = () => {}, confirm = () => {} } = $props();
  const meta = $derived(lab?.meta || {});
  const locked = $derived(!!meta.locked);
  const canEdit = $derived(editable && !locked);
  // its author is whoever writes the first details: proposed, and saved only with a change (row 45)
  let form = $state(untrack(() => ({ ...detailsForm(lab?.meta), ...(lab?.meta?.author || !canEdit ? {} : { author: me }) })));
  // what the form opened with: only the fields this user changed from it are sent. Compared with the lab's details of
  // now, another person's change made meanwhile read as one of this user's, and Save put the old text back over it
  // (Codex part 3, C20)
  const opened = untrack(() => ({ ...(lab?.meta || {}), author: form.author }));
  let page = $state(null), err = $state("");
  let web = $state(null), kept = null;                    // the web address being added, and the text it goes on

  // the page editor holds HTML; the form keeps what it shows (set once at open: typing never resets the caret)
  $effect(() => { if (page && page.innerHTML !== form.body) untrack(() => (page.innerHTML = form.body)); });
  const changed = () => { try { return detailsChanged(form, opened); } catch (e) { return { bad: true }; } };
  let rights = $state(null);                                   // who may use the lab: its own list below, with its own Save
  const dirty = () => Object.keys(changed()).length > 0 || !!rights?.dirty();

  $effect(() => {
    setGuard(() => (!dirty() ? true : new Promise((done) => confirm("Discard the changes to the lab details?", () => done(true), () => done(false), { ok: "Discard", danger: true }))));
    return () => setGuard(null);
  });

  // a pasted or dropped picture is not kept by the server: it goes at once and is said, never after Save (Duet C-313)
  function typed() {
    const pics = page.querySelectorAll("img, picture, video, svg, canvas");
    if (pics.length) { pics.forEach((p) => p.remove()); err = "Pictures are not kept on this page. On the drawing: Insert, Picture."; }
    form.body = page.innerHTML;
  }
  function tool(cmd, arg = null) {
    if (!canEdit || !page) return;
    page.focus();
    document.execCommand(cmd, false, arg);
    form.body = page.innerHTML;
  }
  // a web address goes on the text selected when its button was pressed (kept: typing the address moves the focus)
  function startWeb() {
    const s = getSelection();
    kept = s && s.rangeCount && page?.contains(s.anchorNode) ? s.getRangeAt(0).cloneRange() : null;
    web = "https://";
  }
  function addWeb() {
    if (!/^(https?:\/\/\S+|mailto:\S+)$/i.test(web || "")) { err = "A web address starts with https://, http:// or mailto:"; return; }
    err = "";
    page.focus();
    if (kept) { const s = getSelection(); s.removeAllRanges(); s.addRange(kept); }
    document.execCommand(kept && !kept.collapsed ? "createLink" : "insertHTML", false,
      kept && !kept.collapsed ? web : `<a href="${web.replace(/"/g, "&quot;")}">${web.replace(/</g, "&lt;")}</a>`);
    form.body = page.innerHTML;
    web = null; kept = null;
  }
  // closes once the server took the change; a refusal keeps the popup, what was typed and the server's words (C2-10).
  // Cancelled meanwhile, its late answer never closes the popup opened after it (C1-N3)
  let saving = $state(false), gone = false;
  setFoot(foot);
  onDestroy(() => { gone = true; setFoot(null); });
  async function save() {
    err = "";
    let attrs;
    try { attrs = detailsChanged(form, opened); } catch (e) { err = e.message; return; }
    if (!lab?.meta?.author && form.author.trim()) attrs = { ...attrs, author: form.author.trim() };
    saving = true;
    if (rights?.dirty() && !(await rights.save())) { saving = false; return; }       // its own message says why
    if (!Object.keys(attrs).length) { saving = false; onClose(); return; }
    err = await saveThenClose(send, { op: "set_meta", attrs }, () => !gone, onClose);
    saving = false;
  }
</script>

{#snippet foot()}<span class="sp"></span>
  <button type="button" class="ds-btn" onclick={onClose}>{canEdit ? "Cancel" : "Close"}</button>
  {#if canEdit}<button type="button" class="ds-btn primary" data-ok disabled={saving} onclick={save}>{saving ? "Saving" : "Save"}</button>{/if}{/snippet}

<div class="details" data-labdetails>
  {#if locked}<p class="lockline"><LockIcon size={16} /> This lab is locked. Unlock it in the Lab menu, Lock lab.</p>{/if}
  <div class="two">
    <label class="ds-field"><span>Author</span><input class="ds-input" data-author bind:value={form.author} disabled={!canEdit} maxlength="200" /></label>
    <label class="ds-field"><span>Version</span><input class="ds-input" data-version bind:value={form.version} disabled={!canEdit} maxlength="64" /></label>
  </div>
  <label class="ds-field"><span>Description</span><textarea data-description bind:value={form.description} disabled={!canEdit} rows="3" maxlength="8000"></textarea></label>
  <div class="ds-field">
    <span id="l6f-page">Lab page</span>
    {#if canEdit}
      <div class="bar" role="toolbar" aria-label="Text style">
        <button type="button" class="ds-btn quiet s" title="Bold" aria-label="Bold" onclick={() => tool("bold")}><BoldIcon size={16} /></button>
        <button type="button" class="ds-btn quiet s" title="Italic" aria-label="Italic" onclick={() => tool("italic")}><ItalicIcon size={16} /></button>
        <button type="button" class="ds-btn quiet s" title="Heading" aria-label="Heading" onclick={() => tool("formatBlock", "h3")}><HeadIcon size={16} /></button>
        <button type="button" class="ds-btn quiet s" title="List" aria-label="List" onclick={() => tool("insertUnorderedList")}><ListIcon size={16} /></button>
        <button type="button" class="ds-btn quiet s" title="Numbered list" aria-label="Numbered list" onclick={() => tool("insertOrderedList")}><NumIcon size={16} /></button>
        <button type="button" class="ds-btn quiet s" title="Web address" aria-label="Web address" onmousedown={(e) => e.preventDefault()} onclick={startWeb}><WebIcon size={16} /></button>
        <button type="button" class="ds-btn quiet s" title="Code" aria-label="Code" onclick={() => tool("formatBlock", "pre")}><CodeIcon size={16} /></button>
      </div>
      {#if web !== null}
        <div class="webrow"><input class="ds-input" data-web aria-label="Web address" bind:value={web} onkeydown={(e) => { if (e.key === "Enter") { e.preventDefault(); addWeb(); } }} />
          <button type="button" class="ds-btn s" onclick={() => (web = null)}>Cancel</button><button type="button" class="ds-btn s primary" onclick={addWeb}>Add</button></div>
      {/if}
    {/if}
    <div class="page" class:ro={!canEdit} bind:this={page} contenteditable={canEdit} role="textbox" aria-multiline="true" aria-labelledby="l6f-page"
         tabindex="0" data-body oninput={typed}></div>
  </div>
  <label class="ds-field narrow"><span>Script timeout (seconds)</span>
    <input class="ds-input" type="number" min="0" max="86400" data-timeout bind:value={form.scripttimeout} disabled={!canEdit} /></label>
  {#if err}<Message tone="bad">{err}</Message>{/if}
  <LabRights bind:this={rights} />
</div>

<style>
  .details { display: flex; flex-direction: column; gap: var(--sp-3); }
  .two { display: grid; grid-template-columns: 1fr 1fr; gap: var(--sp-3); }
  .narrow { max-width: 260px; }
  .bar { display: flex; gap: var(--sp-1); }
  .webrow { display: flex; gap: var(--sp-2); } .webrow input { flex: 1; }
  .page { min-height: 180px; max-height: 40vh; overflow: auto; padding: var(--sp-2) var(--sp-3); border: 1px solid var(--border-control);
    border-radius: var(--r-ctl); background: var(--panel); color: var(--text); font: var(--fs-md) var(--font-ui); line-height: 1.5; }
  .page.ro { background: var(--panel-2); }
  .lockline { display: flex; align-items: center; gap: var(--sp-2); margin: 0; color: var(--muted); font-size: var(--fs-sm); }
  .sp { flex: 1; }
</style>
