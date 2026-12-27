<script>
  // Lab details, "Who can use this lab" (F32, rights per lab): the lab's own list of accounts and what each may do in it. A lab
  // with no list is used as each role and folder lock allow. Opens filled from GET /lab/rights; Save sends the whole list.
  import Message from "./ds/Message.svelte";
  import Select from "./ds/Select.svelte";
  import { get, post } from "./lib/api.js";
  import { i_x as XIcon } from "./lib/lucide.js";

  const WORD = { none: "No access", view: "Look", run: "Run", edit: "Change", admin: "Admin" };
  const SAID = { view: "You can look at this lab.", run: "You can run this lab and use its consoles, not change it.", edit: "You can change this lab.", admin: "You choose who uses this lab." };
  const pick = (levels) => levels.map((v) => ({ value: v, label: WORD[v] }));

  let choosing = $state(false);                               // the list is made at Save: opening it closed the lab to everyone (C-19)
  let r = $state(null), err = $state(""), busy = $state(false), adding = $state("");
  let everyone = $state("none"), users = $state([]);           // [{name, level}]: shown in the order they were added
  const take = (x) => { r = x; choosing = false; everyone = x.everyone || "none"; users = Object.entries(x.users || {}).map(([name, level]) => ({ name, level })); was = mark(); };
  let was = "";
  get("/lab/rights").then(take).catch((e) => (err = e.message));

  const others = $derived((r?.accounts || []).filter((a) => a !== r?.owner && !users.some((u) => u.name === a)));
  $effect(() => { if (!others.includes(adding)) adding = others[0] || ""; });

  // changed and not saved: the popup asks before it closes, and its own Save takes the list along
  const mark = () => JSON.stringify([everyone, users.map((u) => [u.name, u.level]).sort()]);
  export const dirty = () => !!r?.manage && (r.listed ? mark() !== was : choosing);       // a new list is a change as it is shown
  export async function save(clear = false) {
    busy = true; err = "";
    try { take(await post("/lab/rights", clear ? { clear: true } : { everyone, users: Object.fromEntries(users.map((u) => [u.name, u.level])) })); }
    catch (e) { err = e.message; }
    busy = false;
    return !err;
  }
</script>

<section class="rights" data-labrights>
  <h4>Who can use this lab</h4>
  {#if !r}{#if !err}<p class="muted">Reading the list</p>{/if}
  {:else if !r.manage}
    <p class="muted" data-rights-said>{r.listed ? SAID[r.level] || "You use this lab as your role allows." : "Everyone who can open this folder uses this lab as their role allows."}</p>
  {:else if !r.listed && !choosing}
    <p class="muted">Everyone who can open this folder uses this lab as their role allows.</p>
    <div><button type="button" class="ds-btn" data-rights-start onclick={() => (choosing = true)}>Choose who can use it</button></div>
  {:else}
    <p class="muted">{r.owner ? `Owner: ${r.owner}. ` : ""}Administrators can always use it.{r.listed ? "" : " Nothing changes until you save."}</p>
    <div class="row"><span class="who">Everyone else</span><Select label="Everyone else" bind:value={everyone} options={pick(["none", "view", "run", "edit"])} /></div>
    {#each users as u (u.name)}
      <div class="row" data-rights-user={u.name}><span class="who">{u.name}</span>
        <Select label={`What ${u.name} can do`} bind:value={u.level} options={pick(["none", "view", "run", "edit", "admin"])} />
        <button type="button" class="ds-btn quiet s" title={`Take ${u.name} off the list`} aria-label={`Take ${u.name} off the list`} onclick={() => (users = users.filter((x) => x !== u))}><XIcon size={16} /></button></div>
    {/each}
    {#if others.length}
      <div class="row"><Select label="Account to add" bind:value={adding} options={others.map((a) => ({ value: a, label: a }))} />
        <button type="button" class="ds-btn s" data-rights-add onclick={() => (users = [...users, { name: adding, level: "run" }])}>Add</button></div>
    {/if}
    <div class="row end"><button type="button" class="ds-btn quiet" data-rights-clear disabled={busy} onclick={() => (r.listed ? save(true) : take(r))}>{r.listed ? "Remove the list" : "Cancel"}</button>
      <button type="button" class="ds-btn primary" data-rights-save disabled={busy} onclick={() => save()}>{busy ? "Saving" : "Save who can use it"}</button></div>
  {/if}
  {#if err}<Message tone="bad">{err}</Message>{/if}
</section>

<style>
  .rights { display: flex; flex-direction: column; gap: var(--sp-2); border-top: 1px solid var(--border); padding-top: var(--sp-3); }
  h4 { margin: 0; font-size: var(--fs-md); }
  .muted { margin: 0; color: var(--muted); font-size: var(--fs-sm); }
  .row { display: flex; align-items: center; gap: var(--sp-2); }
  .row.end { justify-content: flex-end; }
  .who { min-width: 140px; overflow-wrap: anywhere; }
</style>
