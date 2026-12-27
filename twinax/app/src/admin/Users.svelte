<script>
  // People: every account in one table; a click opens its settings beside the list, all of them saved by one Save. Several
  // accounts are changed at once through their ticks (a class of thirty is one change, row 23).
  import { onMount } from "svelte";
  import { post, request } from "../lib/api.js";
  import { count, dayOf, epochOf } from "../lib/format.js";
  import { ROLES, roleName, peopleSift, runningWords, newAccount, ruleOf } from "../lib/admin.js";
  import { ALL, folderName, labTitle } from "../lib/homedata.js";
  import { lget, peek } from "../panels/kit.js";
  import Dialog from "../ds/Dialog.svelte";
  import Empty from "../ds/Empty.svelte";
  import Field from "../ds/Field.svelte";
  import Message from "../ds/Message.svelte";
  import Segmented from "../ds/Segmented.svelte";
  import Select from "../ds/Select.svelte";
  import Wait from "../ds/Wait.svelte";
  import { i_search as Search, i_user_plus as UserPlus, i_x as X } from "../lib/lucide.js";

  let { me = "", confirm = () => {} } = $props();
  const valid = (list) => Array.isArray(list) && list.every((u) => u && typeof u.user === "string" && u.rule && typeof u.rule === "object") && new Set(list.map((u) => u.user)).size === list.length;
  const cached = peek(null, "/manage/users");
  let users = $state(valid(cached) ? cached : null), lost = $state(""), msg = $state(null), q = $state("");
  let tree = $state(peek(null, ALL)?.tree || []);

  async function load() {
    try {
      const list = await lget(null, "/manage/users");
      if (!valid(list)) throw new Error("The server's list of accounts could not be read.");
      users = list; lost = ""; picked = picked.filter((n) => list.some((u) => u.user === n));
    } catch (e) { lost = e.message; }
  }
  onMount(() => { load(); lget(null, ALL).then((a) => (tree = a.tree || [])).catch(() => {}); });

  // ---- one account, beside the list. f: what is typed; was: the same as the server has it, to tell the two apart
  let ed = $state(null), err = $state(""), busy = $state(false);
  const fields = (u) => ({ role: u.rule.role || "admin", folder_lock: !!u.rule.folder_lock, home: u.rule.home || (u.folder && u.folder !== "/" ? u.folder : ""), ram_mb: u.rule.ram_mb || "", cpus: u.rule.cpus || "", valid_to: dayOf(u.rule.valid_to), with: u.shares_with || "" });
  const changed = () => ed && (ed.pw || JSON.stringify(ed.f) !== ed.was);
  const ask = (then) => !busy && (changed() ? confirm(`Discard the changes to ${ed.user || "the new account"}?`, then, null, { ok: "Discard", danger: true }) : then());
  const show = (u) => ask(() => { const f = fields(u); err = ""; ed = { user: u.user, f, was: JSON.stringify(f), pw: "", own: true }; });
  const create = () => ask(() => { const f = { role: "user", folder_lock: true, home: "", ram_mb: "", cpus: "", valid_to: "", with: "" }; err = ""; ed = { user: "", fresh: { username: "", name: "", email: "" }, f, was: JSON.stringify(f), pw: "", own: false }; });
  const close = () => ask(() => (ed = null));
  // a new user keeps to a folder of their name until somebody chooses otherwise (row 86)
  const ownHome = $derived.by(() => { const n = ed?.fresh ? ed.fresh.username.trim() : ed?.user; return n ? `/${n.replace(/[^A-Za-z0-9_ .-]+/g, "_").slice(0, 60)}` : ""; });      // a folder's name takes less than a user's: no "@" (Duet C-304)
  const home = $derived(ed ? ed.f.home || ownHome : "");
  const places = $derived([...new Set([home, ...tree].filter(Boolean))].sort().map((p) => ({ value: p, label: tree.includes(p) ? folderName(p) : `${folderName(p)} (new folder)` })));
  function setRole(r) { ed.f.role = r; if (!ed.own) ed.f.folder_lock = r === "user"; }

  async function save() {
    if (busy) return;
    busy = true; err = "";
    const f = { ...ed.f, home: ed.f.folder_lock ? home : "" }, isNew = !!ed.fresh;
    try {
      if (isNew) {
        await request("/api/users", { method: "POST", body: JSON.stringify(newAccount({ ...ed.fresh, password: ed.pw, role: f.role })) });
        ed = { ...ed, user: ed.fresh.username.trim(), f, fresh: null, pw: "", own: true };       // it exists now: what follows is an edit of it, a failure too
      } else if (ed.pw) {
        await request(`/api/users/${encodeURIComponent(ed.user)}`, { method: "PUT", body: JSON.stringify({ password: ed.pw }) });
        ed.pw = "";
      }
      const u = users.find((x) => x.user === ed.user);
      await post("/manage/users", ruleOf(u || { user: ed.user, rule: {} }, { role: f.role, folder_lock: f.folder_lock, home: f.home, ram_mb: f.ram_mb, cpus: f.cpus, valid_to: epochOf(f.valid_to) }));
      if (f.home && !tree.includes(f.home)) { await post("/labs/folder", { path: f.home }); tree = [...tree, f.home]; }   // after the limits: never an account without them
      if (f.with !== (u?.shares_with || "")) await post("/manage/share", { user: ed.user, with: f.with });
      msg = { tone: "ok", text: isNew ? `${ed.user} is created.` : `${ed.user} is saved.` }; ed = null;
    } catch (e) { err = isNew && !ed.fresh ? `The account is created, but its settings are not saved yet: ${e.message}` : e.message; }
    busy = false;
    load();
  }

  // ---- several accounts at once
  let picked = $state([]), bulk = $state(null);
  const shown = $derived(users ? peopleSift(users, q) : []);
  const tick = (n) => (picked = picked.includes(n) ? picked.filter((x) => x !== n) : [...picked, n]);
  const allTicked = $derived(shown.length > 0 && shown.every((u) => picked.includes(u.user)));
  const them = (names) => (names.length === 1 ? names[0] : count(names.length, "account"));
  async function each(names, fn, done) {
    if (busy) return;
    busy = true;
    const bad = [];
    for (const n of names) try { await fn(users.find((u) => u.user === n)); } catch (e) { bad.push(`${n}: ${e.message}`); }
    busy = false; bulk = null;
    const ok = names.length - bad.length;
    msg = { tone: bad.length ? (ok ? "warn" : "bad") : "ok", text: [ok ? `${names.length === 1 ? names[0] : count(ok, "account")} ${done}` : "", ...bad].filter(Boolean).join(" ") };
    load();
  }
  const BULK = {
    role: { title: "Role", ok: "Set role", go: (v) => each(picked, (u) => post("/manage/users", ruleOf(u, { role: v })), `now: ${roleName(v)}.`) },
    ends: { title: "Account ends", ok: "Set end date", go: (v) => each(picked, (u) => post("/manage/users", ruleOf(u, { valid_to: epochOf(v) })), v ? "got the new end date." : "no longer ends.") },
    password: { title: "Reset password", ok: "Reset password", go: (v) => each(picked, (u) => request(`/api/users/${encodeURIComponent(u.user)}`, { method: "PUT", body: JSON.stringify({ password: v }) }), "got the new password.") },
  };
  const remove = (names) => confirm(`Delete ${names.length === 1 ? `the account ${names[0]}` : `these ${count(names.length, "account")}`}? ${names.length === 1 ? "Its" : `${names.join(", ")}: their`} role and API tokens go too. The labs stay.`, () => each(names, (u) => post("/manage/users/delete", { user: u.user }), "deleted.").then(() => { if (ed && names.includes(ed.user)) ed = null; }), null, { ok: names.length === 1 ? "Delete account" : "Delete accounts", danger: true });
  const day = (t) => (t ? new Date(t * 1000).toLocaleDateString([], { day: "numeric", month: "short", year: "numeric" }) : "Never");
</script>

<div class="people" class:open={!!ed}>
  <div class="list">
    <div class="bar">
      <label class="ds-find"><Search size={16} /><input type="search" bind:value={q} placeholder="Find a person" aria-label="Find a person by name or role" /></label>
      {#if picked.length}
        <span class="sel" data-people-picked>{picked.length} selected</span>
        <button class="ds-btn" onclick={() => (bulk = { kind: "role", v: "user" })}>Role</button>
        <button class="ds-btn" onclick={() => (bulk = { kind: "ends", v: "" })}>Account ends</button>
        <button class="ds-btn" onclick={() => (bulk = { kind: "password", v: "" })}>Reset password</button>
        <button class="ds-btn danger" disabled={busy} onclick={() => remove([...picked])}>Delete</button>
      {/if}
      <button class="ds-btn primary add" data-new-account onclick={create}><UserPlus size={16} />New account</button>
    </div>
    {#if msg}<Message tone={msg.tone}>{msg.text}</Message>{/if}
    {#if lost}<Message tone="bad">{lost} <button class="ds-btn s" onclick={load}>Try again</button></Message>{/if}
    {#if !users}{#if !lost}<Wait rows={6} />{/if}
    {:else if !shown.length}<Empty text="No account matches “{q.trim()}”." action="Show everybody" onaction={() => (q = "")} />
    {:else}
      <div class="wide"><table class="ds-table">
        <thead><tr><th class="ck"><input type="checkbox" aria-label="Select everybody shown" checked={allTicked} onchange={() => (picked = allTicked ? [] : shown.map((u) => u.user))} /></th><th>Name</th><th>Role</th><th>Account ends</th><th>Running</th><th>Works with</th></tr></thead>
        <tbody>{#each shown as u (u.user)}
          <tr class:on={ed?.user === u.user} data-person={u.user} onclick={(e) => { if (!e.target.closest("input")) show(u); }}>
            <td class="ck"><input type="checkbox" aria-label="Select {u.user}" checked={picked.includes(u.user)} onchange={() => tick(u.user)} /></td>
            <!-- one line per account, so a class fits a screen: the full name only when it says more than the user name -->
            <td><button class="ds-name" aria-expanded={ed?.user === u.user}>{u.user}</button>{#if u.name && u.name !== u.user}<span class="muted also">{u.name}</span>{/if}{#if u.user === me}<span class="muted also">you</span>{/if}</td>
            <td>{roleName(u.rule.role || "admin")}{#if u.rule.folder_lock && (u.rule.role || "admin") !== "admin"}<span class="muted also">{u.rule.home ? `Only ${folderName(u.rule.home)}` : "Only Shared"}</span>{/if}</td>
            <td class:muted={!u.rule.valid_to}>{day(u.rule.valid_to)}</td>
            <td class:muted={!u.running_nodes}>{runningWords(u)}{#if u.joined}<span class="sub">In {u.joined.owner}'s copy of {labTitle(u.joined.lab)}</span>{/if}</td>
            <td class:muted={!u.shares_with}>{u.shares_with ? `With ${u.shares_with}` : "Their own labs"}</td>
          </tr>
        {/each}</tbody>
      </table></div>
    {/if}
  </div>

  {#if ed}
    <aside aria-label={ed.user || "New account"} data-person-form>
      <header><h2>{ed.user || "New account"}</h2><button class="ds-btn s quiet icon" aria-label="Close" title="Close" onclick={close}><X size={16} /></button></header>
      <form id="person" onsubmit={(e) => { e.preventDefault(); save(); }}>
        {#if ed.fresh}
          <Field label="User name" id="p-user"><!-- svelte-ignore a11y_autofocus --><input id="p-user" class="ds-input" autofocus bind:value={ed.fresh.username} autocomplete="off" spellcheck="false" /></Field>
          <Field label="Password" id="p-pw" hint="At least 8 characters."><input id="p-pw" class="ds-input" type="password" bind:value={ed.pw} autocomplete="new-password" /></Field>
          <Field label="Full name" id="p-name"><input id="p-name" class="ds-input" bind:value={ed.fresh.name} placeholder="Optional" autocomplete="off" /></Field>
          <Field label="E-mail" id="p-mail"><input id="p-mail" class="ds-input" type="email" bind:value={ed.fresh.email} placeholder="Optional" autocomplete="off" /></Field>
        {/if}
        <Field label="Role" hint={ROLES.find(([id]) => id === ed.f.role)?.[2]}><Segmented label="Role" attr="data-role" value={ed.f.role} options={ROLES.map(([value, label]) => ({ value, label }))} onchange={setRole} /></Field>
        {#if ed.f.role !== "admin"}<div class="lock">
          <button type="button" class="ds-switch" role="switch" data-own-folder aria-checked={ed.f.folder_lock} onclick={() => { ed.own = true; ed.f.folder_lock = !ed.f.folder_lock; }}><span class="track"></span>Own folder only</button>
          {#if ed.f.folder_lock}{#if home}<Select label="Their folder" options={places} value={home} onchange={(e) => (ed.f.home = e.currentTarget.value)} />{/if}<span class="quiet">{home ? "They see the folder Shared too." : "A folder of their name, and Shared."}</span>
          {:else}<span class="quiet">Sees every folder.</span>{/if}
        </div>{/if}
        <Field label="Works with" id="p-with" hint={ed.f.with ? `Every lab ${ed.user || "they"} open${ed.user ? "s" : ""} is the copy ${ed.f.with} runs.` : ""}>
          <Select id="p-with" bind:value={ed.f.with} options={[{ value: "", label: "Their own labs" }, ...(users || []).filter((x) => x.user !== ed.user).map((x) => ({ value: x.user, label: `With ${x.user}` }))]} /></Field>
        <div class="two">
          <Field label="Memory limit (MB)" id="p-ram"><input id="p-ram" class="ds-input" type="number" min="0" bind:value={ed.f.ram_mb} placeholder="No limit" /></Field>
          <Field label="Core limit" id="p-cpu"><input id="p-cpu" class="ds-input" type="number" min="0" bind:value={ed.f.cpus} placeholder="No limit" /></Field>
        </div>
        <Field label="Account ends" id="p-end" hint="It closes at the start of this day. Empty: never."><input id="p-end" class="ds-input" type="date" bind:value={ed.f.valid_to} /></Field>
        {#if !ed.fresh}<Field label="New password" id="p-new"><input id="p-new" class="ds-input" type="password" bind:value={ed.pw} placeholder="Unchanged" autocomplete="new-password" /></Field>{/if}
        {#if err}<Message tone="bad">{err}</Message>{/if}
      </form>
      <footer>
        {#if !ed.fresh && ed.user !== me}<button class="ds-btn danger" disabled={busy} onclick={() => remove([ed.user])}>Delete account</button>{/if}<span class="gap"></span>
        <button class="ds-btn" onclick={close}>Cancel</button>
        <button class="ds-btn primary" type="submit" form="person" data-person-save disabled={busy || (ed.fresh && (!ed.fresh.username.trim() || !ed.pw))}>{busy ? "Saving" : ed.fresh ? "Create account" : "Save"}</button>
      </footer>
    </aside>
  {/if}
</div>

{#if bulk}
  {@const b = BULK[bulk.kind]}
  <Dialog open title="{b.title} of {them(picked)}" size="s" data-dialog="people-{bulk.kind}" onclose={() => (bulk = null)}>
    <form id="bulk" onsubmit={(e) => { e.preventDefault(); b.go(bulk.v); }}>
      {#if bulk.kind === "role"}<Field><Segmented label="Role" bind:value={bulk.v} options={ROLES.map(([value, label]) => ({ value, label }))} /></Field>
      {:else if bulk.kind === "ends"}<Field label="Account ends" id="b-end" hint="It closes at the start of this day. Empty: never."><input id="b-end" class="ds-input" type="date" bind:value={bulk.v} /></Field>
      {:else}<Field label="New password" id="b-pw" hint="At least 8 characters."><input id="b-pw" class="ds-input" type="password" bind:value={bulk.v} autocomplete="new-password" /></Field>{/if}
      {#if picked.length > 1}<p class="quiet who">{picked.join(", ")}</p>{/if}
    </form>
    {#snippet footer()}<button class="ds-btn" onclick={() => (bulk = null)}>Cancel</button><button class="ds-btn primary" type="submit" form="bulk" data-ok disabled={busy || (bulk.kind === "password" && bulk.v.length < 8)}>{busy ? "Saving" : b.ok}</button>{/snippet}
  </Dialog>
{/if}

<style>
  .people { display: grid; grid-template-columns: minmax(0, 1fr); height: 100%; } .people.open { grid-template-columns: minmax(0, 1fr) 360px; }
  .list { padding: var(--sp-5); overflow: auto; display: flex; flex-direction: column; gap: var(--sp-4); min-height: 0; }
  .bar { display: flex; flex-wrap: wrap; align-items: center; gap: var(--sp-2); } .add { margin-left: auto; } .sel { margin-left: var(--sp-2); color: var(--muted); font-size: var(--fs-sm); }
  .wide { overflow-x: auto; flex: none; } .wide .ds-table { min-width: 720px; --row-h: 36px; } tbody tr { cursor: pointer; } .ck { width: 36px; } .ck input { width: 16px; height: 16px; margin: 0; accent-color: var(--accent); }
  aside { border-left: 1px solid var(--border); background: var(--panel); display: flex; flex-direction: column; min-height: 0; }
  aside header { display: flex; align-items: center; justify-content: space-between; padding: var(--sp-3) var(--sp-4); border-bottom: 1px solid var(--border); } h2 { margin: 0; font: var(--fw-strong) var(--fs-lg) var(--font-ui); min-width: 0; overflow-wrap: anywhere; }
  aside form { flex: 1; min-height: 0; overflow: auto; padding: var(--sp-4); display: flex; flex-direction: column; gap: var(--sp-4); }
  aside footer { display: flex; gap: var(--sp-2); padding: var(--sp-3) var(--sp-4); border-top: 1px solid var(--border); } .gap { flex: 1; }
  .lock { display: flex; flex-direction: column; align-items: stretch; gap: var(--sp-2); } .quiet { color: var(--muted); font-size: var(--fs-sm); } .who { margin: var(--sp-3) 0 0; }
  .two { display: grid; grid-template-columns: 1fr 1fr; gap: var(--sp-3); } .also { margin-left: var(--sp-2); font-size: var(--fs-sm); } aside :global(.ds-seg) { align-self: flex-start; }
  @media (max-width: 1000px) { .people.open { grid-template-columns: minmax(0, 1fr); } .people.open aside { position: absolute; inset: 0 0 0 auto; width: 360px; box-shadow: var(--shadow-2); } }
</style>
