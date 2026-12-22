<script>
  // Images and templates, an installed QEMU image (lane L6e): Shrink (unused space dropped; the devices over it see the same
  // disk) and Disk files (its files looked at, and changed while no lab uses it). Each opens its own popup, filled from
  // what the server says of the image (who uses it, what this machine can do).
  import Message from "./ds/Message.svelte";
  import { onDestroy } from "svelte";
  import { get, post } from "./lib/api.js";
  import { count } from "./lib/format.js";
  import Wait from "./ds/Wait.svelte";
  import { jobLine, fmtBytes, follow, jobOf, watch, shrinkSaid } from "./lib/l6e.js";
  import Dialog from "./ds/Dialog.svelte";
  import Switch from "./ds/Switch.svelte";
  import Meter from "./ds/Meter.svelte";
  import Chip from "./ds/Chip.svelte";
  import L6eDiskFiles from "./L6eDiskFiles.svelte";
  import { i_archive as ShrinkIcon, i_folder_open as FilesIcon } from "./lib/lucide.js";

  // onopen(what): the store is told a popup of this row is open ("" = closed), so its Escape stays the popup's
  let { name, confirm = (t, f) => f(), onopen = () => {} } = $props();
  let open = $state("");
  const setOpen = (what) => { open = what; onopen(what); };
  let view = $state(null), err = $state(""), deep = $state(false), key = $state(""), job = $state(null), guard = null;
  const line = $derived(jobLine(job));
  const total = $derived((view?.disks || []).reduce((a, d) => a + d.size, 0));
  const readOnly = $derived(!view ? "" : !view.own_folder ? "This image is in the old image folder: its files open read only."
    : view.used_by ? `${count(view.used_by, "device")} in labs ${view.used_by === 1 ? "is" : "are"} built on this image: its files open read only.` : "");

  // the shrink is followed in lib/l6e.js: its end is said in the app's status line also once this page is left, and the
  // popup opened again shows it running (audit C2-11). Its popup closed, the image's own row shows it: this page lies over
  // the status line, which is gone after a few seconds (C1-N4)
  const id = `image:${name}`;
  let stop = watch(id, (j) => (job = j));
  async function show(what) {
    setOpen(what); err = ""; view = null; deep = false;
    stop(); key = jobOf(id)?.key || ""; job = null; stop = watch(id, (j) => (job = j));
    try { view = await get(`/l6e/image?name=${encodeURIComponent(name)}`); } catch (e) { err = e.message; }
  }
  async function shrink() {
    err = "";
    try {
      key = (await post("/l6e/shrink", { name, deep })).key;
      follow(id, key, `Shrink of ${name}`, (k) => get(`/l6e/jobs?key=${encodeURIComponent(k)}`));
      stop = watch(id, (j) => (job = j));
    } catch (e) { err = e.message; }
  }
  const close = () => setOpen("");
  const mayClose = () => (guard ? guard() : true);
  onDestroy(() => stop());
</script>

<button type="button" class="ds-btn s" title="Shrink" data-l6e-shrink onclick={() => show("shrink")}><ShrinkIcon size={16} />Shrink</button>
<button type="button" class="ds-btn s" title="Disk files" data-l6e-files onclick={() => show("files")}><FilesIcon size={16} />Disk files</button>
{#if !open && shrinkSaid(line)}<span class="said" class:bad={line.state === "failed"} role="status" data-shrink-said>{shrinkSaid(line)}</span>{/if}

{#if open === "shrink"}
  <Dialog open title={`Shrink ${name}`} size="s" data-dialog="l6e-shrink" canClose={() => true} onclose={close}>
    {#if !view && !err}<Wait rows={3} />
    {:else if view}
      <p class="facts">{fmtBytes(total)} on disk in {count(view.disks.length, "file")}{view.used_by ? `, used by ${count(view.used_by, "device")}` : ""}</p>
      {#if view.deep}<Switch bind:checked={deep} disabled={!!key} label="Also drop the free space inside its filesystems" />{/if}
      {#if view.running}<Message tone="bad">A running device uses this image: stop it first.</Message>{/if}
      {#if key}
        {#if line.state === "running"}<Meter label="Shrinking" value={line.pct} detail={line.text} />
        {:else if line.state === "done"}<p class="ok"><Chip tone="ok">Done</Chip> {line.text}</p>
        {:else if line.state === "failed"}<Message tone="bad">{line.text}</Message>{/if}
      {/if}
    {/if}
    {#if err}<Message tone="bad">{err}</Message>{/if}
    {#snippet footer()}
      <button type="button" class="ds-btn" onclick={close}>{key ? "Close" : "Cancel"}</button>
      {#if view && !key}<button type="button" class="ds-btn primary" data-ok disabled={!!view.running || !view.own_folder} onclick={shrink}>Shrink</button>{/if}
    {/snippet}
  </Dialog>
{:else if open === "files"}
  <Dialog open title={`Disk files: ${name}`} size="l" tall data-dialog="l6e-files" canClose={mayClose} onclose={close}>
    {#if view}<L6eDiskFiles target={{ image: name }} files={view.disks.map((d) => d.file)} {readOnly} {confirm} setGuard={(g) => (guard = g)} />
    {:else if err}<Message tone="bad">{err}</Message>
    {:else}<Wait />{/if}
  </Dialog>
{/if}

<style>
  .facts { color: var(--muted); font-size: var(--fs-sm); margin: 0 0 var(--sp-2); }
  .ok { display: flex; align-items: center; gap: var(--sp-2); margin: 0; }
  .said { color: var(--muted); font-size: var(--fs-xs); min-width: 0; overflow-wrap: anywhere; }
</style>
