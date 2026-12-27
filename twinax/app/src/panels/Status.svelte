<script>
  // Server status: what the machines have and use, and every running device on them (any lab, any user).
  import Message from "../ds/Message.svelte";
  import Meter from "../ds/Meter.svelte";
  import Empty from "../ds/Empty.svelte";
  import Wait from "../ds/Wait.svelte";
  import { num, count, measured, machineState, KIND_LABEL, kindCount, kindLabel, templateLabel, NONE, UNKNOWN } from "../lib/format.js";
  import { labTitle } from "../lib/homedata.js";
  import { onMount } from "svelte";
  import { post } from "../lib/api.js";
  import { lget, peek, act, look, next, poll, dur, ago } from "./kit.js";

  let { view = "host", devices = [], confirm = () => {} } = $props();
  let s = $state(peek(null, "/status") || null), msg = $state(null);
  const say = (m) => (msg = next(msg, m));
  onMount(() => poll(() => look(say, async () => { s = await lget(null, "/status"); }), 3000));
  const gb = (mb) => `${(mb / 1024).toFixed(mb < 10240 ? 1 : 0)} GB`;
  const pc = (u, t) => (t ? Math.round((100 * (u || 0)) / t) : null);
  const meters = $derived(s ? [["Processor", s.cpu_pct, count(s.cpus, "core")], ["Memory", pc(s.mem_used_mb, s.mem_total_mb), `${gb(s.mem_used_mb)} of ${gb(s.mem_total_mb)}`],
    ...(s.swap_total_mb ? [["Swap", pc(s.swap_used_mb, s.swap_total_mb), `${gb(s.swap_used_mb)} of ${gb(s.swap_total_mb)}`]] : []),
    ["Disk", pc(s.disk_used_gb, s.disk_total_gb), `${s.disk_used_gb} GB of ${s.disk_total_gb} GB`]] : []);
  const kinds = $derived(s ? Object.keys(KIND_LABEL).filter((k) => s.counts[k]).map((k) => kindCount(k, s.counts[k])).join(", ") : "");
  const shared = (k) => (k?.enabled ? `Shared memory saves ${k.saved_mb} MB` : "Shared memory is off");
  const COLS = [["Device", (r) => r.name], ["Type", (r) => templateLabel(r.template, devices, r.image)], ["Lab", (r) => labOf(r)], ["Owner", (r) => r.owner], ["Machine", (r) => r.machine], ["CPU (%)", (r) => r.cpu_pct],
    ["RAM (MB)", (r) => r.ram_mb], ["RAM used (MB)", (r) => r.mem_mb], ["Disk (MB)", (r) => r.hdd_mb], ["Up for", (r) => (r.uptime_s == null ? "" : dur(r.uptime_s))]];
  const labOf = (r) => labTitle(r.lab);
  function csv() {
    const cell = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
    const text = [COLS.map(([h]) => cell(h)).join(",")].concat(s.running.map((r) => COLS.map(([, f]) => cell(f(r))).join(","))).join("\n");
    const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([text], { type: "text/csv" })); a.download = "running-devices.csv"; a.click(); URL.revokeObjectURL(a.href);
  }
  const stop = (r) => confirm(`Stop ${r.name || "this device"} in ${labOf(r)}?`, () => act(say, () => (r.tenant != null ? post("/manage/stop", { tenant: r.tenant, node: r.node, lab_id: r.lab_id })
    : post("/manage/cluster/stop", { member: r.member, lab_id: r.lab_id, node: r.node })), "Device stopped"));
</script>

<div class="ad">
  {#if msg}<Message tone={msg.bad ? "bad" : "ok"}>{msg.text}</Message>{/if}
  {#if !s}{#if !msg}<Wait />{/if}
  {:else if view === "host"}
    <section>
      <h3>{s.cluster ? "All machines together" : "This server"}</h3>
      <div class="meters">{#each meters as [label, pct, detail]}<Meter {label} value={pct} {detail} />{/each}</div>
      <p class="ad-note">{count(s.running.length, "device")} running{kinds ? `: ${kinds}` : ""}.{!s.cluster ? ` ${shared(s.ksm)}. Load ${(s.load || []).map((x) => num(x)).join(", ") || NONE}.` : ""} twinax lab {s.twinax}.</p>
      {#if !s.cluster && s.wall_note}<Message tone="warn">{s.wall_note}</Message>{/if}
      {#if !s.cluster && s.missing}<Message tone="warn">Some programs could not be installed on this server. The Machines page names them.</Message>{/if}
    </section>
    {#if s.cluster}
      <section class="ad-sec">
        <h3>Each machine</h3>
        <table class="ds-table"><thead><tr><th>Machine</th><th>State</th><th class="num">Devices</th><th class="num">CPU</th><th class="num">Memory</th><th class="num">Disk</th><th class="num">Load</th><th class="num">Shared memory saves</th></tr></thead><tbody>
          {#each s.cluster.machines as m (m.id)}
            <tr data-machine={m.id}><td><b>{m.master ? "This server" : m.name}</b></td>
              {#if m.answers ?? m.counted}
                <td><span class="ds-state {m.counted ? "run" : "off"}">{machineState(m.state)}</span></td><td class="num">{m.devices}</td><td class="num">{measured(m.cpu_pct, "%")}</td><td class="num">{measured(pc(m.ram_used_mb, m.ram_total_mb), "%")}</td><td class="num">{measured(pc(m.disk_used_gb, m.disk_total_gb), "%")}</td><td class="num">{num(m.load)}</td><td class="num">{m.ksm?.enabled ? `${m.ksm.saved_mb} MB` : NONE}</td>
              {:else}<td colspan="7"><span class="ds-state off">{machineState(m.state)}{m.last_seen ? `, last seen ${ago(m.last_seen)}` : ""}</span></td>{/if}</tr>
            {#if (m.answers ?? m.counted) && m.wall_note}<tr><td colspan="8"><Message tone="warn">{m.wall_note}</Message></td></tr>{/if}
            {#if (m.answers ?? m.counted) && m.missing}<tr><td colspan="8"><Message tone="warn">Some programs could not be installed on it. The Machines page names them.</Message></td></tr>{/if}
          {/each}
        </tbody></table>
      </section>
    {/if}
  {:else if !s.running.length}<Empty text="No devices are running." />
  {:else}
    <div class="ad-head"><p class="ad-note">{count(s.running.length, "device")} running, in every lab.</p><button class="ds-btn s" onclick={csv}>Export as CSV</button></div>
    <div class="scroll"><table class="ds-table"><thead><tr><th>Device</th><th>Lab</th><th>Owner</th>{#if s.cluster}<th>Machine</th>{/if}<th class="num">CPU</th><th class="num">RAM</th><th class="num">Disk</th><th class="num">Up for</th><td></td></tr></thead><tbody>
      {#each s.running as r (`${r.member || ""}-${r.lab_id || r.lab}-${r.node}`)}
        <tr><td><b>{r.name || "Unnamed device"}</b><span class="sub">{kindLabel(r.type)}</span></td><td class="muted">{labOf(r)}</td><td class="muted">{r.owner || UNKNOWN}</td>{#if s.cluster}<td class="muted">{r.machine}</td>{/if}
          <td class="num">{measured(r.cpu_pct, "%")}</td><td class="num">{measured(r.ram_mb || null, " MB")}</td><td class="num">{measured(r.hdd_mb, " MB")}</td><td class="num">{r.uptime_s == null ? NONE : dur(r.uptime_s)}</td>
          <td class="acts">{#if r.tenant != null || r.member}<button class="ds-btn s danger" onclick={() => stop(r)}>Stop</button>{/if}</td></tr>
      {/each}
    </tbody></table></div>
  {/if}
</div>

<style>
  .meters { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: var(--sp-4) var(--sp-6); margin-bottom: var(--sp-3); }
  .scroll { overflow-x: auto; }
</style>
