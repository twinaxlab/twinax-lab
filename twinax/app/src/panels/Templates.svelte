<script>
  // Custom device types: your own type made from one twinax has (its name, CPUs, memory, ports and console).
  import { get, post } from "../lib/api.js";
  import { act, lget, peek } from "./kit.js";
  import Dialog from "../ds/Dialog.svelte";
  import Empty from "../ds/Empty.svelte";
  import Field from "../ds/Field.svelte";
  import Message from "../ds/Message.svelte";
  import Wait from "../ds/Wait.svelte";
  import TypePick from "../TypePick.svelte";
  import { shortName } from "../lib/catalog.js";
  import { download } from "../lib/exporter.js";
  import { i_download as Down, i_plus as Plus, i_trash as Trash } from "../lib/lucide.js";

  let { confirm = (t, f) => f() } = $props();
  const URL = "/manage/templates", NEW = { base: "", description: "", cpu: "", ram: "", ethernet: "", console: "" };
  let d = $state.raw(peek(null, URL) || null), msg = $state(null), making = $state(false), busy = $state(false), err = $state("");
  let f = $state({ ...NEW }), from = $state.raw(null);
  const load = () => lget(null, URL).then((r) => (d = r), (e) => (msg = { bad: true, text: e.message }));
  load();
  const open = () => { f = { ...NEW }; from = null; err = ""; making = true; };
  async function base(name) {
    from = null;
    try { const r = await get(`${URL}?base=${encodeURIComponent(name)}`); if (f.base === name) from = r; } catch (e) { /* the fields stay empty: the server takes the base's values */ }
  }
  const same = (k) => (from?.[k] != null && from[k] !== "" ? `Same as base: ${from[k]}` : "Same as base");
  async function create() {
    busy = true; err = "";
    try {
      const r = await post(URL, { ...f, description: f.description.trim(), name: shortName(f.description, d.templates.map((t) => t.name)) });
      msg = { text: `${f.description.trim()} is in the device list. Its images go in folders named ${r.name}-<version>.` };
      making = false; load();
    } catch (e) { err = e.message; } finally { busy = false; }
  }
  const take = (t) => act((m) => (msg = m), () => get(`${URL}/file?name=${encodeURIComponent(t.name)}`), (r) => { download(r.name, r.text, "application/yaml"); return `${t.listname} is saved as ${r.name}. Another server takes it with Images, Import a device type.`; });
  const drop = (t) => confirm(`Delete the device type "${t.listname}"? Labs that use it keep their devices, but you cannot add new ones.`,
    () => act((m) => (msg = m), () => post(`${URL}/delete`, { name: t.name }), () => { load(); return `${t.listname} is deleted.`; }));
</script>

<div class="types" data-types>
  {#if msg}<Message tone={msg.bad ? "bad" : "ok"}>{msg.text}</Message>{/if}
  {#if !d}{#if !msg}<Wait />{/if}
  {:else if !d.custom.length}<Empty text="No device types of your own yet." action="New device type" onaction={open} />
  {:else}
    <div class="bar"><h2>Custom device types</h2><button class="ds-btn primary" data-new onclick={open}><Plus size={16} />New device type</button></div>
    <table class="ds-table"><thead><tr><th>Name</th><th>Its image folders</th><th><span class="sr">Export or delete</span></th></tr></thead><tbody>
      {#each d.custom as t (t.name)}<tr data-type={t.name}><td><b>{t.listname}</b></td><td class="muted">{t.name}-&lt;version&gt;</td><td class="num"><button class="ds-btn s" data-export onclick={() => take(t)}><Down size={16} />Export</button> <button class="ds-btn s danger" onclick={() => drop(t)}><Trash size={16} />Delete</button></td></tr>{/each}
    </tbody></table>
  {/if}
</div>

{#if making}
  <Dialog open title="New device type" size="m" data-dialog="newtype" canClose={() => !busy} onclose={() => (making = false)}>
    <div class="form">
      {#if err}<Message tone="bad">{err}</Message>{/if}
      <Field label="Name" id="nt-name"><input id="nt-name" class="ds-input" bind:value={f.description} maxlength="80" /></Field>
      <TypePick label="Start from" types={d.templates.filter((t) => !t.custom && t.type === "qemu")} bind:value={f.base} onchange={base} />
      <div class="four">
        <Field label="CPUs" id="nt-cpu"><input id="nt-cpu" class="ds-input" type="number" min="1" bind:value={f.cpu} placeholder={same("cpu")} /></Field>
        <Field label="Memory (MB)" id="nt-ram"><input id="nt-ram" class="ds-input" type="number" min="64" step="64" bind:value={f.ram} placeholder={same("ram")} /></Field>
        <Field label="Ports" id="nt-eth"><input id="nt-eth" class="ds-input" type="number" min="1" max="64" bind:value={f.ethernet} placeholder={same("ethernet")} /></Field>
        <Field label="Console" id="nt-con"><select id="nt-con" class="ds-select" bind:value={f.console}><option value="">{same("console")}</option><option value="telnet">Text (telnet)</option><option value="vnc">Screen (VNC)</option><option value="spice">Screen (SPICE)</option><option value="rdp">Screen (RDP)</option></select></Field>
      </div>
    </div>
    {#snippet footer()}<button class="ds-btn" disabled={busy} onclick={() => (making = false)}>Cancel</button>
      <button class="ds-btn primary" data-ok disabled={busy || !f.base || !shortName(f.description)} title={!f.description.trim() ? "Give it a name" : !f.base ? "Choose the type to start from" : ""} onclick={create}>Create</button>{/snippet}
  </Dialog>
{/if}

<style>
  .types { display: flex; flex-direction: column; gap: var(--sp-4); max-width: 900px; } .bar { display: flex; align-items: center; justify-content: space-between; } h2 { margin: 0; font: var(--fw-strong) var(--fs-lg) var(--font-display); }
  .muted { color: var(--muted); } .sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); }
  .form { display: flex; flex-direction: column; gap: var(--sp-4); } .four { display: grid; grid-template-columns: 1fr 1fr; gap: var(--sp-3) var(--sp-4); }
</style>
