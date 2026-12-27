<script>
  // Machines: this server and the machines that lend it CPU, memory and disk, one row each. Adding one = its address.
  import { onMount } from "svelte";
  import { post } from "../lib/api.js";
  import { count, machineState } from "../lib/format.js";
  import { since, machineKind, STATE_TONE, answers, devicesOn, machineNotes, memoryWords, copyWords, heldByLab, awaySaid } from "../lib/admin.js";
  import { lget, peek, poll } from "../panels/kit.js";
  import Dialog from "../ds/Dialog.svelte";
  import Field from "../ds/Field.svelte";
  import Message from "../ds/Message.svelte";
  import Meter from "../ds/Meter.svelte";
  import Wait from "../ds/Wait.svelte";
  import Menu from "../Menu.svelte";
  import { i_plus as Plus, i_ellipsis as More } from "../lib/lucide.js";

  let { confirm = (t, f) => f() } = $props();
  let data = $state(peek(null, "/manage/cluster") || null), msg = $state(null), lost = $state("");
  let adding = $state(false), ip = $state(""), err = $state(""), busy = $state(false), away = $state("");
  // IOL key: the admin pastes the licence line supplied with their own image for a machine; the server writes it where IOL reads it
  let lic = $state(null), key = $state(""), kerr = $state(""), kbusy = $state(false);
  let menu = $state(null);

  async function load() { try { data = await lget(null, "/manage/cluster"); lost = ""; } catch (e) { lost = e.message; } }
  onMount(() => poll(load, 3000));

  async function add() {
    const v = ip.trim();
    if (!v || busy) return;
    busy = true; err = "";
    try {
      const r = await post("/manage/cluster/add", { ip: v });
      adding = false; ip = "";
      msg = r.connected ? { tone: "ok", text: `${r.name} is added.` } : { tone: "info", text: `${r.name} is added and has not answered yet.` };
      load();
    } catch (e) { err = e.message; }
    busy = false;
  }
  const nameOf = (m) => m.name.replace(" (master)", "");
  function openLic(m) { kerr = ""; key = ""; lic = { id: m.id, name: nameOf(m), ...m.iol_licence }; }
  const keyOk = (k) => /^[0-9a-fA-F]{16};?$/.test(k.trim());
  async function saveLic() {
    if (!keyOk(key) || kbusy) return;
    kbusy = true; kerr = "";
    try { const r = await post("/manage/cluster/iol-licence", { id: lic.id, key: key.trim() }); msg = { tone: "ok", text: `The IOL key of ${r.host} is saved.` }; lic = null; key = ""; load(); } catch (e) { kerr = e.message; }
    kbusy = false;
  }
  const act = (path, body, text) => post(path, body).then(() => { msg = { tone: "ok", text }; load(); }).catch((e) => (msg = { tone: "bad", text: e.message }));
  // the server answers with a sentence when a device's only disk is there: asked once more, then removed all the same
  async function removeNow(m, lose = false) {
    try {
      const r = await post("/manage/cluster/remove", { id: m.id, lose });
      if (r.only_there) return void confirm(r.only_there + ".", () => removeNow(m, true), null, { ok: "Remove and delete them", danger: true });
      msg = { tone: "ok", text: `${m.name} is removed.` }; load();
    } catch (e) { msg = { tone: "bad", text: e.message }; }
  }
  const remove = (m) => confirm(`Remove ${m.name}? Its device disks and images are deleted, the copies on this server stay.`, () => removeNow(m), null, { ok: "Remove machine", danger: true });
  async function startElsewhere(m, now = false) {
    if (away) return;
    away = m.id;
    try {
      const r = await post("/manage/cluster/away", { id: m.id, now });
      if (r.needs_now) confirm(r.message, () => startElsewhere(m, true), null, { title: `Start the devices of ${m.name} on another machine?`, ok: "Start them" });
      else { msg = awaySaid(r, m.name); load(); }
    } catch (e) { msg = { tone: "bad", text: e.message }; }
    away = "";
  }

  const gb = (mb) => (mb == null ? "–" : `${Math.round(mb / 1024)} GB`);
  const pct = (used, total) => (total && used != null ? (100 * used) / total : null);
  const all = $derived(data?.members || []), members = $derived(all.filter((m) => !m.host_agent)), p = $derived(data?.pool);
  const keys = $derived(members.some((m) => m.iol_licence));
  const held = (m) => (answers(m) ? [] : heldByLab(m.held));
  const tone = (m) => (held(m).length ? "fail" : STATE_TONE[machineKind(m)] || "off");   // gone with devices on it is a fault; gone and empty is not
  const ITEMS = [
    { id: "machine.use", label: "Place devices here again", icon: "play", group: 1, visible: (_, m) => answers(m) && m.id !== "master" && (m.drained || m.state === "draining"), enabled: () => true, run: (_, m) => act("/manage/cluster/drain", { id: m.id, on: false }, `${m.name} gets new devices again.`) },
    { id: "machine.drain", label: "Stop placing devices here", icon: "pause", group: 1, visible: (_, m) => answers(m) && m.id !== "master" && !m.drained && m.state !== "draining", enabled: () => true, run: (_, m) => act("/manage/cluster/drain", { id: m.id }, `${m.name} gets no new devices. The ones it runs stay.`) },
    { id: "machine.key", label: "IOL key", title: (_, m) => (m.iol_licence.covered ? "Replace IOL key" : "Add IOL key"), icon: "file-pen", group: 1, visible: (_, m) => !!m.iol_licence, enabled: () => true, run: (_, m) => openLic(m) },
    { id: "machine.remove", label: "Remove machine", icon: "trash", tone: "bad", group: 2, visible: (_, m) => m.id !== "master", enabled: () => true, run: (_, m) => remove(m) },
  ];
  function openMenu(e, m) {
    const at = e.currentTarget, r = at.getBoundingClientRect();
    menu = menu?.m.id === m.id ? null : { m, x: r.right - 250, y: r.bottom + 4, at };
  }
  const shut = () => { const at = menu?.at; menu = null; at?.focus(); };
</script>

<svelte:window onpointerdown={(e) => { if (menu && !e.target.closest?.("[data-menu], [data-machine-menu]")) menu = null; }} />

<div class="ad">
  <div class="ad-head">
    <p>{#if p}{count(members.length, "machine")}. Free now: {gb(p.ram_free_mb)} of {gb(p.ram_mb)} memory, {p.disk_free_gb ?? "–"} of {p.disk_gb ?? "–"} GB lab storage, on {p.vcpu ?? "–"} cores.{/if}</p>
    <button class="ds-btn primary" onclick={() => { err = ""; adding = true; }}><Plus size={16} />Add machine</button>
  </div>
  {#if msg}<Message tone={msg.tone}>{msg.text}</Message>{/if}
  {#if lost}<Message tone="bad">{lost}</Message>{/if}
  {#if !data}{#if !lost}<Wait rows={4} />{/if}
  {:else}
    <div class="wide"><table class="ds-table machines">
      <thead><tr><th>Machine</th><th>State</th><th>CPU</th><th>Memory</th><th>Lab storage</th><th class="num">Devices</th>{#if keys}<th>IOL key</th>{/if}<th><span class="hid">Actions</span></th></tr></thead>
      {#each members as m (m.id)}
        {@const c = m.caps || {}} {@const r = m.res || {}} {@const up = answers(m)} {@const was = held(m)} {@const notes = machineNotes(m)}
        <tbody data-member={m.id} data-state={machineKind(m)}>
          <tr class:more={was.length || notes.length}>
            <td><b>{nameOf(m)}</b>{#if m.id === "master"}<span class="muted self">this server</span>{/if}<span class="sub">{count(c.cpus, "core")}, {gb(c.ram_mb)}{c.distro ? ` · ${c.distro.replace(/ \(.*\)/, "")}` : ""}</span></td>
            <td><span class="ds-state {tone(m)}">{machineState(machineKind(m))}</span>{#if !up && machineKind(m) !== "connecting"}<span class="sub">Last seen {since(m.quiet_s || 0)}</span>{/if}</td>
            <td>{#if up}<Meter bare label="CPU" value={r.cpu_pct ?? null} />{:else}<span class="muted">–</span>{/if}</td>
            <td>{#if up}<Meter bare label="Memory" value={pct(c.ram_mb - r.ram_free_mb, c.ram_mb)} />{#each memoryWords(m) as w}<span class="sub">{w}</span>{/each}{:else}<span class="muted">–</span>{/if}</td>
            <td>{#if up}<Meter bare label="Lab storage" value={pct(c.disk_gb - r.disk_free_gb, c.disk_gb)} />{:else}<span class="muted">–</span>{/if}</td>
            <td class="num">{up ? devicesOn(m, all) || "–" : "–"}{#if copyWords(m)}<span class="sub" title="The copy they start from if this machine is lost">{copyWords(m)}</span>{/if}</td>
            {#if keys}<td>{#if !m.iol_licence}<span class="muted">–</span>{:else if m.iol_licence.covered}Yes{:else}<button class="ds-btn s" data-licence={m.id} onclick={() => openLic(m)}>Add IOL key</button>{/if}</td>{/if}
            <td class="acts">{#if m.id !== "master" || m.iol_licence}<button class="ds-btn s quiet icon" data-machine-menu aria-haspopup="menu" aria-expanded={menu?.m.id === m.id} aria-label="Actions for {nameOf(m)}" title="Actions" onclick={(e) => openMenu(e, m)}><More size={16} /></button>{/if}</td>
          </tr>
          {#if notes.length}<tr class="under"><td colspan={keys ? 8 : 7}>{#each notes as n}<p>{n}</p>{/each}</td></tr>{/if}
          {#if was.length}
            <tr class="under"><td colspan={keys ? 8 : 7}>
              <p>{m.may_run ? "These may still run there:" : "These ran there and are stopped now:"}</p>
              <ul>{#each was as [lab, names] (lab)}<li><b>{lab}</b>: {names.join(", ")}</li>{/each}</ul>
              <div class="ad-row"><button class="ds-btn s" disabled={!!away} onclick={() => startElsewhere(m)}>{away === m.id ? "Starting them" : "Start them on another machine"}</button><button class="ds-btn s danger" onclick={() => remove(m)}>Remove machine</button></div>
            </td></tr>
          {/if}
        </tbody>
      {/each}
    </table></div>
  {/if}
</div>

{#if menu}<Menu items={ITEMS} target={menu.m} x={menu.x} y={menu.y} fixed onDone={shut} />{/if}

{#if adding}
  <!-- the one popup (F48): a native modal dialog; Escape, an outside click and the close button close it -->
  <Dialog open title="Add machine" size="s" data-dialog="add-machine" onclose={() => (adding = false)}>
    <form id="add-machine" onsubmit={(e) => { e.preventDefault(); add(); }}>
      <Field label="Machine address" id="machine-ip" hint="Install the machine software on it first." error={err}>
        <input id="machine-ip" class="ds-input" bind:value={ip} placeholder="for example 192.168.1.20" autocomplete="off" spellcheck="false" />
      </Field>
    </form>
    {#snippet footer()}<button class="ds-btn" onclick={() => (adding = false)}>Cancel</button><button class="ds-btn primary" type="submit" form="add-machine" disabled={busy || !ip.trim()}>{busy ? "Adding" : "Add machine"}</button>{/snippet}
  </Dialog>
{/if}

{#if lic}
  <Dialog open title="IOL key of {lic.name}" size="s" data-dialog="iol-licence" onclose={() => (lic = null)}>
    <form id="iol-key" onsubmit={(e) => { e.preventDefault(); saveLic(); }}>
      <Field label="Key" id="iol-key-in" hint="16 characters, for the host name {lic.host}.{lic.covered ? ' The machine has a key now; this one replaces it.' : ''}" error={kerr}>
        <input id="iol-key-in" class="ds-input mono" bind:value={key} maxlength="17" autocomplete="off" spellcheck="false" />
      </Field>
    </form>
    {#snippet footer()}<button class="ds-btn" onclick={() => (lic = null)}>Cancel</button><button class="ds-btn primary" type="submit" form="iol-key" disabled={kbusy || !keyOk(key)}>{kbusy ? "Saving" : "Save"}</button>{/snippet}
  </Dialog>
{/if}

<style>
  .ad { padding: 0; } .ad-head { align-items: center; } .ad-head p { margin: 0; font-size: var(--fs-md); }
  .wide { overflow-x: auto; } .machines { --row-h: 52px; min-width: 860px; }
  .more td { border-bottom: 0; } .under td { height: auto; padding-bottom: var(--sp-4); color: var(--muted); } .under:hover td { background: none; }
  .under p { margin: 0 0 var(--sp-1); max-width: 80ch; } .under ul { margin: 0 0 var(--sp-3); padding: 0; list-style: none; color: var(--text); }
  .hid { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
  .self { margin-left: var(--sp-2); } .mono { font-family: var(--font-mono); }
</style>
