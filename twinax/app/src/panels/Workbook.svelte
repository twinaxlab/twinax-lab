<script>
  // Checks: a workbook of tasks; each task can carry checks (run a command on a device, expect some text in the answer).
  // Edited visually; running it scores every task.
  import Segmented from "../ds/Segmented.svelte";
  import Message from "../ds/Message.svelte";
  import LabTimer from "./LabTimer.svelte";
  import { onMount, untrack } from "svelte";
  import { lget, peek, lpost, lurl, act, next } from "./kit.js";
  import { asking } from "../lib/desktop.js";
  import { count, codeSpans } from "../lib/format.js";
  import Dialog from "../ds/Dialog.svelte";
  import Field from "../ds/Field.svelte";
  import Empty from "../ds/Empty.svelte";
  import Wait from "../ds/Wait.svelte";
  import Meter from "../ds/Meter.svelte";
  import { i_circle_check as CheckCircle } from "../lib/lucide.js";
  import { i_circle_x as XCircle } from "../lib/lucide.js";

  let { view = "workbook", labPath, confirm = () => {}, setGuard = () => {} } = $props();   // view: workbook (the tasks) | checks | experiments
  const lab0 = untrack(() => labPath);           // the lab this panel opened on: its cached answers fill the first draw
  // Validation checks (ping / command / port), run on the server as one background job with progress.
  let checks = $state(peek(lab0, "/checks")?.checks || []), cres = $state({}), runs = $state([]), job = $state({ running: false }), form = $state(null), open = $state({}), addrs = $state({});
  const KIND = { ping: "Ping", command: "Command", port: "Port" };
  const kindWord = { ping: ["Must reach", "Must not reach"], command: ["Must match", "Must not match"], port: ["Must be open", "Must be closed"] };
  const hints = $derived(Object.entries(addrs).flatMap(([id, ifs]) => Object.values(ifs).flatMap((i) => [...(i.ipv4 || []), ...(i.ipv6 || [])].map((ip) => ({ ip, name: nodeName(id) })))));
  async function loadChecks() {
    try {
      const [l, r] = await Promise.all([lget(labPath, "/checks"), lget(labPath, "/checks/results")]);
      got.checks = true; checks = l.checks; cres = r.results; runs = r.runs; job = r.job;
    } catch (e) { say({ bad: true, text: e.message }); }
    lget(labPath, "/lab/addrs").then((a) => (addrs = a)).catch(() => {});
  }
  async function refreshRun() {
    try { const r = await lget(labPath, "/checks/results"); cres = r.results; runs = r.runs; job = r.job; } catch {}
  }
  $effect(() => {
    if (!job.running) return;
    const t = setInterval(refreshRun, 1200);
    return () => clearInterval(t);
  });
  async function runChecks(ids) {
    const r = await act(say, () => lpost(labPath, "/checks/run", ids ? { ids } : {}));
    if (r) refreshRun();
  }
  // one item changed in the list as the server has it now: a list read earlier, or never, wiped what others added (Duet C-407)
  const inList = (list, item) => (item.id && list.some((x) => x.id === item.id) ? list.map((x) => (x.id === item.id ? item : x)) : [...list, item]);
  async function saveChecks(change, done = "Check saved") {
    const r = await act(say, async () => { const now = await lget(labPath, "/checks"); return lpost(labPath, "/checks/save", { checks: change(now.checks), rev: now.rev }); }, done);
    if (r) { checks = r.checks; form = null; }
  }
  const newCheck = () => ({ kind: "ping", node: nodes[0]?.id ?? 1, name: "", target: "", count: 4, min_replies: 1, port: 22, command: "", match: "", expect: "pass" });
  const submit = () => {
    const f = { ...form, node: +form.node };
    saveChecks((list) => inList(list, f));
  };
  const removeCheck = (c) => confirm(`Remove the check "${label(c)}"?`, () => saveChecks((list) => list.filter((x) => x.id !== c.id), "Check removed"));
  const label = (c) => c.name || (c.kind === "ping" ? `Ping ${c.target}` : c.kind === "port" ? `${c.target}:${c.port}` : c.command);
  const stats = $derived({ pass: checks.filter((c) => cres[c.id]?.pass).length, fail: checks.filter((c) => cres[c.id] && !cres[c.id].pass).length });
  // Experiments: named probes run before and after a fault, shown side by side (server: experiments.py).
  let exps = $state(peek(lab0, "/experiments")?.experiments || []), ejob = $state(peek(lab0, "/experiments")?.job || { running: false }), eform = $state(null), rview = $state(null), eruns = $state([]), rsel = $state(0), profiles = $state([]), labLinks = $state(peek(lab0, "/lab")?.links || []);
  const FAULTS = [["", "No fault"], ["impairment", "Cable quality"], ["suspend_link", "Stop traffic"], ["stop_device", "Stop a device"]];
  const faultWord = (f) => (!f ? "no fault" : f.kind === "impairment" ? `${f.profile} on ${count(f.links.length, "cable")}` : f.kind === "suspend_link" ? `traffic stopped on ${count(f.links.length, "cable")}` : `${nodeName(f.node)} stopped`);
  const linkKey = (l) => `${l.node}:${l.iface}`;
  const linkText = (l) => `${l.node_name} ${l.iface_name || `port ${l.iface}`}${l.network_name ? ` to ${l.network_name}` : ""}`;
  async function loadExps() {
    try { const r = await lget(labPath, "/experiments"); got.experiments = true; exps = r.experiments; ejob = r.job; } catch (e) { say({ bad: true, text: e.message }); }
    lget(labPath, "/impairments").then((r) => (profiles = [...r.presets, ...r.profiles])).catch(() => {});
    lget(labPath, "/lab").then((r) => { nodes = r.nodes; labLinks = r.links; }).catch(() => {});
  }
  async function loadRuns(id) {
    try { const r = await lget(labPath, `/experiments/results?id=${encodeURIComponent(id)}`); eruns = r.results; ejob = r.job; } catch {}
  }
  async function refreshExp() {
    try { const r = await lget(labPath, "/experiments"); exps = r.experiments; ejob = r.job; } catch {}
    if (rview) await loadRuns(rview.id);
  }
  $effect(() => {
    if (!ejob.running) return;
    const t = setInterval(refreshExp, 1200);
    return () => clearInterval(t);
  });
  const newProbe = (kind) => ({ kind, node: nodes[0]?.id ?? 1, to_node: nodes[1]?.id ?? nodes[0]?.id ?? 1, target: "", count: 10, seconds: 5 });
  const newExp = () => ({ name: "", probes: [newProbe("ping")], fault: { kind: "", profile: "Lossy WAN (5%)", links: [], node: nodes[0]?.id ?? 1 } });
  function editExp(e) {
    eform = { ...JSON.parse(JSON.stringify(e)), fault: { kind: "", profile: "Lossy WAN (5%)", links: [], node: nodes[0]?.id ?? 1, ...(e.fault || {}) } };
  }
  const toggleLink = (l) => {
    const f = eform.fault, k = linkKey(l);
    f.links = f.links.some((x) => linkKey(x) === k) ? f.links.filter((x) => linkKey(x) !== k) : [...f.links, { node: l.node, iface: l.iface }];
  };
  async function saveExps(change) {
    const r = await act(say, async () => { const now = await lget(labPath, "/experiments"); return lpost(labPath, "/experiments/save", { experiments: change(now.experiments), rev: now.rev }); }, "Experiments saved");
    if (r) { exps = r.experiments; eform = null; }
  }
  function submitExp() {
    const f = eform.fault, k = f.kind;
    const e = { ...eform, probes: eform.probes.map((p) => ({ ...p, node: +p.node, to_node: +p.to_node, count: +p.count, seconds: +p.seconds })),
      fault: !k ? null : k === "stop_device" ? { kind: k, node: +f.node } : k === "suspend_link" ? { kind: k, links: f.links } : { kind: k, profile: f.profile, links: f.links } };
    saveExps((list) => inList(list, e));
  }
  const removeExp = (e) => confirm(`Remove the experiment "${e.name}"?`, () => saveExps((list) => list.filter((x) => x.id !== e.id)));
  async function runExp(e) {
    const r = await act(say, () => lpost(labPath, "/experiments/run", { id: e.id }));
    if (r) { await openRes(e); refreshExp(); }
  }
  const cancelExp = () => act(say, () => lpost(labPath, "/experiments/cancel", {}), "Stopping after this probe");
  async function openRes(e) { rview = e; eruns = []; rsel = 0; await loadRuns(e.id); rsel = Math.max(0, eruns.length - 1); }
  const probeText = (p) => (p.kind === "ping" ? `Ping ${nodeName(p.node)} to ${p.target}` : p.kind === "iperf" ? `Throughput ${nodeName(p.node)} to ${nodeName(p.to_node)}` : "The lab's checks");
  const ranWords = (m) => String(m).replace(/^finished/, "The last run finished").replace(/^cancelled/, "The last run was stopped").replace(/([^.])$/, "$1.");
  const num1 = (v) => (v == null ? "–" : +(+v).toFixed(1));
  function fmt(kind, r) {
    if (!r) return "–";
    if (r.skipped) return `skipped: ${r.reason}`;
    if (!r.ok) return r.error;
    const m = r.metrics;
    return kind === "ping" ? `${num1(m.avg_ms)} ms, loss ${num1(m.loss_pct)} %${m.jitter_ms != null ? `, jitter ${num1(m.jitter_ms)} ms` : ""}` : kind === "iperf" ? `${num1(m.mbps)} Mbit/s` : `${m.passed} of ${m.total} pass`;
  }
  // The numbers worth a bar chart: [label, unit, before, after]
  function bars(kind, a, b) {
    const get = (r, k) => (r?.ok && r.metrics ? r.metrics[k] : null);
    const rows = kind === "ping" ? [["Latency", "ms", "avg_ms"], ["Loss", "%", "loss_pct"], ["Jitter", "ms", "jitter_ms"]] : kind === "iperf" ? [["Throughput", "Mbit/s", "mbps"]] : [["Checks failed", "", "failed"]];
    return rows.map(([l, u, k]) => [l, u, get(a, k), get(b, k)]).filter((r) => r[2] != null || r[3] != null);
  }
  let wb = $state(peek(lab0, "/workbook") || { tasks: [] }), nodes = $state(peek(lab0, "/lab")?.nodes || []), res = $state({}), score = $state(null), msg = $state(null), edit = $state(null), running = $state(false);
  const say = (m) => (msg = next(msg, m));
  $effect(() => { view; msg = null; });                       // what was said on one tab is not the next one's
  let got = $state({ workbook: !!peek(lab0, "/workbook"), checks: !!peek(lab0, "/checks"), experiments: !!peek(lab0, "/experiments") });   // read once: only then "none yet" is true
  async function load() {
    lget(labPath, "/workbook").then((w) => { wb = w; got.workbook = true; }).catch((e) => say({ bad: true, text: e.message }));
    lget(labPath, "/lab").then((d) => (nodes = d.nodes)).catch((e) => say({ bad: true, text: e.message }));
  }
  onMount(() => { load(); loadChecks(); loadExps(); });
  const gradable = $derived(wb.tasks.some((t) => t.checks?.length));
  async function runAll() {
    running = true;
    const r = await act(say, () => lpost(labPath, "/workbook/run", {}));
    running = false;
    if (r) { res = Object.fromEntries(r.tasks.map((t) => [t.id, t])); score = r; }
  }
  let opened = "", rev = null;                                          // what the editor opened with: Escape asks only when it differs
  const startEdit = () => { rev = wb.rev; edit = JSON.parse(JSON.stringify(wb.tasks)).map((t) => ({ ...t, checks: t.checks || [] })); opened = JSON.stringify(edit); };
  const changed = () => JSON.stringify(edit) !== opened;
  const discard = (what) => new Promise((done) => confirm(`Discard the changes to ${what}?`, () => done(true), () => done(false), { ok: "Discard", danger: true }));
  // the same for a check and an experiment being typed (Duet C-409)
  let typed = "";
  $effect(() => { const f = eform || form; typed = untrack(() => JSON.stringify(f)); });
  const leave = async (f, what, close) => { if (JSON.stringify(f) === typed || await discard(what)) close(); };
  const closeExp = () => leave(eform, "this experiment", () => (eform = null)), closeCheck = () => leave(form, "this check", () => (form = null));
  // a reload or a closed tab asks too: an exercise is the longest text of the product (Duet C-408)
  $effect(() => {
    if (!edit || !changed()) return;
    const warn = (e) => { if (!asking()) e.preventDefault(); };       // (the desktop window's own buttons, V-45)
    addEventListener("beforeunload", warn);
    return () => removeEventListener("beforeunload", warn);
  });
  // Escape or a click outside while the editor holds typed text asks first (as Lab details does); no guard otherwise
  $effect(() => {
    setGuard(edit && changed() ? () => discard("the workbook") : null);
    return () => setGuard(null);
  });
  async function save() {
    const tasks = edit.map((t, i) => ({ id: t.id || `t${i + 1}`, title: t.title, text: t.text, checks: t.checks.filter((k) => k.command).map((k) => ({ ...k, node: +k.node })) }));
    try { await lpost(labPath, "/workbook", { tasks, rev }); edit = null; say({ text: "Workbook saved" }); load(); }
    catch (e) {
      if (e.code !== 409 || rev == null) { say({ bad: true, text: e.message }); return; }
      confirm("Somebody changed this workbook while you were writing. Replace it with yours?", () => { rev = null; save(); }, () => {}, { ok: "Replace", danger: true });
    }
  }
  const nodeName = (id) => nodes.find((n) => n.id === +id)?.name ?? "a deleted device";
</script>

{#snippet verdict(pass)}{#if pass}<span class="st ok"><CheckCircle size={16} />Pass</span>{:else}<span class="st bad"><XCircle size={16} />Fail</span>{/if}{/snippet}

<div class="ad">
  {#if msg}<Message tone={msg.bad ? "bad" : "ok"}>{msg.text}</Message>{/if}
  {#if view === "experiments"}
    {#if exps.length}
      <div class="ad-head"><p class="ad-note">{ejob.last && !ejob.running ? ranWords(ejob.last.message) : ""}</p><button class="ds-btn" onclick={() => (eform = newExp())}>New experiment</button></div>
      {#if ejob.running}<div class="prog"><Meter label={ejob.step || "Starting"} value={ejob.total ? Math.round((100 * (ejob.done || 0)) / ejob.total) : 0} /><button class="ds-btn s" onclick={cancelExp}>Stop</button></div>{/if}
      <table class="ds-table"><thead><tr><th>Experiment</th><th>Fault</th><th class="num">Measurements</th><td></td></tr></thead><tbody>
        {#each exps as e (e.id)}<tr data-exp={e.id}><td><b>{e.name}</b></td><td class="muted">{faultWord(e.fault).replace(/^./, (c) => c.toUpperCase())}</td><td class="num">{e.probes.length}</td>
          <td class="acts"><button class="ds-btn s" disabled={ejob.running} onclick={() => runExp(e)}>Run</button><button class="ds-btn s" onclick={() => openRes(e)}>Results</button><button class="ds-btn s" onclick={() => editExp(e)}>Edit</button><button class="ds-btn s danger" disabled={ejob.running} onclick={() => removeExp(e)}>Remove</button></td></tr>{/each}
      </tbody></table>
    {:else if !got.experiments}<Wait rows={3} />
    {:else}<Empty text="No experiments yet." action="New experiment" onaction={() => (eform = newExp())} />{/if}
    {#if eform}
      <Dialog open title={eform.id ? "Edit experiment" : "New experiment"} size="m" data-dialog="experiment" onclose={closeExp}>
        <div class="dlg">{#if msg?.bad}<Message tone="bad">{msg.text}</Message>{/if}
          <Field label="Name" id="ex-name"><input id="ex-name" class="ds-input" bind:value={eform.name} /></Field>
          <datalist id="exp-ips">{#each hints as h}<option value={h.ip}>{h.name}</option>{/each}</datalist>
          <div class="ds-field"><span>What to measure</span>
            {#each eform.probes as p, i}
              <div class="probe"><b>{p.kind === "ping" ? "Ping" : p.kind === "iperf" ? "Throughput" : "The lab's checks"}</b>
                {#if p.kind !== "checks"}
                  <select class="ds-select" bind:value={p.node} aria-label="From">{#each nodes as n}<option value={n.id}>{n.name}</option>{/each}</select><span>to</span>
                  {#if p.kind === "iperf"}<select class="ds-select" bind:value={p.to_node} aria-label="To">{#each nodes as n}<option value={n.id}>{n.name}</option>{/each}</select>{/if}
                  <input list="exp-ips" class="ds-input ip" bind:value={p.target} aria-label="Address" placeholder={p.kind === "iperf" ? "Its address" : "Address"} />
                  {#if p.kind === "ping"}<input type="number" min="1" max="200" class="ds-input sm" bind:value={p.count} aria-label="Packets" /><span>packets</span>{:else}<input type="number" min="1" max="30" class="ds-input sm" bind:value={p.seconds} aria-label="Seconds" /><span>seconds</span>{/if}
                {/if}
                <button class="ds-btn s end" onclick={() => eform.probes.splice(i, 1)}>Remove</button></div>
            {/each}
            <div class="ad-row">{#each [["ping", "Add a ping"], ["iperf", "Add a throughput test"], ["checks", "Add the lab's checks"]] as [k, t]}<button class="ds-btn s" disabled={k === "checks" && eform.probes.some((p) => p.kind === "checks")} onclick={() => eform.probes.push(newProbe(k))}>{t}</button>{/each}</div></div>
          <div class="ds-field"><span>Fault</span><div><Segmented label="Fault" bind:value={eform.fault.kind} options={FAULTS.map(([value, label]) => ({ value, label }))} /></div></div>
          {#if eform.fault.kind === "impairment"}<Field label="Cable quality" id="ex-prof"><select id="ex-prof" class="ds-select" bind:value={eform.fault.profile}>{#each profiles as p}<option value={p.name}>{p.name}{p.description ? `: ${p.description}` : ""}</option>{/each}</select></Field>{/if}
          {#if eform.fault.kind === "stop_device"}<Field label="Device to stop" id="ex-dev"><select id="ex-dev" class="ds-select" bind:value={eform.fault.node}>{#each nodes as n}<option value={n.id}>{n.name}</option>{/each}</select></Field>
          {:else if eform.fault.kind}
            <div class="ds-field"><span>On these cables</span><div class="links">{#each labLinks.filter((l) => l.live) as l (linkKey(l))}<label class="lk"><input type="checkbox" checked={eform.fault.links.some((x) => linkKey(x) === linkKey(l))} onchange={() => toggleLink(l)} />{linkText(l)}</label>
              {:else}<span>No cable carries traffic now. Start the devices first.</span>{/each}</div></div>
          {/if}
        </div>
        {#snippet footer()}<button class="ds-btn" onclick={closeExp}>Cancel</button><button class="ds-btn primary" disabled={!eform.name.trim() || !eform.probes.length || eform.probes.some((p) => p.kind !== "checks" && !String(p.target || "").trim())} onclick={submitExp}>Save experiment</button>{/snippet}
      </Dialog>
    {/if}
    {#if rview}
      {@const run = eruns[rsel]}
      <Dialog open title={`Results: ${rview.name}`} size="l" data-dialog="experiment-runs" onclose={() => (rview = null)}>
        <div class="dlg">
          {#if eruns.length > 1}<div class="ad-head"><Segmented label="Run" bind:value={rsel} options={eruns.map((r, i) => ({ value: i, label: new Date(r.ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) }))} /></div>{/if}
          {#if run}
            <Message tone={run.status === "failed" || run.restored === false ? "bad" : "neutral"}>{[run.status === "running" ? "Running" : run.status === "done" ? "Done" : run.status === "cancelled" ? "Stopped" : "Failed", run.compare?.summary, run.error, run.restored === true ? "Fault undone" : run.restored === false ? `The fault could not be undone: ${run.restore_errors.join("; ")}` : ""].filter(Boolean).join(". ")}</Message>
            <table class="ds-table"><thead><tr><th>Measurement</th><th>Before</th><th>With the fault ({faultWord(rview.fault)})</th><th>Change</th></tr></thead><tbody>
              {#each rview.probes as p (p.id)}<tr><td>{run.labels[p.id] || probeText(p)}</td><td>{fmt(p.kind, run.baseline?.probes[p.id])}</td><td>{fmt(p.kind, run.after?.probes[p.id])}</td><td><b>{run.compare?.probes[p.id]?.text || "–"}</b></td></tr>{/each}</tbody></table>
            {#if run.baseline}
              {#each rview.probes as p (p.id)}
                {#each bars(p.kind, run.baseline.probes[p.id], run.after?.probes[p.id]) as [label, unit, a, b]}
                  {@const top = Math.max(a ?? 0, b ?? 0, 0.0001)}
                  <div class="chart"><span>{run.labels[p.id] || probeText(p)}: {label.toLowerCase()}, before and with the fault</span>
                    <svg viewBox="0 0 300 34" role="img" aria-label="{label}: before {num1(a)} {unit}, with the fault {num1(b)} {unit}">
                      <rect x="0" y="2" width={(240 * (a ?? 0)) / top} height="13" class="b0" /><text x={(240 * (a ?? 0)) / top + 5} y="12">{num1(a)} {unit}</text>
                      <rect x="0" y="19" width={(240 * (b ?? 0)) / top} height="13" class="b1" /><text x={(240 * (b ?? 0)) / top + 5} y="29">{num1(b)} {unit}</text>
                    </svg></div>
                {/each}
              {/each}
            {/if}
          {:else}<Empty text="It has not run yet." />{/if}
        </div>
        {#snippet footer()}<a class="ds-btn" href={lurl(labPath, `/experiments/export?id=${encodeURIComponent(rview.id)}&format=csv`)}>Export as CSV</a><a class="ds-btn" href={lurl(labPath, `/experiments/export?id=${encodeURIComponent(rview.id)}&format=json`)}>Export as JSON</a>{/snippet}
      </Dialog>
    {/if}
  {:else if view === "checks"}
    {#if checks.length}
      <div class="ad-head"><p class="ad-note">{job.running ? `Running ${job.done ?? 0} of ${job.total ?? checks.length}` : stats.pass + stats.fail ? `${stats.pass} of ${stats.pass + stats.fail} pass` : "Not run yet"}</p>
        <div class="ad-row"><button class="ds-btn" onclick={() => (form = newCheck())}>Add a check</button><button class="ds-btn primary" disabled={job.running} onclick={() => runChecks()}>{job.running ? "Running" : "Run all"}</button></div></div>
      {#if job.running}<Meter label="Progress" value={job.total ? Math.round((100 * (job.done || 0)) / job.total) : 0} />{/if}
      {#if runs.length > 1}
        <div class="strip" role="img" aria-label={`Of the last ${runs.length} runs, ${runs.filter((r) => !r.failed).length} passed whole`}>
          {#each runs as r}<span class="cell" class:bad={r.failed} title="{new Date(r.ts * 1000).toLocaleString()}: {r.passed} of {r.total} passed"><i style="height:{r.total ? Math.max(8, (100 * r.passed) / r.total) : 8}%"></i></span>{/each}
        </div>
      {/if}
      <table class="ds-table"><thead><tr><th>Check</th><th>On</th><th>Expected</th><th>Last result</th><td></td></tr></thead><tbody>
        {#each checks as c (c.id)}
          {@const r = cres[c.id]}
          <tr data-check={c.id}><td><b>{label(c)}</b></td><td class="muted">{nodeName(c.node)}</td><td class="muted">{kindWord[c.kind][c.expect === "fail" ? 1 : 0]}{c.kind === "ping" ? ` ${c.target}` : c.kind === "port" ? `: ${c.target} port ${c.port}` : ` “${c.match}”`}</td>
            <td>{#if r}<button class="ds-name res" aria-expanded={!!open[c.id]} onclick={() => (open[c.id] = !open[c.id])}>{@render verdict(r.pass)}</button>{:else}<span class="muted">–</span>{/if}</td>
            <td class="acts"><button class="ds-btn s" disabled={job.running} onclick={() => runChecks([c.id])}>Run</button><button class="ds-btn s" onclick={() => (form = { ...c })}>Edit</button><button class="ds-btn s danger" onclick={() => removeCheck(c)}>Remove</button></td></tr>
          {#if r && open[c.id]}<tr class="ev"><td colspan="5"><span class="sub">{[r.detail, r.error, `took ${r.duration_s} s`, new Date(r.ts * 1000).toLocaleString()].filter(Boolean).join(", ")}</span><pre>{r.evidence || r.error || "It answered nothing."}</pre></td></tr>{/if}
        {/each}
      </tbody></table>
    {:else if !got.checks}<Wait rows={3} />
    {:else}<Empty text="No checks yet." action="Add a check" onaction={() => (form = newCheck())} />{/if}
    {#if form}
      <Dialog open title={form.id ? "Edit check" : "New check"} size="s" data-dialog="check" onclose={closeCheck}>
        <div class="dlg">{#if msg?.bad}<Message tone="bad">{msg.text}</Message>{/if}
          <Segmented label="Kind of check" bind:value={form.kind} options={Object.entries(KIND).map(([value, label]) => ({ value, label }))} />
          <Field label="Name (optional)" id="ck-name"><input id="ck-name" class="ds-input" bind:value={form.name} /></Field>
          <Field label="Run on" id="ck-node"><select id="ck-node" class="ds-select" bind:value={form.node}>{#each nodes as n}<option value={n.id}>{n.name}</option>{/each}</select></Field>
          {#if form.kind === "command"}
            <Field label="Command that only reads" id="ck-cmd"><input id="ck-cmd" class="ds-input mono" bind:value={form.command} placeholder="show ip ospf neighbor" /></Field>
            <Field label="Text to look for" id="ck-match" hint="A word, or a regular expression."><input id="ck-match" class="ds-input mono" bind:value={form.match} placeholder="FULL" /></Field>
          {:else}
            <Field label={form.kind === "ping" ? "Address to ping" : "Address"} id="ck-ip"><input id="ck-ip" class="ds-input mono" list="chk-ips" bind:value={form.target} placeholder="10.0.0.2" /></Field>
            <datalist id="chk-ips">{#each hints as h}<option value={h.ip}>{h.name}</option>{/each}</datalist>
            {#if form.kind === "ping"}
              <div class="pair"><Field label="Packets" id="ck-n"><input id="ck-n" class="ds-input" type="number" min="1" max="20" bind:value={form.count} /></Field>
                <Field label="Replies needed" id="ck-r"><input id="ck-r" class="ds-input" type="number" min="1" max="20" bind:value={form.min_replies} /></Field></div>
            {:else}<Field label="TCP port" id="ck-p"><input id="ck-p" class="ds-input" type="number" min="1" max="65535" bind:value={form.port} /></Field>{/if}
          {/if}
          <Segmented label="Expected" bind:value={form.expect} options={["pass", "fail"].map((value, i) => ({ value, label: kindWord[form.kind][i] }))} />
        </div>
        {#snippet footer()}<button class="ds-btn" onclick={closeCheck}>Cancel</button><button class="ds-btn primary" disabled={!String((form.kind === "command" ? form.command : form.target) || "").trim()} onclick={submit}>Save check</button>{/snippet}
      </Dialog>
    {/if}
  {:else if edit}
    <div class="ad-head"><span></span>
      <div class="ad-row"><button class="ds-btn" onclick={async () => { if (!changed() || await discard("the workbook")) edit = null; }}>Cancel</button><button class="ds-btn primary" onclick={save}>Save workbook</button></div></div>
    {#each edit as t, i}
      <section class="task" data-task={i + 1}>
        <div class="ad-head"><h3>Task {i + 1}</h3><button class="ds-btn s danger" onclick={() => edit.splice(i, 1)}>Remove task</button></div>
        <Field label="Title" id="wb-t{i}"><input id="wb-t{i}" class="ds-input" bind:value={t.title} /></Field>
        <Field label="What to do" id="wb-x{i}"><textarea id="wb-x{i}" rows="3" bind:value={t.text}></textarea></Field>
        {#each t.checks as k, j}
          <div class="probe">
            <select class="ds-select" aria-label="Device" bind:value={k.node}>{#each nodes as n}<option value={n.id}>{n.name}</option>{/each}</select>
            <input class="ds-input mono cmd" aria-label="Command" bind:value={k.command} placeholder="show ip route" />
            <input class="ds-input exp" aria-label="Text the answer must hold" bind:value={k.expect} placeholder="Text the answer must hold" />
            <button class="ds-btn s" onclick={() => t.checks.splice(j, 1)}>Remove</button>
          </div>
        {/each}
        <div><button class="ds-btn s" onclick={() => t.checks.push({ node: nodes[0]?.id ?? 1, command: "", expect: "" })}>Add a check</button></div>
      </section>
    {/each}
    <div><button class="ds-btn" onclick={() => edit.push({ title: "", text: "", checks: [] })}>Add a task</button></div>
  {:else if wb.tasks.length}
    <div class="ad-head"><p class="ad-note">{score ? `${score.passed} of ${score.total} tasks pass` : count(wb.tasks.length, "task")}</p>
      <div class="ad-row"><button class="ds-btn" onclick={startEdit}>Edit</button><button class="ds-btn primary" disabled={running || !gradable} title={gradable ? "" : "No task has a check yet: add one with Edit"} onclick={runAll}>{running ? "Running" : "Check my work"}</button></div></div>
    <LabTimer {labPath} {say} line />
    <ol class="tasks">
      {#each wb.tasks as t, i (t.id)}
        {@const r = res[t.id]}
        <li><div class="ad-head"><h3>{i + 1}. {t.title || "Untitled"}</h3>{#if r && r.pass != null}{@render verdict(r.pass)}{:else if !t.checks?.length}<span class="sub">No checks</span>{/if}</div>
          {#if t.text}<p class="tx">{#each codeSpans(t.text) as p}{#if p.code}<code>{p.s}</code>{:else}{p.s}{/if}{/each}</p>{/if}
          {#each r?.results || [] as x}<div class="rx">{@render verdict(x.pass)}<span>{nodeName(x.node)}: {x.name}{x.error ? `, ${x.error}` : ""}</span></div>{/each}</li>
      {/each}
    </ol>
  {:else if !got.workbook}<Wait rows={3} />
  {:else}<Empty text="No tasks yet." action="Write the first task" onaction={() => { startEdit(); edit.push({ title: "", text: "", checks: [] }); }} />{/if}
</div>

<style>
  .dlg { display: flex; flex-direction: column; gap: var(--sp-4); } .dlg .mono { font-family: var(--font-mono); } .pair { display: grid; grid-template-columns: 1fr 1fr; gap: var(--sp-4); }
  .prog { display: flex; align-items: center; gap: var(--sp-4); } .prog > :global(.ds-meter) { flex: 1; }
  .strip { display: flex; gap: 2px; height: 34px; align-items: stretch; } .cell { flex: 1; max-width: 18px; display: flex; align-items: flex-end; background: var(--panel-2); } .cell i { display: block; width: 100%; background: var(--ok); } .cell.bad i { background: var(--bad); }
  .st { display: inline-flex; align-items: center; gap: var(--sp-1); font-weight: var(--fw-strong); font-size: var(--fs-sm); white-space: nowrap; } .st.ok { color: var(--ok-text); } .st.bad { color: var(--bad-text); }
  .res { text-decoration: underline; text-decoration-color: var(--border-strong); text-underline-offset: 3px; }
  .ev td { height: auto; padding-top: var(--sp-2); padding-bottom: var(--sp-3); } .ev pre { margin: var(--sp-2) 0 0; padding: var(--sp-3); border-radius: var(--r-ctl); background: var(--panel-2); font: var(--fs-sm)/1.5 var(--font-mono); white-space: pre-wrap; max-height: 240px; overflow: auto; }
  .probe { display: flex; align-items: center; gap: var(--sp-2); flex-wrap: wrap; color: var(--text); } .probe .ip { flex: 1; min-width: 120px; } .probe .sm { width: 72px; } .probe .end { margin-left: auto; } .probe .cmd { flex: 2; min-width: 160px; } .probe .exp { flex: 1.4; min-width: 160px; }
  .links { display: flex; flex-direction: column; max-height: 180px; overflow: auto; } .lk { display: flex; align-items: center; gap: var(--sp-2); min-height: var(--ctl-h-s); color: var(--text); cursor: pointer; }
  .chart { display: flex; flex-direction: column; gap: var(--sp-1); color: var(--muted); font-size: var(--fs-sm); } .chart svg { width: 100%; max-width: 420px; height: 34px; } .chart text { font-size: var(--fs-xs); fill: var(--text); } .b0 { fill: var(--border-control); } .b1 { fill: var(--accent); }
  .task { display: flex; flex-direction: column; gap: var(--sp-3); padding-bottom: var(--sp-5); border-bottom: 1px solid var(--border); }
  .tasks { list-style: none; margin: 0; padding: 0; } .tasks li { display: flex; flex-direction: column; gap: var(--sp-2); padding: var(--sp-3) 0; border-top: 1px solid var(--border); } .tasks h3 { margin: 0; }
  .tx { margin: 0; white-space: pre-wrap; line-height: 1.5; max-width: 75ch; } .tx code { font-family: var(--font-mono); font-size: 0.92em; padding: 0 var(--sp-1); border-radius: var(--r-ctl); background: var(--panel-2); } .rx { display: flex; align-items: center; gap: var(--sp-3); font-size: var(--fs-sm); }
</style>
