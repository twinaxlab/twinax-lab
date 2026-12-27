<script>
  import { controllerOk } from "./lib/l6f.js";
  // An Open vSwitch network's settings in the right pane (brief L6f): its OpenFlow controllers and versions, what it does
  // when no controller answers, and spanning tree. Opens filled from the lab; Apply is one set_network op, which reaches
  // the bridge on every machine at once (the devices keep running).
  import { untrack } from "svelte";

  let { net, editable = true, send = () => {} } = $props();
  const VERSIONS = ["OpenFlow10", "OpenFlow11", "OpenFlow12", "OpenFlow13", "OpenFlow14", "OpenFlow15"];
  const read = (n) => ({ ovs_controller: n.ovs_controller || "", ovs_protocols: (n.ovs_protocols || "").split(",").filter(Boolean),
    ovs_fail_mode: n.ovs_fail_mode || "standalone", ovs_stp: String(n.ovs_stp || "0") === "1" });
  let form = $state(untrack(() => read(net))), formFor = null, err = $state("");       // filled at once: attrs reads it before any effect
  $effect(() => {
    const key = `${net.id}|${net.ovs_controller}|${net.ovs_protocols}|${net.ovs_fail_mode}|${net.ovs_stp}`;
    untrack(() => { if (key !== formFor) { formFor = key; form = read(net); err = ""; } });
  });
  const attrs = $derived.by(() => {
    const was = read(net), out = {};
    if (form.ovs_controller.trim() !== was.ovs_controller) out.ovs_controller = form.ovs_controller.trim();
    const p = VERSIONS.filter((v) => form.ovs_protocols?.includes(v)).join(",");
    if (p !== was.ovs_protocols.join(",")) out.ovs_protocols = p;
    if (form.ovs_fail_mode !== was.ovs_fail_mode) out.ovs_fail_mode = form.ovs_fail_mode;
    if (form.ovs_stp !== was.ovs_stp) out.ovs_stp = form.ovs_stp ? "1" : "0";
    return out;
  });
  function apply() {
    err = "";
    for (const t of form.ovs_controller.trim().split(/\s+/).filter(Boolean))
      if (!controllerOk(t)) { err = `${t} is not a controller address (tcp:<address>:<port>, an IPv6 address in brackets)`; return; }
    send({ op: "set_network", id: net.id, attrs });
  }
  const toggle = (v) => (form.ovs_protocols = form.ovs_protocols.includes(v) ? form.ovs_protocols.filter((x) => x !== v) : [...form.ovs_protocols, v]);
</script>

<section class="sec" data-ovs>
  <h4>Open vSwitch</h4>
  <label class="ds-field"><span class="lbl">Controllers</span>
    <input class="ds-input" data-ovs-controller placeholder="tcp:192.0.2.10:6653" bind:value={form.ovs_controller} disabled={!editable} /></label>
  <div class="ds-field"><span class="lbl">OpenFlow versions</span>
    <div class="vers">{#each VERSIONS as v}<label class="chk"><input type="checkbox" checked={form.ovs_protocols?.includes(v)} disabled={!editable} onchange={() => toggle(v)} />{v.replace("OpenFlow1", "1.")}</label>{/each}</div></div>
  <label class="ds-field"><span class="lbl">With no controller</span>
    <select class="ds-select" data-ovs-fail bind:value={form.ovs_fail_mode} disabled={!editable}>
      <option value="standalone">Switch by itself</option><option value="secure">Drop frames</option></select></label>
  <label class="chk"><input type="checkbox" bind:checked={form.ovs_stp} disabled={!editable} /> Spanning tree</label>
  {#if err}<p class="hint bad" role="alert">{err}</p>{/if}
  {#if editable && Object.keys(attrs).length}
    <div class="row"><button type="button" class="ds-btn s" onclick={() => { formFor = null; form = read(net); }}>Undo changes</button>
      <button type="button" class="ds-btn s primary" data-ovs-apply onclick={apply}>Apply</button></div>
  {/if}
</section>

<style>
  .sec { display: flex; flex-direction: column; gap: var(--sp-2); padding-top: var(--sp-3); border-top: 1px solid var(--border); }
  h4 { margin: 0; font: var(--fw-strong) var(--fs-sm) var(--font-ui); color: var(--text); }
  .lbl { font: var(--fw-strong) var(--fs-xs)/1.3 var(--font-ui); color: var(--muted); }
  .vers { display: flex; flex-wrap: wrap; gap: var(--sp-1) var(--sp-3); }
  .chk { display: inline-flex; align-items: center; gap: var(--sp-1); font-size: var(--fs-sm); }
  .hint.bad { margin: 0; color: var(--bad-text); font-size: var(--fs-xs); }
  .row { display: flex; justify-content: flex-end; gap: var(--sp-2); }
</style>
