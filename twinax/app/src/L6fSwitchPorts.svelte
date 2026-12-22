<script>
  // The Ports section of a built-in switch in the right pane (brief L6f): the Ethernet switch's VLAN per port (access,
  // trunk with its native VLAN, dot1q tunnel), the Frame Relay switch's PVCs, the ATM switch's connections, and how many
  // ports each has. Opens filled from the lab; Apply sends one set_switch op, the Ethernet port count with it: one change,
  // one undo step (audit 12-13, C2-19). The
  // Ethernet switch takes a change while it runs; the FR and ATM switches are changed while stopped.
  import { untrack } from "svelte";
  import { i_plus as PlusIcon, i_trash as TrashIcon } from "./lib/lucide.js";
  import { portCount, portName, parsePorts, formatPorts, parsePvcs, formatPvcs, parseVcs, formatVcs } from "./lib/l6f.js";

  let { node, editable = true, running = false, send = () => {} } = $props();
  const kind = $derived(node.type);
  const serial = $derived(kind === "frswitch" || kind === "atmswitch");
  const stopFirst = $derived(serial && running);
  const canEdit = $derived(editable && !stopFirst);

  let count = $state(0), ports = $state([]), pvcs = $state([]), vcs = $state([]), err = $state(""), readErr = $state(""), formFor = null;
  // the form follows the device and what others change on it (same rule as the Properties form)
  $effect(() => {
    const key = `${node.id}|${node.ethernet}|${node.serial}|${node.switchports}|${node.dlcis}|${node.vcs}`;
    untrack(() => { if (key !== formFor) { formFor = key; reset(); } });
  });
  function reset() {
    err = ""; readErr = "";
    count = portCount(node);
    try {
      if (kind === "ethswitch") ports = parsePorts(node.switchports, count);
      if (kind === "frswitch") pvcs = parsePvcs(node.dlcis, count);
      if (kind === "atmswitch") vcs = parseVcs(node.vcs, count);
    } catch (e) { readErr = `The saved settings cannot be read (${e.message}): they are shown empty, and Apply replaces them`; ports = parsePorts("", count); pvcs = []; vcs = []; }
  }
  function attrs() {
    const out = {};
    if (kind === "ethswitch") { const t = formatPorts(ports.slice(0, count)); if (t !== (node.switchports || "")) out.switchports = t; }
    if (kind === "frswitch") { const t = formatPvcs(pvcs); parsePvcs(t, count); if (t !== (node.dlcis || "")) out.dlcis = t; }
    if (kind === "atmswitch") { const t = formatVcs(vcs); parseVcs(t, count); if (t !== (node.vcs || "")) out.vcs = t; }
    if (count !== portCount(node)) out[serial ? "serial" : "ethernet"] = count;
    return out;
  }
  const pending = $derived.by(() => { try { return Object.keys(attrs()).length > 0; } catch (e) { return true; } });
  function apply() {
    err = "";
    if (!(Number.isInteger(count) && count >= 1 && count <= 64)) { err = "A switch has 1 to 64 ports"; return; }
    let a;
    try { a = attrs(); } catch (e) { err = e.message; return; }
    if (Object.keys(a).length) send({ op: "set_switch", id: node.id, attrs: a });
  }
  function setCount(v) {
    count = Number(v);
    if (kind === "ethswitch") while (ports.length < count) ports.push({ mode: "access", vlan: 1, allowed: "all", native: 1 });
  }
  const opts = $derived(Array.from({ length: count }, (_, i) => i));
</script>

<section class="sec" data-switchports>
  <h4>{kind === "frswitch" ? "PVCs" : kind === "atmswitch" ? "Connections" : "Switch ports"}</h4>
  <label class="ds-field cnt"><span class="lbl">Ports</span>
    <input class="ds-input" type="number" min="1" max="64" data-swcount value={count} disabled={!canEdit || (!serial && running)} oninput={(e) => setCount(e.target.value)} /></label>

  {#if kind === "ethhub"}
    <p class="hint">A hub repeats every frame on every other port: nothing to set but its ports.</p>
  {:else if kind === "ethswitch"}
    <table class="ds-table">
      <thead><tr><th>Port</th><th>Mode</th><th>VLAN</th><th>Native</th></tr></thead>
      <tbody>
        {#each ports.slice(0, count) as p, i (i)}
          <tr data-swport={i}>
            <td><b>{portName(node, i)}</b></td>
            <td><select class="ds-select cell" aria-label="Mode of {portName(node, i)}" bind:value={p.mode} disabled={!canEdit}>
              <option value="access">Access</option><option value="trunk">Trunk</option><option value="qinq">Dot1q tunnel</option></select></td>
            {#if p.mode === "trunk"}
              <td><input class="ds-input cell" aria-label="VLANs of {portName(node, i)}" title="all, or a list such as 10,20,30-40" bind:value={p.allowed} disabled={!canEdit} /></td>
              <td><input class="ds-input cell num" type="number" min="1" max="4094" aria-label="Native VLAN of {portName(node, i)}" bind:value={p.native} disabled={!canEdit} /></td>
            {:else}
              <td><input class="ds-input cell num" type="number" min="1" max="4094" aria-label="VLAN of {portName(node, i)}" bind:value={p.vlan} disabled={!canEdit} /></td>
              <td></td>
            {/if}
          </tr>
        {/each}
      </tbody>
    </table>
    {#if ports.slice(0, count).some((p) => p.mode === "qinq")}<p class="hint">With a dot1q tunnel port, the trunks carry 802.1ad outer tags.</p>{/if}
  {:else}
    {@const fr = kind === "frswitch"}
    <!-- a connection is two lines, one per end: side by side the numbers had 15 px each -->
    <table class="ds-table ends">
      <thead><tr><th>Port</th><th>{fr ? "DLCI" : "VPI"}</th>{#if !fr}<th>VCI</th>{/if}<th><span class="sr">Delete</span></th></tr></thead>
      <tbody>
        {#each fr ? pvcs : vcs as r, i (i)}
          <tr class="first" data-swrow={i}>
            <td><select class="ds-select cell" aria-label="First port" bind:value={r.a} disabled={!canEdit}>{#each opts as o}<option value={o}>{portName(node, o)}</option>{/each}</select></td>
            {#if fr}<td><input class="ds-input cell num" type="number" min="16" max="1007" aria-label="First DLCI" bind:value={r.da} disabled={!canEdit} /></td>
            {:else}<td><input class="ds-input cell num" type="number" min="0" max="255" aria-label="First VPI" bind:value={r.va} disabled={!canEdit} /></td>
              <td><input class="ds-input cell num" type="number" min="32" max="65535" placeholder="all" aria-label="First VCI" bind:value={r.ca} disabled={!canEdit} /></td>{/if}
            <td rowspan="2"><button type="button" class="ds-btn quiet s" title="Delete" aria-label="Delete" disabled={!canEdit}
                        onclick={() => (fr ? (pvcs = pvcs.filter((_, j) => j !== i)) : (vcs = vcs.filter((_, j) => j !== i)))}><TrashIcon size={16} /></button></td>
          </tr>
          <tr >
            <td><select class="ds-select cell" aria-label="Second port" bind:value={r.b} disabled={!canEdit}>{#each opts as o}<option value={o}>{portName(node, o)}</option>{/each}</select></td>
            {#if fr}<td><input class="ds-input cell num" type="number" min="16" max="1007" aria-label="Second DLCI" bind:value={r.db} disabled={!canEdit} /></td>
            {:else}<td><input class="ds-input cell num" type="number" min="0" max="255" aria-label="Second VPI" bind:value={r.vb} disabled={!canEdit} /></td>
              <td><input class="ds-input cell num" type="number" min="32" max="65535" placeholder="all" aria-label="Second VCI" bind:value={r.cb} disabled={!canEdit} /></td>{/if}
          </tr>
        {:else}
          <tr><td colspan={fr ? 3 : 4} class="hint">{fr ? "No PVC yet." : "No connection yet."}</td></tr>
        {/each}
      </tbody>
    </table>
    {#if canEdit}
      <button type="button" class="ds-btn s add" data-swadd
              onclick={() => (fr ? (pvcs = [...pvcs, { a: 0, da: 100 + pvcs.length + 2, b: Math.min(1, count - 1), db: 200 + pvcs.length + 1 }])
                              : (vcs = [...vcs, { a: 0, va: 0, ca: 100 + vcs.length, b: Math.min(1, count - 1), vb: 0, cb: 100 + vcs.length }]))}>
        <PlusIcon size={16} /> {fr ? "Add PVC" : "Add connection"}</button>
    {/if}
    {#if !fr}<p class="hint">A VCI left empty on both ends switches the whole VP.</p>{/if}
  {/if}

  {#if stopFirst}<p class="hint">Stop the switch to change these.</p>
  {:else if !editable}<p class="hint">Your role can run labs but not change them.</p>{/if}
  {#if readErr}<p class="hint warn">{readErr}</p>{/if}
  {#if err}<p class="hint bad" role="alert">{err}</p>{/if}
  {#if pending && canEdit}
    <div class="row">
      <button type="button" class="ds-btn s" onclick={() => { formFor = null; reset(); }}>Undo changes</button>
      <button type="button" class="ds-btn s primary" data-swapply onclick={apply}>Apply</button>
    </div>
  {/if}
</section>

<style>
  .sec { display: flex; flex-direction: column; gap: var(--sp-2); padding-top: var(--sp-3); border-top: 1px solid var(--border); }
  h4 { margin: 0; font: var(--fw-strong) var(--fs-sm) var(--font-ui); color: var(--text); }
  .cnt { max-width: 120px; }
  .lbl { font: var(--fw-strong) var(--fs-xs)/1.3 var(--font-ui); color: var(--muted); }
  .ds-table td { padding: var(--sp-1) var(--sp-2); }
  .ends .first td:not([rowspan]) { border-bottom: 0; }
  .cell { height: var(--ctl-h-s); font-size: var(--fs-xs); padding: 0 var(--sp-2); width: 100%; }
  .num { max-width: 86px; }
  .add { align-self: flex-start; }
  .hint { margin: 0; color: var(--muted); font-size: var(--fs-xs); }
  .hint.warn { color: var(--warn-text); } .hint.bad { color: var(--bad-text); }
  .row { display: flex; justify-content: flex-end; gap: var(--sp-2); }
  .sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); }
</style>
