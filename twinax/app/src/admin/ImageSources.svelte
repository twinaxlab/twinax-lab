<script>
  // Settings > Image sources (release order G, step 4): the lists the Images page offers images from. twinax lab's own list
  // comes first and stays; an administrator adds the address of another list, an appliance file or a repository of them.
  import { onMount } from "svelte";
  import { get, post } from "../lib/api.js";
  import { count } from "../lib/format.js";
  import { dayTime } from "../lib/admin.js";
  import Field from "../ds/Field.svelte";
  import Message from "../ds/Message.svelte";
  import Wait from "../ds/Wait.svelte";

  let { confirm = (t, f) => f() } = $props();
  let rows = $state(null), url = $state(""), busy = $state(false), err = $state(""), said = $state("");
  async function load() { try { rows = (await get("/store/sources")).sources; err = ""; } catch (e) { err = e.message; } }
  onMount(() => { load(); const t = setInterval(() => { if (rows?.some((r) => r.reading)) load(); }, 3000); return () => clearInterval(t); });
  async function run(fn) { busy = true; err = ""; said = ""; try { await fn(); } catch (e) { err = e.message; } busy = false; }
  const add = () => run(async () => { const r = await post("/store/sources/add", { url: url.trim() }); rows = r.sources; said = `Added: ${count(r.count, "image")} offered on the Images page.`; url = ""; });
  const remove = (r) => confirm(`Remove the source ${r.url || r.name}? Its images leave the Images page; installed ones stay.`, () => run(async () => { rows = (await post("/store/sources/remove", r.url ? { url: r.url } : { id: r.id })).sources; }), { ok: "Remove", danger: true });
  const refresh = () => run(async () => { rows = (await post("/store/sources/refresh", {})).sources; said = "Reading the sources again."; });
  const stateOf = (r) => r.reading ? "Reading" : r.error ? (r.at ? `Kept from ${dayTime(r.at)}: ${r.error}` : r.error) : r.at ? `Read ${dayTime(r.at)}` : r.fixed ? "Built in" : "";
</script>

<div class="ad">
  <div class="ad-head"><h3>Image sources</h3>{#if rows?.some((r) => !r.fixed)}<button class="ds-btn s" disabled={busy} onclick={refresh}>Read again</button>{/if}</div>
  {#if err}<Message tone="bad">{err}</Message>{/if}
  {#if said}<Message>{said}</Message>{/if}
  {#if !rows}{#if !err}<Wait rows={3} />{/if}
  {:else}
    <table class="ds-table" data-sources>
      <thead><tr><th>Source</th><th class="num">Images</th><th>State</th><td></td></tr></thead>
      <tbody>{#each rows as r (r.id)}
        <tr data-source={r.id}><td class="addr"><b>{r.name}</b></td><td class="num">{r.count}</td><td class:bad={r.error}>{stateOf(r)}{#if r.problems} ({count(r.problems, "file")} could not be read){/if}</td>
          <td class="num">{#if !r.fixed}<button class="ds-btn s danger" disabled={busy} onclick={() => remove(r)}>Remove</button>{/if}</td></tr>
      {/each}</tbody>
    </table>
    <form class="add" onsubmit={(e) => { e.preventDefault(); if (url.trim()) add(); }}>
      <Field label="Address of a list" id="src-url" hint="A twinax list, an appliance file, an archive of them or a repository's page (https://github.com/owner/name).">
        <input id="src-url" class="ds-input" type="url" bind:value={url} disabled={busy} maxlength="2000" placeholder="https://" />
      </Field>
      <button class="ds-btn primary" type="submit" data-ok disabled={busy || !url.trim()}>{busy ? "Reading" : "Add"}</button>
    </form>
  {/if}
</div>

<style>
  .ad { display: flex; flex-direction: column; gap: var(--sp-4); }
  .addr b { overflow-wrap: anywhere; font-weight: var(--fw-medium); } .bad { color: var(--bad-text, var(--bad)); }
  .add { display: flex; align-items: flex-end; gap: var(--sp-3); } .add > :global(:first-child) { flex: 1; min-width: 0; }
</style>
