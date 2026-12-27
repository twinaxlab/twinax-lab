<script>
  // Schedule: a countdown for the lab, device groups that start and stop together, and timed or daily group actions.
  import Segmented from "../ds/Segmented.svelte";
  import Message from "../ds/Message.svelte";
  import Field from "../ds/Field.svelte";
  import Empty from "../ds/Empty.svelte";
  import Wait from "../ds/Wait.svelte";
  import LabTimer from "./LabTimer.svelte";
  import { untrack } from "svelte";
  import { lget, peek, lpost, when, act, look, next, poll } from "./kit.js";
  import { i_check as Check } from "../lib/lucide.js";

  let { view = "timer", labPath, go = () => {}, confirm = () => {} } = $props();
  const lab0 = untrack(() => labPath);           // the lab this panel opened on: its cached answers fill the first draw
  let lab = $state(peek(lab0, "/lab") || null), groups = $state(peek(lab0, "/groups") || null), sched = $state(peek(lab0, "/schedule") || null), msg = $state(null);
  let gname = $state(""), gnodes = $state([]), sg = $state(""), sa = $state("start"), daily = $state(false), sw = $state("30");
  const say = (m) => (msg = next(msg, m));
  const load = () => look(say, async () => {
    const [l, g, s] = await Promise.all(["/lab", "/groups", "/schedule"].map((p) => lget(labPath, p)));   // side by side: one wait, not three
    lab = l; groups = g; sched = s;
  });
  let clock = $state("");
  $effect(() => { if (daily) lget(null, "/schedule/clock").then((c) => (clock = c.now)).catch(() => {}); });
  $effect(() => { if (!sg && groups?.[0]) sg = groups[0].name; });
  $effect(() => { if (view !== "timer") return poll(load, 5000); });
  const nodeName = (id) => lab?.nodes.find((n) => n.id === id)?.name ?? "a deleted device";
  const pick = (id) => (gnodes = gnodes.includes(id) ? gnodes.filter((x) => x !== id) : [...gnodes, id]);
  const run = async (fn, ok) => { const r = await act(say, fn, ok); load(); return r; };
</script>

<div class="ad">
  {#if msg}<Message tone={msg.bad ? "bad" : "ok"}>{msg.text}</Message>{/if}
  {#if view === "timer"}
    <LabTimer {labPath} {say} />
  {:else if view === "groups"}
    {#if !groups}<Wait rows={3} />
    {:else if groups.length}
      <table class="ds-table"><thead><tr><th>Group</th><th>Devices</th><th class="num">Running</th><td></td></tr></thead><tbody>
        {#each groups as g (g.name)}
          <tr data-group={g.name}><td><b>{g.name}</b></td><td class="muted wide">{g.nodes.map(nodeName).join(", ")}</td><td class="num">{g.running} of {g.nodes.length}</td>
            <td class="acts"><button class="ds-btn s" onclick={() => run(() => lpost(labPath, "/groups/start", { name: g.name }), "Group started")}>Start</button><button class="ds-btn s" onclick={() => run(() => lpost(labPath, "/groups/stop", { name: g.name }), "Group stopped")}>Stop</button><button class="ds-btn s danger" onclick={() => confirm(`Delete the group "${g.name}"? Its devices stay.`, () => run(() => lpost(labPath, "/groups", { name: g.name, nodes: [] }), "Group deleted"))}>Delete</button></td></tr>
        {/each}
      </tbody></table>
    {:else}<Empty text="No groups yet." />{/if}
    <section class="ad-sec">
      <h3>New group</h3>
      <div class="ad-line"><Field label="Name" id="tm-g"><input id="tm-g" class="ds-input" bind:value={gname} /></Field></div>
      <div class="picks" role="group" aria-label="Devices of the group">{#each lab?.nodes || [] as n (n.id)}{@const on = gnodes.includes(n.id)}<button class="ds-btn s pk" class:on aria-pressed={on} onclick={() => pick(n.id)}>{#if on}<Check size={16} />{/if}{n.name}</button>{/each}</div>
      <div><button class="ds-btn primary" disabled={!gname.trim() || !gnodes.length} onclick={() => run(() => lpost(labPath, "/groups", { name: gname.trim(), nodes: gnodes }), () => { gname = ""; gnodes = []; return "Group saved"; })}>Save group</button></div>
    </section>
  {:else if !groups || !sched}<Wait rows={3} />
  {:else if !groups.length}<Empty text="No device groups yet." action="Make a group" onaction={() => go("groups")} />
  {:else}
    <div class="ad-line">
      <div class="ds-field"><span>Do</span><Segmented label="Do" bind:value={sa} options={[{ value: "start", label: "Start" }, { value: "stop", label: "Stop" }]} /></div>
      <Field label="Group" id="tm-sg"><select id="tm-sg" class="ds-select" bind:value={sg}>{#each groups as g}<option>{g.name}</option>{/each}</select></Field>
      <div class="ds-field"><span>When</span><Segmented label="When" value={daily} options={[{ value: false, label: "Once" }, { value: true, label: "Every day" }]} onchange={(v) => { daily = v; sw = v ? "18:30" : "30"; }} /></div>
      <div class="short">{#if daily}<Field label={clock ? `At (server time, now ${clock})` : "At (server time)"} id="tm-sw"><input id="tm-sw" class="ds-input" type="time" bind:value={sw} /></Field>{:else}<Field label="In (minutes)" id="tm-sw"><input id="tm-sw" class="ds-input" type="number" min="1" bind:value={sw} /></Field>{/if}</div>
      <button class="ds-btn primary" disabled={!sw} onclick={() => run(() => lpost(labPath, "/schedule", { group: sg, action: sa, ...(daily ? { daily_at: sw } : { in_minutes: +sw }) }), "Scheduled")}>Add</button>
    </div>
    {#if sched.length}
      <table class="ds-table"><thead><tr><th>What</th><th>When</th><td></td></tr></thead><tbody>
        {#each sched as e (e.id)}<tr><td><b>{e.action === "start" ? "Start" : "Stop"} {e.group}</b></td><td class="muted">{e.repeat === "daily" ? `Every day at ${e.daily_at}` : when(e.at)}</td><td class="acts"><button class="ds-btn s danger" onclick={() => run(() => lpost(labPath, "/schedule/delete", { id: e.id }), "Removed")}>Remove</button></td></tr>{/each}
      </tbody></table>
    {:else}<Empty text="Nothing scheduled." />{/if}
  {/if}
</div>

<style>
  .short :global(.ds-input) { width: 110px; }
  .picks { display: flex; flex-wrap: wrap; gap: var(--sp-2); }
  .wide { white-space: normal; padding-top: var(--sp-2); padding-bottom: var(--sp-2); }
</style>
