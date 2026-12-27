<script>
  // Configs: named config sets (save, apply, compare, download), day-0 files for devices that have none, pushing a saved
  // config into a device, resetting the lab.
  import Message from "../ds/Message.svelte";
  import Field from "../ds/Field.svelte";
  import Switch from "../ds/Switch.svelte";
  import Empty from "../ds/Empty.svelte";
  import Wait from "../ds/Wait.svelte";
  import { onMount, untrack } from "svelte";
  import { lget, peek, lpost, lurl, when, kb, act, look, next, poll } from "./kit.js";
  import { count, templateLabel } from "../lib/format.js";
  import { i_eye as Eye } from "../lib/lucide.js";
  import { exportSaid, exportShort } from "../lib/l6c-configs.js";

  let { view = "configsets", labPath, devices = [], confirm = () => {}, onReset = () => {}, setGuard = () => {} } = $props();
  let cached = untrack(() => peek(labPath, "/configsets"));
  let sets = $state(cached?.sets || []), skipped = $state(cached?.skipped || []), push = $state(untrack(() => peek(labPath, "/configs/autopush")) || []), msg = $state(null);
  let read = $state(untrack(() => view === "day0" || !!(view === "push" ? push.length : cached)));       // false: nothing known yet
  let newSets = $derived(sets.filter((s) => !s.older)), olderSets = $derived(sets.filter((s) => s.older));
  let name = $state(""), exp = $state(false), resetSet = $state(""), resetStart = $state(true);
  let renaming = $state(""), newName = $state(""), compareA = $state(""), compareB = $state(""), comparison = $state(null);
  const say = (m) => (msg = next(msg, m));
  const load = () => look(say, async () => {
    if (view === "push") push = await lget(labPath, "/configs/autopush");
    else { const result = await lget(labPath, "/configsets"); sets = result.sets; skipped = result.skipped; }
    read = true;
  });
  onMount(() => poll(load, 5000));
  const taken = $derived(sets.some((s) => s.name === name.trim()));
  let saving = $state(false);                                  // reading each device takes a minute: once, and seen
  const saveSet = async () => { if (saving) return; saving = true; await keepSet(); saving = false; };
  const keepSet = () => act(say, () => lpost(labPath, "/configsets/save", { name: name.trim(), ...(exp ? { export: true } : {}) }),
    (r) => { name = ""; comparison = null; load(); return `Saved "${r.name}": ${r.with_config} of ${count(r.nodes, "device")} had a config${r.without?.length ? `. None in ${r.without.join(", ")}` : ""}${r.read && exportShort(r.read) ? `. ${exportSaid(r.read)}` : ""}`; });
  const restore = (s) => confirm(`Apply config set "${s.name}"? The devices' startup configs are replaced; wipe and start a device to boot from it.`,
    () => act(say, () => lpost(labPath, "/configsets/apply", { name: s.name }), (r) => [`Applied to ${count(r.restored_nodes.length, "device")}`, ...(r.refused || [])].join(". ")), undefined, { ok: "Apply" });
  const del = (s) => confirm(`Delete config set "${s.name}"?`, () => act(say, () => lpost(labPath, "/configsets/delete", { name: s.name }), () => { comparison = null; if (compareA === s.name) compareA = ""; if (compareB === s.name) compareB = ""; load(); return "Config set deleted"; }));
  const rename = () => act(say, () => lpost(labPath, "/configsets/rename", { name: renaming, new_name: newName.trim() }),
    () => { if (compareA === renaming) compareA = newName.trim(); if (compareB === renaming) compareB = newName.trim(); renaming = ""; newName = ""; comparison = null; load(); return "Config set renamed"; });
  const compare = () => act(say, async () => {
    comparison = await lget(labPath, `/configsets/diff?a=${encodeURIComponent(compareA)}&b=${encodeURIComponent(compareB)}`);
  });
  const pushNow = (n) => act(say, () => lpost(labPath, "/configs/push", { node: n.node }), (r) => r.said ? `${n.name}: ${r.said}` : `Pushed ${count(r.lines, "line")} into ${n.name}${r.ok ? "" : ", but it did not return to a prompt"}`);
  const auto = (n) => act(say, () => lpost(labPath, "/configs/autopush", { node: n.node, enable: !n.auto }), () => { n.auto = !n.auto; return n.auto ? `${n.name}: pushed after each boot` : `${n.name}: no longer pushed after a boot`; });
  // its popup says what is lost, so its button does it: no second question. It takes a while: the popup closes and the app says how it ends
  const reset = () => onReset({ config_set: resetSet || undefined, start: resetStart });
  // Day-0 files: the generated startup configs, to read and change, then written to the devices that have none.
  let d0 = $state(null), d0on = $state({}), d0text = $state({}), addressing = $state(false), ospf = $state(false), p2p = $state(30), poolP = $state("10.255.0.0/16"), poolL = $state("10.10.0.0/16");
  const d0chosen = $derived(d0 ? d0.devices.filter((d) => d0on[d.node]) : []);
  // configs typed over the generated ones ask before they go: the popup, another tab, a new Preview (Duet C-409)
  const d0typed = () => !!d0 && d0.devices.some((d) => d0text[d.node] !== d.config);
  const d0discard = () => new Promise((done) => confirm("Discard the changes to these configs?", () => done(true), () => done(false), { ok: "Discard", danger: true }));
  $effect(() => { setGuard(d0typed() ? d0discard : null); return () => setGuard(null); });
  const d0plan = async () => (!d0typed() || await d0discard()) && act(say, async () => {
    const r = await lpost(labPath, "/day0/plan", { addressing, ospf: addressing && ospf, p2p, pools: { p2p: poolP.trim(), lan: poolL.trim() } });
    msg = null; d0 = r; d0on = Object.fromEntries(r.devices.map((d) => [d.node, true])); d0text = Object.fromEntries(r.devices.map((d) => [d.node, d.config]));
  });
  const d0csv = () => {
    const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([d0.csv], { type: "text/csv" })); a.download = "day0-plan.csv"; a.click(); URL.revokeObjectURL(a.href);
  };
  const d0apply = () => confirm(`Write startup configs to ${count(d0chosen.length, "device")}? Only devices with no startup config are changed; wipe and start a device to boot from it.`,
    () => act(say, () => lpost(labPath, "/day0/apply", { configs: d0chosen.map((d) => ({ node: d.node, data: d0text[d.node] })) }),
      (r) => { d0 = null; return `Startup configs written to ${count(r.written.length, "device")}`; }));
</script>

<div class="ad">
  {#if msg}<Message tone={msg.bad ? "bad" : "ok"}>{msg.text}</Message>{/if}
  {#if view !== "push" && skipped.length}<Message tone="bad">Could not read config sets: {skipped.join(", ")}</Message>{/if}
  {#if view === "configsets"}
    <form class="ad-line" onsubmit={(e) => { e.preventDefault(); if (name.trim() && !taken) saveSet(); }}>
      <Field label="Name of a new config set" id="cs-name" error={taken ? "A config set with this name exists already." : ""}><input id="cs-name" class="ds-input" bind:value={name} /></Field>
      <Field hint="Takes about a minute per device."><Switch label="Read the running configs first" bind:checked={exp} /></Field>
      <button class="ds-btn primary" disabled={!name.trim() || taken || saving}>{saving ? (exp ? "Reading the devices" : "Saving") : "Save set"}</button>
    </form>
    {#if !read}<Wait rows={3} />
    {:else if !sets.length}<Empty text="No config sets yet." />
    {:else}
      <table class="ds-table"><thead><tr><th>Config set</th><th>Saved</th><th class="num">Devices</th><th class="num">Size</th><td></td></tr></thead><tbody>
        {#each [...newSets, ...olderSets] as s (s.name)}
          <tr data-set={s.name}>
            {#if renaming === s.name}
              <td colspan="5"><form class="ad-row" onsubmit={(e) => { e.preventDefault(); rename(); }}><input class="ds-input" aria-label="New name" bind:value={newName} /><button class="ds-btn s primary" disabled={!newName.trim() || newName.trim() === s.name}>Rename</button><button type="button" class="ds-btn s" onclick={() => (renaming = "")}>Cancel</button></form></td>
            {:else}
              <td><b>{s.name}</b>{#if s.older}<span class="sub">From an older version: download, or choose it in Reset lab</span>{/if}</td><td class="muted">{when(s.created)}</td><td class="num">{s.nodes}</td><td class="num">{kb(s.bytes)}</td>
              <td class="acts">{#if !s.older}<button class="ds-btn s" onclick={() => restore(s)}>Apply</button><button class="ds-btn s" onclick={() => { renaming = s.name; newName = s.name; }}>Rename</button>{/if}<a class="ds-btn s" href={lurl(labPath, `/configsets/download?name=${encodeURIComponent(s.name)}`)}>Download</a>{#if !s.older}<button class="ds-btn s danger" onclick={() => del(s)}>Delete</button>{/if}</td>
            {/if}
          </tr>
        {/each}
      </tbody></table>
    {/if}
    {#if newSets.length > 1}
      <section class="ad-sec">
        <h3>Compare two sets</h3>
        <div class="ad-line">
          <Field label="Before" id="cs-a"><select id="cs-a" class="ds-select" bind:value={compareA} onchange={() => (comparison = null)}><option value="">Choose a set</option>{#each newSets as s}<option value={s.name}>{s.name}</option>{/each}</select></Field>
          <Field label="After" id="cs-b"><select id="cs-b" class="ds-select" bind:value={compareB} onchange={() => (comparison = null)}><option value="">Choose a set</option>{#each newSets as s}<option value={s.name}>{s.name}</option>{/each}</select></Field>
          <button class="ds-btn" disabled={!compareA || !compareB || compareA === compareB} onclick={compare}>Compare</button>
        </div>
        {#if comparison}
          {#each comparison.nodes as n (n.node)}
            <div class="one"><b>{n.name || "Unnamed device"}</b>
              {#if !n.in_a || !n.in_b}<span class="sub">Only in {n.in_a ? comparison.a : comparison.b}</span>{/if}
              {#if n.diff}<pre>{n.diff}</pre>{:else}<span class="sub">No difference</span>{/if}</div>
          {:else}<Empty text="Neither set holds a device." />{/each}
        {/if}
      </section>
    {/if}
  {:else if view === "day0"}
    <div class="ad-line">
      <Field><Switch label="Plan the addresses" bind:checked={addressing} /></Field>
      {#if addressing}<Field><Switch label="Route the whole lab (OSPF)" bind:checked={ospf} /></Field>{/if}
      <button class="ds-btn {d0 ? '' : 'primary'}" onclick={d0plan}><Eye size={16} />Preview</button>
    </div>
    {#if addressing}
      <div class="ad-line">
        <Field label="Between two devices" id="d0-size"><select id="d0-size" class="ds-select" bind:value={p2p}><option value={30}>/30 subnets</option><option value={31}>/31 subnets</option></select></Field>
        <Field label="Range for those cables" id="d0-p"><input id="d0-p" class="ds-input mono" bind:value={poolP} /></Field>
        <Field label="Range for networks" id="d0-l"><input id="d0-l" class="ds-input mono" bind:value={poolL} /></Field>
      </div>
    {/if}
    {#if d0}
      {#if d0.skipped.length || d0.notes.length}<p class="ad-note">{[...(d0.skipped.length ? [`Left as they are: ${d0.skipped.map((s) => `${s.name} (${s.reason})`).join("; ")}`] : []), ...d0.notes].join(". ")}</p>{/if}
      {#if d0.rows.some((r) => r.ip)}
        <div class="scroll"><table class="ds-table"><thead><tr><th>Device</th><th>Port</th><th>Address</th><th>Gateway</th></tr></thead>
          <tbody>{#each d0.rows.filter((r) => r.ip) as r}<tr><td>{r.device}</td><td>{r.port}</td><td class="mono">{r.ip}</td><td class="mono">{r.gateway || "–"}</td></tr>{/each}</tbody></table></div>
      {/if}
      {#each d0.devices as d (d.node)}
        <div class="one"><Switch label={d.name} bind:checked={d0on[d.node]} />
          {#if d0on[d.node]}<textarea class="ds-input mono" rows="8" spellcheck="false" aria-label={`Config for ${d.name}`} bind:value={d0text[d.node]}></textarea>{/if}</div>
      {:else}<Empty text="Every device has a startup config already, or is of a type twinax writes none for." />{/each}
      <div class="ad-row">
        <button class="ds-btn primary" disabled={!d0chosen.length} onclick={d0apply}>{`Write to ${count(d0chosen.length, "device")}`}</button>
        <button class="ds-btn" disabled={!d0.rows.length} onclick={d0csv}>Export the plan (CSV)</button>
      </div>
    {/if}
  {:else if view === "push"}
    {#if !read}<Wait rows={4} />
    {:else if !push.length}<Empty text="This lab has no devices." />
    {:else}
      <table class="ds-table"><thead><tr><th>Device</th><th>Type</th><th>After each boot</th><td></td></tr></thead><tbody>
        {#each push as n (n.node)}
          <tr data-push={n.node}><td><b>{n.name}</b></td><td class="muted">{templateLabel(n.template, devices, n.image)}</td>
            {#if n.has_config}<td><button type="button" class="ds-switch" role="switch" aria-checked={!!n.auto} aria-label={`Push to ${n.name} after each boot`} onclick={() => auto(n)}><span class="track"></span></button></td><td class="acts"><button class="ds-btn s" onclick={() => pushNow(n)}>Push now</button></td>
            {:else}<td class="muted" colspan="2">No saved config</td>{/if}</tr>
        {/each}
      </tbody></table>
    {/if}
  {:else}
    <div class="narrow">
      <p class="lost">Every device is stopped and wiped. What was not saved is lost.</p>
      <Field label="Config set" id="rs-set"><select id="rs-set" class="ds-select" bind:value={resetSet}><option value="">Keep the present startup configs</option>{#if newSets.length}<optgroup label="Config sets">{#each newSets as s}<option value={s.name}>{s.name}</option>{/each}</optgroup>{/if}{#if olderSets.length}<optgroup label="Older sets">{#each olderSets as s}<option value={s.name}>{s.name}</option>{/each}</optgroup>{/if}</select></Field>
      <Switch label="Start the devices afterwards" bind:checked={resetStart} />
      <button class="ds-btn danger" data-reset onclick={reset}>Reset lab</button>
    </div>
  {/if}
</div>

<style>
  .lost { margin: 0; }
  .one { display: flex; flex-direction: column; align-items: flex-start; gap: var(--sp-2); }
  .one textarea { width: 100%; height: auto; padding: var(--sp-2) var(--sp-3); font-size: var(--fs-sm); resize: vertical; }
  .one pre { width: 100%; max-height: 300px; margin: 0; padding: var(--sp-3); overflow: auto; border-radius: var(--r-ctl); background: var(--panel-2); font: var(--fs-sm)/1.5 var(--font-mono); }
  .scroll { max-height: 240px; overflow: auto; }
  .narrow { display: flex; flex-direction: column; align-items: flex-start; gap: var(--sp-4); } .narrow :global(.ds-field) { width: min(360px, 100%); }
</style>
