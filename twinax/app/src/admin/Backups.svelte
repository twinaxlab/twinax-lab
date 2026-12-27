<script>
  // Backups: one file with every lab, the accounts and the platform's own data (images if asked); a daily one; a restore;
  // and dated copies on another machine over SSH.
  import { onMount } from "svelte";
  import { get, post } from "../lib/api.js";
  import { copyText, SELECTED } from "../lib/copy.js";
  import { count } from "../lib/format.js";
  import { backupWhy, backupWords, jobWords, dayTime } from "../lib/admin.js";
  import { lget, peek } from "../panels/kit.js";
  import Field from "../ds/Field.svelte";
  import Message from "../ds/Message.svelte";
  import Wait from "../ds/Wait.svelte";

  let { confirm = () => {} } = $props();
  const valid = (v) => v && typeof v === "object" && !Array.isArray(v) && Array.isArray(v.backups) && v.backups.every((b) => b && typeof b.name === "string" && Number.isFinite(new Date(b.created * 1000).getTime())) && new Set(v.backups.map((b) => b.name)).size === v.backups.length && v.schedule && typeof v.schedule === "object" && !Array.isArray(v.schedule);
  const cached = peek(null, "/manage/backups");
  let d = $state(valid(cached) ? cached : null), msg = $state(null), busy = $state(""), images = $state(false), sched = $state({ daily_at: "", keep: 7, images: false, ...(valid(cached) ? cached.schedule : {}) }), loadError = $state(""), loading = false;
  let schedDirty = $state(false), runs = $state(null);
  async function load() {
    if (loading) return;
    loading = true; loadError = "";
    try {
      const next = await lget(null, "/manage/backups");
      if (!valid(next)) throw new Error("The server's list of backups could not be read.");
      if (d && msg && !msg.bad && (next.job || next.message !== d.message)) msg = null;      // one message at a time: the newest
      d = next;
      if (!schedDirty) sched = { ...d.schedule };       // a time or number typed and not yet saved is not put back every 3 s
    } catch (e) { loadError = e?.message || "The backups could not be read."; }
    finally { loading = false; }
    lget(null, "/status").then((s) => (runs = (s.running || []).length)).catch(() => {});
  }
  let off = $state(null), form = $state({ target: "", keep: 14, images: false, daily_at: "" }), formDirty = $state(false), offMsg = $state(null);
  async function loadOff() {
    try {
      const o = await get("/manage/offsite");
      if (!o || typeof o !== "object" || typeof o.public_key !== "string") return;
      off = o;
      if (!formDirty) form = { target: o.target || "", keep: o.keep || 14, images: !!o.images, daily_at: o.daily_at || "" };
    } catch (e) { /* the list above already shows load errors */ }
  }
  const touch = () => { formDirty = true; };
  const copied = async (e, text, ok) => { offMsg = (await copyText(text, e.currentTarget.previousElementSibling)) ? { text: ok } : { bad: true, text: SELECTED }; };
  const saveOff = async () => { await post("/manage/offsite/save", form); formDirty = false; await loadOff(); };
  onMount(() => { load(); loadOff(); const t = setInterval(() => { load(); loadOff(); }, 3000); return () => clearInterval(t); });
  // what: the button that was pressed, busy from the click until the server's own answer is on the page
  const act = async (what, fn, ok) => { busy = what; try { await fn(); msg = ok ? { text: ok } : null; await load(); } catch (e) { msg = { bad: true, text: e.message }; } busy = ""; };
  const offAct = async (what, fn) => { busy = what; offMsg = null; try { const text = await fn(); if (typeof text === "string") offMsg = { text }; } catch (e) { offMsg = { bad: true, text: e.message }; } busy = ""; };
  const size = (b) => (b > 1073741824 ? `${(b / 1073741824).toFixed(1)} GB` : b > 1048576 ? `${(b / 1048576).toFixed(1)} MB` : `${Math.ceil(b / 1024)} KB`);
  const aside = $derived(d?.aside_bytes < 1048576 ? "less than 1 MB" : size(d?.aside_bytes));
  const last = $derived(d?.message ? backupWords(d.message) : null);
  const why = (b) => [backupWhy(b.reason), b.images ? "with images" : ""].filter(Boolean).join(", ").replace(/^./, (c) => c.toUpperCase());   // "Daily, with images"
  const stopFirst = $derived(runs ? `Stop the ${runs === 1 ? "running device" : count(runs, "running device")} first.` : "");
  const restore = (b) => confirm(`Restore the backup of ${dayTime(b.created)}? Every lab goes back to that moment. The accounts in it come back, and one made since may be gone. Today's state is saved first.`, () => act(`restore ${b.name}`, () => post("/manage/backups/restore", { name: b.name })), null, { ok: "Restore", danger: true });
  // with the target saved here, else an example (final audit)
  const STEPS = $derived(`# stop every device first
systemctl stop twinax
S=${off?.target || "user@host:/backups/twinax"}/<snapshot>
rsync -a --delete "$S/labs/" /var/lib/twinax/labs/
rsync -a "$S/data/" /var/lib/twinax/data/
# only when the copy holds images:
rsync -a "$S/images/" /var/lib/twinax/images/
rsync -a "$S/oci/" /var/lib/twinax/data/engine/oci/
# only when the copy has an addons folder:
rsync -a "$S/addons/" /var/lib/twinax/images/
systemctl start twinax`);
</script>

<div class="ad">
  <div class="ad-head"><h3>Backups</h3>{#if d}<p>{d.free_gb} GB free on this server</p>{/if}</div>
  {#if loadError}<Message tone="bad">{loadError} <button class="ds-btn s" onclick={load}>Try again</button></Message>
  {:else if !d}<Wait rows={5} />{/if}
  {#if d}
    <section>
      <p class="ad-note">The devices' disks are not in a backup. A lab folder kept on another disk is only a pointer in it.</p>
      <div class="ad-row">
        <button class="ds-btn primary" data-backup-now disabled={!!d.job || !!busy} onclick={() => act("backup", () => post("/manage/backups/create", { images }))}>{busy === "backup" || d.job === "backup" ? "Backing up" : "Back up now"}</button>
        <button type="button" class="ds-switch" role="switch" aria-checked={images} onclick={() => (images = !images)}><span class="track"></span>Include images</button>
        {#if d.job}<span class="ds-chip info" role="status">{jobWords(d.job)}</span>{/if}
      </div>
      {#if msg}<Message tone={msg.bad ? "bad" : "ok"}>{msg.text}</Message>
      {:else if !d.job && last}<Message tone={d.ok === false ? "bad" : "ok"} details={last.notes.join("\n")}>{last.text}</Message>{/if}
      {#if d.backups.length}
        {#if stopFirst}<p class="ad-note">A restore needs every device stopped. {stopFirst}</p>{/if}<!-- above the list: forty backups push it off screen -->
        <table class="ds-table"><thead><tr><th>Taken</th><th>Why</th><th class="num">Labs</th><th class="num">Size</th><td></td></tr></thead><tbody>
          {#each d.backups as b (b.name)}
            <tr data-backup={b.name}><td><b>{dayTime(b.created)}</b></td><td class="muted">{why(b)}</td><td class="num">{b.labs ?? "–"}</td><td class="num">{size(b.bytes)}</td>
              <td class="acts"><button class="ds-btn s" disabled={!!stopFirst || !!d.job || !!busy} title={stopFirst || undefined} onclick={() => restore(b)}>{busy === `restore ${b.name}` ? "Restoring" : "Restore"}</button>
                <a class="ds-btn s" href="/api/twinax/manage/backups/download?name={encodeURIComponent(b.name)}">Download</a>
                <button class="ds-btn s danger" disabled={!!d.job || !!busy} onclick={() => confirm(`Delete the backup of ${dayTime(b.created)}?`, () => act("delete", () => post("/manage/backups/delete", { name: b.name }), "Backup deleted."))}>Delete</button></td></tr>
          {/each}
        </tbody></table>
      {:else}<p class="ad-note">No backup yet.</p>{/if}
      {#if d.aside_bytes > 0}
        <div class="ad-row aside"><p class="ad-note">What the move from the old server set aside: {aside}, in every backup until you delete it.</p>
          <button class="ds-btn s danger" aria-label="Delete what the move set aside" disabled={!!d.job || !!busy} onclick={() => confirm(`Delete what the move from the old server set aside (${aside})? Once the old disk is gone, only earlier backups still hold it.`, () => act("aside", () => post("/manage/backups/delete-aside")), null, { ok: "Delete", danger: true })}>Delete</button></div>
      {/if}
    </section>

    <section class="ad-sec">
      <h3>Every day</h3>
      <button type="button" class="ds-switch" role="switch" data-daily aria-checked={!!sched.daily_at} onclick={() => { sched.daily_at = sched.daily_at ? "" : "02:00"; schedDirty = true; }}><span class="track"></span>Back up every day</button>
      {#if sched.daily_at || schedDirty}
        <div class="ad-line narrow">
          {#if sched.daily_at}
            <Field label="Server time" id="bk-at"><input type="time" bind:value={sched.daily_at} oninput={() => (schedDirty = true)} id="bk-at" class="ds-input" /></Field>
            <Field label="Keep the last" id="bk-keep"><input type="number" min="1" max="60" bind:value={sched.keep} oninput={() => (schedDirty = true)} id="bk-keep" class="ds-input" /></Field>
          {/if}
          <button class="ds-btn" disabled={!schedDirty || !!busy} onclick={() => act("schedule", async () => { await post("/manage/backups/schedule", sched); schedDirty = false; }, sched.daily_at ? `A backup every day at ${sched.daily_at} server time. The last ${count(sched.keep, "backup")} ${sched.keep === 1 ? "is" : "are"} kept.` : "No daily backup any more.")}>Save</button>
        </div>
      {/if}
    </section>

    <section class="ad-sec">
      <h3>Copies on another machine (SSH)</h3>
      <p class="ad-note">The devices' disks are not in the copies, so a dead server disk loses them. A lab folder kept on another disk is only a pointer in them.</p>
      <div class="ad-line narrow">
        <Field label="Copy to" id="of-to"><input id="of-to" class="ds-input" placeholder="user@host:/backups/twinax" bind:value={form.target} oninput={touch} spellcheck="false" /></Field>
        <Field label="Every day at (server time)" id="of-at"><input id="of-at" class="ds-input" type="time" bind:value={form.daily_at} oninput={touch} /></Field>
        <Field label="Keep the last" id="of-keep"><input id="of-keep" class="ds-input" type="number" min="1" max="365" bind:value={form.keep} oninput={touch} /></Field>
      </div>
      <div><button type="button" class="ds-switch" role="switch" aria-checked={form.images} onclick={() => { form.images = !form.images; touch(); }}><span class="track"></span>Include images</button></div>
      {#if off}
        <div class="key"><p class="ad-note">Add this key to the authorized keys of that account on the other machine.</p>
          {#if off.key_error}<p class="ad-note">{off.key_error}</p>{:else}<div class="ad-row"><code class="mono">{off.public_key}</code><button class="ds-btn s" onclick={(e) => copied(e, off.public_key, "Key copied.")}>Copy</button></div>{/if}</div>
      {/if}
      <div class="ad-row">
        <button class="ds-btn" disabled={!formDirty || !!busy} onclick={() => offAct("save", async () => { await saveOff(); return "Saved."; })}>Save</button>
        <button class="ds-btn" disabled={!form.target || !!busy} onclick={() => offAct("test", async () => (await post("/manage/offsite/test", { target: form.target })).message)}>{busy === "test" ? "Testing" : "Test connection"}</button>
        <button class="ds-btn" title={formDirty ? "Save the changes first" : undefined} disabled={!!off?.job || !off?.target || !!busy || formDirty} onclick={() => offAct("copy", async () => { await post("/manage/offsite/run", {}); await loadOff(); })}>{off?.job || busy === "copy" ? "Copying" : "Copy now"}</button>
      </div>
      {#if offMsg}<Message tone={offMsg.bad ? "bad" : "ok"}>{offMsg.text}</Message>
      {:else if off && !off.job && off.status?.at}<Message tone={off.status.ok ? "ok" : "bad"}>
        {#if off.status.ok}Last copy{off.status.target ? ` to ${off.status.target}` : ""} {dayTime(off.status.at)}: {size(off.status.moved || 0)} sent in {off.status.seconds} s{off.status.pruned ? `, ${off.status.pruned === 1 ? "1 old copy" : `${off.status.pruned} old copies`} removed` : ""}{off.status.vanished ? `. ${count(off.status.vanished, "file")} deleted while copying, left out` : ""}.
        {:else}The copy of {dayTime(off.status.at)} failed: {off.status.error}{off.status.retry_at ? `. It tries again ${dayTime(off.status.retry_at)}` : ""}.{/if}</Message>{/if}
      <details class="ds-details"><summary>Restore an off-server copy by hand</summary>
        <p class="ad-note">As root on this server. {off?.target ? "Put the copy's date in the second line." : "Put the other machine and the copy's date in the second line."}</p>
        <div class="steps"><pre>{STEPS}</pre><button class="ds-btn s" onclick={(e) => copied(e, STEPS, "Commands copied.")}>Copy</button></div></details>
    </section>
  {/if}
</div>

<style>
  section { display: flex; flex-direction: column; gap: var(--sp-3); } .ad section > .ad-note { margin: 0; } .ad-head p { margin: 0; } .aside { justify-content: space-between; }
  .narrow > :global(.ds-field) { flex: 0 1 130px; } .narrow > :global(.ds-field:has([placeholder])) { flex: 1 1 260px; }
  .key { display: flex; flex-direction: column; gap: var(--sp-2); } .key .ad-row { flex-wrap: nowrap; } code { min-width: 0; overflow-wrap: anywhere; font-size: var(--fs-xs); padding: var(--sp-2); border-radius: var(--r-ctl); background: var(--panel-2); }
  .steps { display: flex; align-items: flex-start; gap: var(--sp-2); margin-top: var(--sp-2); } .steps pre { flex: 1; margin: 0; max-height: none; }
</style>
