<script>
  // Popup: the images the open lab needs and whether this server has them. A missing one is uploaded
  // on the Images page.
  import Message from "./ds/Message.svelte";
  import { onMount } from "svelte";
  import { get, post } from "./lib/api.js";
  import Chip from "./ds/Chip.svelte";
  import Empty from "./ds/Empty.svelte";
  import Meter from "./ds/Meter.svelte";
  import Wait from "./ds/Wait.svelte";
  import { lget, peek } from "./panels/kit.js";
  import { count, kindLabel, templateLabel } from "./lib/format.js";
  import { i_download as Download, i_upload as Upload } from "./lib/lucide.js";

  let { act = () => {}, devices = [], role = "user", setFoot = () => {}, onClose = () => {} } = $props();
  let data = $state.raw(peek(null, "/lab/images") || null), job = $state(null), err = $state("");

  const typeOf = (r) => { const t = r.template && r.template !== "docker" ? templateLabel(r.template, devices) : ""; return !t || t === "Unknown" || t === "–" ? `${kindLabel(r.type)} device` : t; };
  const usedBy = (r) => `${r.nodes.slice(0, 4).join(", ")}${r.nodes.length > 4 ? ` and ${r.nodes.length - 4} more` : ""}`;
  const pct = $derived(job?.running ? job.percent ?? null : null);

  async function load() {
    try {
      data = await lget(null, "/lab/images");
      act("missingcount", data.missing);
    } catch (e) { err = e.message; }
  }
  async function poll() {
    try {
      const jobs = await get("/store/jobs");
      const j = jobs.find((x) => x.type === "lab" && (x.running || x.seconds < 600)) || null;
      const was = job?.running;
      job = j;
      if (was && j && !j.running) load();
    } catch (e) { /* keep last */ }
  }
  // an image one of twinax's own types fetches itself (the FRR router, the Linux host), as its tile in the device list does
  let own = $state.raw(null);
  async function follow(id, start) {
    err = "";
    const path = `/v1/types/${encodeURIComponent(id)}/image`;
    try {
      const j = start ? await post(path) : await get(path), was = own?.state;
      if (start) act("imagewatch", id);
      own = { id, ...j };
      if (j.state === "failed") err = j.reason;
      if (j.state !== "running" && was === "running") load();
    } catch (e) { err = e.message; own = null; }
  }
  onMount(() => {
    setFoot(foot);
    load(); poll();
    const t = setInterval(() => { poll(); if (own?.state === "running") follow(own.id); }, 2000);                // Escape and an outside click are the popup's own (ds/Dialog)
    return () => { clearInterval(t); setFoot(null); };
  });
</script>

{#snippet foot()}<span class="sp"></span><button class="ds-btn" onclick={onClose}>Close</button>{/snippet}

<div class="mi" data-missing-images>
  {#if err}<Message tone="bad">{err}</Message>{/if}
  {#if !data}{#if !err}<Wait rows={3} />{/if}
  {:else if !data.images.length}<Empty text="This lab uses no image that can be installed." />
  {:else}
    <p>{data.missing ? `${data.missing} of ${count(data.images.length, "image")} missing on this server.` : "Every image this lab needs is installed."}{data.missing && role !== "admin" ? " Ask an administrator to add them." : ""}</p>
    <table class="ds-table"><thead><tr><th>Device type</th><th>State</th><td></td></tr></thead><tbody>
      {#each data.images as r (r.type + r.image)}
        <tr data-image={r.image}><td><b>{typeOf(r)}</b>, used by {usedBy(r)}<small>{r.image}</small></td>
          <td><Chip tone={r.installed ? "ok" : "warn"}>{r.installed ? "Installed" : "Missing"}</Chip></td>
          <td class="num">{#if !r.installed && role === "admin"}{#if r.get}<button class="ds-btn s" data-get={r.get} disabled={own?.state === "running"} onclick={() => follow(r.get, true)}><Download size={16} />Get it</button>{:else if r.listed}<button class="ds-btn s" data-listed onclick={() => act("openimages", r.image)}><Download size={16} />Get it</button>{:else}<button class="ds-btn s" data-upload onclick={() => act("openimages")}><Upload size={16} />Upload</button>{/if}{/if}</td></tr>
      {/each}
    </tbody></table>
  {/if}
  {#if own?.state === "running"}<Meter label="Progress" value={own.total ? Math.round((100 * (own.done || 0)) / own.total) : null} detail={own.step || "Starting"} />{/if}
  {#if job?.running}<Meter label="Installing" value={pct} />
  {:else if job?.ok === false}<Message tone="bad" details={job.last || ""}>The images were not installed. Try again, or upload them.</Message>{/if}
</div>

<style>
  .mi { display: flex; flex-direction: column; gap: var(--sp-3); } p { margin: 0; } .sp { flex: 1; }
  td { padding-block: var(--sp-2); } small { display: block; color: var(--muted); font-size: var(--fs-sm); overflow-wrap: anywhere; }
</style>
