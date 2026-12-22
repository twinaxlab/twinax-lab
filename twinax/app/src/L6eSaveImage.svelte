<script>
  // Device > Save as image (lane L6e, spec F13): a stopped QEMU device's disk becomes a new image of its device type in the
  // image store. Opens filled (the name proposed from the image's version and the device's name); the work runs on the
  // machine that holds the disk and is followed here. The device's image and every other device are left as they are,
  // unless "Use the new image for this device" is on.
  import Message from "./ds/Message.svelte";
  import { onDestroy } from "svelte";
  import { get, post } from "./lib/api.js";
  import { lget, peek, forget } from "./panels/kit.js";
  import { imageName, versionOk, jobLine, fmtBytes, follow, jobOf, watch, nodeJobKey } from "./lib/l6e.js";
  import Field from "./ds/Field.svelte";
  import Switch from "./ds/Switch.svelte";
  import Meter from "./ds/Meter.svelte";
  import Wait from "./ds/Wait.svelte";
  import { count } from "./lib/format.js";

  let { node, labPath, setFoot = () => {}, onClose = () => {} } = $props();
  const PRE = `/l6e/save?node=${encodeURIComponent(node.id)}`;
  const last = peek(labPath, PRE);                         // opened before: filled at once, refreshed underneath
  let pre = $state(last || null), err = $state(""), version = $state(last?.version || ""), use = $state(false), drop = $state(false);
  // the job is followed in lib/l6e.js, not here: closed at 40 %, its end is still said in the status line, and this popup
  // opened again shows it running (audit C2-11; the popup itself stops looking once closed, M87)
  const id = nodeJobKey(labPath, node.id);
  let key = $state(jobOf(id)?.key || ""), job = $state(null);
  let stop = watch(id, (j) => (job = j));
  const line = $derived(jobLine(job));
  const working = $derived(line.state === "running");
  const ready = $derived(pre && !pre.why && versionOk(version) && (!use || !pre.snapshots?.length || drop) && !key);

  // a name typed meanwhile stays; a refusal also empties what was kept, so nothing is offered that the server refused
  lget(labPath, PRE).then((d) => { if (version === (last?.version || "")) version = d.version || ""; pre = d; }, (e) => { err = e.message; pre = null; forget(labPath, PRE); });

  async function save() {
    err = "";
    try {
      const r = await post("/l6e/save", { node: node.id, version: version.trim(), switch: use, drop_snapshots: use && drop });
      key = r.key;
      follow(id, r.key, `Save as image of ${node.name}`, (k) => get(`/l6e/jobs?key=${encodeURIComponent(k)}`));
      stop = watch(id, (j) => (job = j));
    } catch (e) { err = e.message; }
  }
  setFoot(foot);
  onDestroy(() => { stop(); setFoot(null); });
</script>

{#snippet foot()}<span class="sp"></span>
  <button type="button" class="ds-btn" onclick={onClose}>{key ? "Close" : "Cancel"}</button>
  {#if pre && !pre.why && !key}<button type="button" class="ds-btn primary" data-ok disabled={!ready} onclick={save}>Save as image</button>{/if}{/snippet}

<div class="save" data-saveimage>
  {#if !pre && !err}<Wait rows={4} />
  {:else if pre?.why}<p class="muted" data-why>{pre.why}</p>
  {:else if pre}
    <Field label="Version name" id="si-name" error={version && !versionOk(version) ? "Letters, digits and . _ + - only, starting with a letter or digit." : ""} hint="Added to the device list as {imageName(pre.template, version)}."><input id="si-name" class="ds-input" data-version bind:value={version} disabled={!!key} maxlength="100" /></Field>
    <p class="muted">{fmtBytes(pre.size)} written by the device, in {count(pre.files.length, "file")} on {pre.where}.</p>
    <Switch bind:checked={use} disabled={!!key} label="Use the new image for this device" />
    {#if use}
      <small class="hint">The device then starts from the new image; its own disk is cleared, as everything on it is in the new image.</small>
      {#if pre.snapshots?.length}
        <Switch bind:checked={drop} disabled={!!key} data-drop label="Delete its snapshots too: {pre.snapshots.join(", ")}" /><small class="hint">They are kept in the disk that is cleared.</small>
      {/if}
    {/if}
  {/if}
  {#if key}<!-- also over a "why": opened again while its own save runs -->
    {#if working}<Meter label="Saving" value={line.pct} detail={line.text} /><p class="muted">It goes on if you close this, and its end is said at the foot of the page.</p>
    {:else if line.state === "done"}<Message tone="ok">{line.text}</Message>
    {:else if line.state === "failed"}<Message tone="bad" data-failed>{line.text}</Message>{/if}
  {/if}
  {#if err}<Message tone="bad">{err}</Message>{/if}
</div>

<style>
  .save { display: flex; flex-direction: column; gap: var(--sp-4); } .sp { flex: 1; }
  .hint, .muted { color: var(--muted); font-size: var(--fs-sm); margin: 0; }
</style>
