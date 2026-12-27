<script>
  // System (admin): the proxy this server and its package tool go out through, the shared memory of identical devices, and
  // the file to attach to a bug report.
  import { onMount } from "svelte";
  import { post } from "../lib/api.js";
  import { proxyProblem, reportUrl } from "../lib/l6g.js";
  import { lget, peek } from "../panels/kit.js";
  import Field from "../ds/Field.svelte";
  import Message from "../ds/Message.svelte";
  import Wait from "../ds/Wait.svelte";
  import { i_download as Download } from "../lib/lucide.js";

  const first = peek(null, "/manage/l6g/proxy");
  let p = $state(first || null), url = $state(first?.url || ""), noProxy = $state(first?.no_proxy || ""), msg = $state(null), busy = $state(false), typed = false;
  let mem = $state(peek(null, "/status")?.ksm || null), said = $state("");
  const problem = $derived(proxyProblem(url));
  const take = (r) => { p = r; url = r.url; noProxy = r.no_proxy; typed = false; };
  onMount(() => {
    lget(null, "/manage/l6g/proxy").then((r) => (typed ? (p = r) : take(r))).catch((e) => (msg = { bad: true, text: e.message }));
    lget(null, "/status").then((s) => (mem = s.ksm)).catch((e) => (said = e.message));
  });
  async function save(clear = false) {
    busy = true; msg = null;
    try {
      take(await post("/manage/l6g/proxy", { url: clear ? "" : url.trim(), no_proxy: noProxy, keep_password: !clear }));
      msg = { text: p.url ? "This server, its downloads and its package tool go out through the proxy now." : "This server goes out directly now." };
      if (p.account_left) msg = { bad: true, text: `Saved without ${p.account_left}'s sign-in: it is not moved to another address.` };
    } catch (e) { msg = { bad: true, text: e.message }; }
    finally { busy = false; }
  }
  async function share() {
    busy = true; said = "";
    try { const r = await post("/manage/ksm", { enable: !mem.enabled }); mem = { ...mem, ...r }; } catch (e) { said = e.message; }
    busy = false;
  }
</script>

<div class="ad">
  <div class="ad-head"><h3>System</h3></div>
  <section>
    <h3>Outbound proxy</h3>
    {#if !p}{#if !msg}<Wait rows={2} />{/if}
    {:else}
      <form onsubmit={(e) => { e.preventDefault(); save(); }} oninput={() => (typed = true)}>
        <div class="ad-line">
          <Field label="Proxy" id="px-url" error={problem} hint={p.user ? `Signs in as ${p.user}. Leave the account out to keep it.` : ""}><input id="px-url" class="ds-input" placeholder="http://proxy.example:3128" bind:value={url} aria-invalid={!!problem} spellcheck="false" /></Field>
          <button class="ds-btn primary" type="submit" disabled={busy || !!problem}>Save</button>
          {#if p.url}<button class="ds-btn" type="button" disabled={busy} onclick={() => save(true)}>Remove the proxy</button>{/if}
        </div>
        <details class="ds-details"><summary>Addresses reached directly</summary>
          <textarea class="ds-input list" rows="4" bind:value={noProxy} aria-label="Addresses reached without the proxy, separated by commas" spellcheck="false"></textarea></details>
      </form>
    {/if}
    {#if msg}<Message tone={msg.bad ? "bad" : "ok"}>{msg.text}</Message>{/if}
  </section>
  <section class="ad-sec">
    <h3>Memory</h3>
    {#if mem}
      <button type="button" class="ds-switch" role="switch" data-share-memory aria-checked={!!mem.enabled} disabled={busy} onclick={share}><span class="track"></span>Share memory between identical devices</button>
      {#if mem.enabled}<p class="ad-note">{mem.saved_mb || 0} MB saved right now.</p>{/if}
    {:else if !said}<Wait rows={1} />{/if}
    {#if said}<Message tone="bad">{said}</Message>{/if}
  </section>
  <section class="ad-sec">
    <h3>Bug report</h3>
    <p class="ad-note">It holds no passwords, keys or names.</p>
    <div><a class="ds-btn" href={reportUrl} download><Download size={16} />Download</a></div>
  </section>
</div>

<style>
  form { display: flex; flex-direction: column; gap: var(--sp-3); } .list { height: auto; width: 100%; max-width: 560px; padding: var(--sp-2); margin-top: var(--sp-2); font-family: var(--font-mono); }
  section { display: flex; flex-direction: column; gap: var(--sp-3); } section > h3 { margin: 0; } .ad section > .ad-note { margin: 0; }
</style>
