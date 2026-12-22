<script>
  // Tools > NAT cloud (row 10): how lab devices reach the internet through this server, and who is using it now. Everybody
  // sees it; only an administrator changes it.
  import { onMount } from "svelte";
  import { post } from "../lib/api.js";
  import { leaseRows } from "../lib/admin.js";
  import { lget, peek, poll } from "../panels/kit.js";
  import Message from "../ds/Message.svelte";
  import Wait from "../ds/Wait.svelte";
  let { role = "user", lab = null } = $props();
  let n = $state(peek(null, "/status")?.natcloud || null), addrs = $state(peek(null, "/lab/addrs") || {}), err = $state(""), busy = $state(false);
  onMount(() => poll(async () => {
    try { n = (await lget(null, "/status")).natcloud; err = ""; } catch (e) { err = e.message; }
    if (lab && n?.enabled) lget(null, "/lab/addrs").then((a) => (addrs = a)).catch(() => {});
  }, 4000));
  const rows = $derived(leaseRows(n?.leases, addrs, lab?.nodes));
  const admin = $derived(role === "admin"), why = $derived(admin ? undefined : "Only an administrator can change this.");
  async function set(enable, block_lan) {
    busy = true; err = "";
    try { n = await post("/manage/natcloud", { enable, block_lan }); } catch (e) { err = e.message; }
    busy = false;
  }
</script>

{#if err}<Message tone="bad">{err}</Message>{/if}
{#if !n}{#if !err}<Wait rows={3} />{/if}
{:else}
  <p>{n.enabled ? `Lab devices reach the internet through ${n.gateway}.` : "It gives lab devices the internet through this server."}</p>
  <button type="button" class="ds-switch" role="switch" data-nat aria-checked={n.enabled} disabled={busy || !admin} title={why} onclick={() => set(!n.enabled, n.block_lan)}><span class="track"></span>On</button>
  <button type="button" class="ds-switch" role="switch" data-nat-lan aria-checked={n.block_lan} disabled={busy || !admin || !n.enabled} title={why} onclick={() => set(true, !n.block_lan)}><span class="track"></span>Keep lab devices off my network</button>
  {#if n.enabled && !n.dhcp_running}<Message tone="warn">Devices get no address: its address service is not running. Turn the cloud off and on.</Message>{/if}
  {#if n.enabled}
    <section>
      <h3>Used by</h3>
      {#if rows.length}<table class="ds-table"><tbody>{#each rows as r (r.ip)}<tr><td><b>{r.name}</b></td><td class="num">{r.ip}</td></tr>{/each}</tbody></table>
      {:else}<p class="quiet">No device has an address from it yet.</p>{/if}
    </section>
  {/if}
  {#if !admin}<p class="quiet">{why}</p>{/if}
{/if}

<style>
  .ds-switch { align-self: flex-start; }
  p { margin: 0; } .quiet { color: var(--muted); font-size: var(--fs-sm); } section { border-top: 1px solid var(--border); padding-top: var(--sp-3); }
  h3 { margin: 0 0 var(--sp-1); font: var(--fw-strong) var(--fs-md) var(--font-ui); }
</style>
