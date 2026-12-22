<script>
  // Web access (D9, look list rows 29 and 92): "Device web pages" opens one device's own page in the browser; "Browser on a
  // lab network" is a browser placed on a network you choose, which reaches any address there (devices twinax cannot relay,
  // servers behind a lab firewall). Two jobs, one popup.
  import Message from "../ds/Message.svelte";
  import Empty from "../ds/Empty.svelte";
  import Field from "../ds/Field.svelte";
  import Wait from "../ds/Wait.svelte";
  import { onMount, untrack } from "svelte";
  import { lget, peek, lpost, act, poll } from "./kit.js";
  import { i_external_link as ExternalLink, i_x as X, i_chevron_right as Chevron } from "../lib/lucide.js";

  let { view = "webpages", labPath } = $props();
  let msg = $state(null), nodes = $state.raw(untrack(() => peek(labPath, "/web/nodes")) || null), lab = $state.raw(untrack(() => peek(labPath, "/lab")) || null),
      br = $state.raw(untrack(() => peek(labPath, "/web/browser")) || null), edit = $state(null), net = $state("");   // opens filled with the last answer
  let added = $state([]), shown = $state(null), busy = $state(null);      // devices added here by hand; the one whose details show; the one being asked
  const say = (m) => (msg = m);
  async function load() {
    try {
      if (view === "webpages") nodes = await lget(labPath, "/web/nodes");
      else { [br, lab] = await Promise.all([lget(labPath, "/web/browser"), lget(labPath, "/lab")]); if (!net) net = String(br?.network ?? lab?.networks?.[0]?.id ?? ""); }
    } catch (e) { say({ bad: true, text: e.message }); }
  }
  onMount(() => poll(load, 4000));
  const rows = $derived((nodes || []).filter((n) => n.web !== false || n.source === "manual" || added.includes(n.node)));
  const others = $derived((nodes || []).filter((n) => !rows.includes(n)));
  const how = (n) => (!n.running ? ["off", "Stopped"] : busy === n.node ? ["boot", "Asking its page"] : n.problem ? ["fail", "Not answering"] : n.address ? ["run", "Ready"] : ["warn", "No address yet"]);
  // the tab opens once the page answered; a browser that then refuses a tab gets the link instead
  const tab = (url, what) => (window.open(url, "_blank") ? say(null) : say({ url, text: `${what} is ready.` }));
  async function openWeb(n) {
    busy = n.node; say(null);
    try {
      const r = await lpost(labPath, "/web/node/open", { node: n.node });
      if (r.state === "ready") tab(r.url, `The page of ${n.name}`); else say({ bad: true, text: `${n.name}: ${r.message || "its page does not answer."}` });
    } catch (e) { say({ bad: true, text: e.message }); }
    busy = null; load();
  }
  async function openBrowser() {
    busy = "browser"; say(null);
    try {
      const r = await lpost(labPath, "/web/browser/open", { network: +net });
      if (r.state === "ready") { await new Promise((done) => setTimeout(done, 4000)); tab(r.url, "The browser"); }   // it draws its first page
      else say({ bad: r.state !== "pulling", text: r.message || "The browser did not start." });
    } catch (e) { say({ bad: true, text: e.message }); }
    busy = null; load();
  }
  const change = (n) => { shown = n.node; edit = { node: n.node, address: n.source === "manual" ? n.address || "" : "", port: n.source === "manual" ? n.target_port || "" : "", scheme: n.set_scheme || "" }; };
  const add = (e) => { const n = nodes.find((x) => String(x.node) === e.currentTarget.value); e.currentTarget.value = ""; if (n) { added = [...added, n.node]; change(n); } };
  const save = (n) => act(say, () => lpost(labPath, "/web/node", { node: n.node, address: edit.address.trim(), port: String(edit.port || "").trim(), scheme: edit.scheme }), () => { edit = null; load(); return `Saved for ${n.name}.`; });
</script>

<div class="web">
  {#if msg}<Message tone={msg.bad ? "bad" : "ok"}>{msg.text}{#if msg.url} <a href={msg.url} target="_blank" rel="noopener" onclick={() => say(null)}>Open it</a>{/if}</Message>{/if}
  {#if view === "webpages"}
    {#if !nodes}{#if !msg}<Wait rows={3} />{/if}
    {:else}
      {#if rows.length}
        <table class="ds-table"><thead><tr><th>Device</th><th>State</th><th><span class="sr">Open</span></th></tr></thead><tbody>
          {#each rows as n (n.node)}
            {@const [cls, word] = how(n)}
            <tr data-web={n.node}>
              <td><button class="ds-name" aria-expanded={shown === n.node} title="Its address" onclick={() => { shown = shown === n.node ? null : n.node; edit = null; }}><span class="turn" class:open={shown === n.node}><Chevron size={16} /></span><span>{n.name}</span></button></td>
              <td><span class="ds-state {cls}">{word}</span></td>
              <td class="num acts">
                {#if n.running && !n.address}<button class="ds-btn s" disabled={busy != null} title="Asks for an address on its first free port, then opens its page" onclick={() => openWeb(n)}>Find its page</button><button class="ds-btn s" onclick={() => change(n)}>Set address</button>
                {:else}<button class="ds-btn s" data-open disabled={!n.running || busy != null} title={n.running ? "" : "Start the device first"} onclick={() => openWeb(n)}><ExternalLink size={16} />Open</button>{/if}</td>
            </tr>
            {#if shown === n.node}
              <tr class="more"><td colspan="3">
                {#if n.problem}<Message tone="bad">{n.problem.message}</Message>{/if}
                {#if edit?.node === n.node}
                  <div class="form"><Field label="Address" id="web-a{n.node}"><input id="web-a{n.node}" class="ds-input" placeholder="The one it shows" bind:value={edit.address} /></Field>
                    <Field label="Port" id="web-p{n.node}"><input id="web-p{n.node}" class="ds-input" type="number" min="1" max="65535" placeholder="443, then 80" bind:value={edit.port} /></Field>
                    <Field label="Kind" id="web-s{n.node}"><select id="web-s{n.node}" class="ds-select" bind:value={edit.scheme}><option value="">Either</option><option value="https">https</option><option value="http">http</option></select></Field>
                    <span class="acts"><button class="ds-btn" onclick={() => (edit = null)}>Cancel</button><button class="ds-btn primary" data-save onclick={() => save(n)}>Save</button></span></div>
                {:else}<dl><dt>Address</dt><dd>{n.address ? `${n.address}${n.source === "manual" ? ", set by you" : ""}` : "None seen yet"} <button class="ds-btn s" onclick={() => change(n)}>Change</button></dd>
                  <dt>In your browser</dt><dd>{n.url}</dd></dl>{/if}
              </td></tr>
            {/if}
          {/each}
        </tbody></table>
      {:else}<Empty text={nodes.length ? "No device of this lab has a web page of its own." : "This lab has no devices."} />{/if}
      {#if others.length}<label class="ds-field add">Add a web page<select class="ds-select" data-web-add onchange={add}><option value="">Choose a device</option>{#each others as n (n.node)}<option value={String(n.node)}>{n.name}</option>{/each}</select></label>{/if}
    {/if}
  {:else}
    <p><span class="ds-state {br?.running ? 'run' : br?.pulling ? 'boot' : 'off'}" data-browser-state>{br?.running ? `Running on ${br.address}` : br?.pulling ? "Downloading its image" : "Off"}</span></p>
    {#if lab && !(lab.networks || []).length}<Empty text="This lab has no cable or switch yet. Add one to the drawing first." />
    {:else}<div class="form"><label class="ds-field">Cable or switch<select class="ds-select" bind:value={net}>{#each lab?.networks || [] as w}<option value={String(w.id)}>{w.name}</option>{/each}</select></label>
      <span class="acts">{#if br?.running}<button class="ds-btn" onclick={() => act(say, () => lpost(labPath, "/web/browser/close", {}), () => { load(); return "The browser is closed."; })}><X size={16} />Close it</button>{/if}<button class="ds-btn primary" disabled={!net || busy != null} onclick={openBrowser}><ExternalLink size={16} />{busy === "browser" ? "Starting" : "Open"}</button></span></div>{/if}
  {/if}
</div>

<style>
  .web { display: flex; flex-direction: column; gap: var(--sp-4); padding: var(--sp-4) var(--sp-5); } .web p { margin: 0; }
  .sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); }
  .turn { display: grid; color: var(--muted); transition: transform var(--t) var(--ease); } .turn.open { transform: rotate(90deg); }
  .acts { white-space: nowrap; } .acts .ds-btn + .ds-btn { margin-left: var(--sp-2); }
  .more td { height: auto; padding: var(--sp-2) var(--sp-3) var(--sp-4) calc(var(--sp-3) + var(--sp-6)); background: none; } .form { display: flex; align-items: flex-start; flex-wrap: wrap; gap: var(--sp-3); } .form > .acts { margin-top: var(--sp-5); }
  dl { display: grid; grid-template-columns: max-content 1fr; gap: var(--sp-2) var(--sp-5); margin: 0; align-items: center; } dt { color: var(--muted); } dd { margin: 0; overflow-wrap: anywhere; } dd .ds-btn { margin-left: var(--sp-2); }
  .add { max-width: 280px; }
</style>
