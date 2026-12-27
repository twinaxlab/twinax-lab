<script>
  // What a device that does not run says about itself, and the way on (rows 2, 12): page text, never text in the terminal.
  import Button from "./ds/Button.svelte";
  import { failSentence, imageMissing } from "./lib/devstate.js";
  import { printed } from "./lib/printed.js";
  import { i_play as Play, i_download as Download, i_file_pen as File } from "./lib/lucide.js";
  // how: lib/devstate.js deviceState(); whyStart: why Start cannot be pressed ("" = it can)
  let { name = "This device", state: how, whyStart = "", onStart = null, onImage = null, onConfig = null, record = null } = $props();   // record: { lab, node }, whose console record says what it printed
  let last = $state(null);                        // the end of what it printed at its last start, when there is any
  const failedRec = $derived(["failed", "ended"].includes(how?.name) && record?.lab ? `${record.lab} ${record.node}` : "");
  $effect(() => {
    last = null;
    if (!failedRec) return;
    let gone = false; const [l, n] = failedRec.split(" ");
    printed(l, n).then((p) => { if (!gone) last = p; }, () => {});   // not to be read: the card stands without it
    return () => (gone = true);
  });
  const noImage = $derived(how?.name === "stopped" && imageMissing(how.reason));
</script>

<div class="told" data-told={how?.name} role={how?.name === "failed" ? "alert" : undefined}>
  {#if ["failed", "ended"].includes(how?.name)}
    <h3>{name} {how.name === "ended" ? "stopped" : "did not start"}</h3><p>{failSentence(how.reason)}</p>
    <div class="row">
      {#if onStart}<Button variant="primary" data-start-again disabled={!!whyStart} title={whyStart} onclick={onStart}><Play size={16} />Start again</Button>{/if}
    </div>
    {#if how.reason}<details class="ds-details"><summary>Details</summary><pre>{how.reason}</pre></details>{/if}
    {#if last}<details class="ds-details" data-printed ontoggle={(e) => { const box = e.currentTarget.querySelector("pre"); if (box) box.scrollTop = box.scrollHeight; }}><summary>Show what it printed</summary><p>The end of its console, started {new Date(last.at * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}.</p><pre>{last.text}</pre></details>{/if}
  {:else if how?.name === "unavailable"}
    <h3>{name} cannot be reached</h3><p>The machine it runs on does not answer.</p>
  {:else if how?.name === "starting"}
    <h3>{name} is starting</h3>
  {:else if how?.name === "stopping"}
    <h3>{name} is stopping</h3>
  {:else if how?.name === "wiping"}
    <h3>{name} is being wiped</h3>
  {:else}
    <h3>{name} is stopped</h3>{#if noImage}<p>{failSentence(how.reason)}</p>{/if}
    <div class="row">
      {#if noImage && onImage}<Button variant="primary" data-get-image onclick={onImage}><Download size={16} />Get the image</Button>{/if}
      {#if onStart}<Button variant={noImage && onImage ? "default" : "primary"} data-start disabled={!!whyStart} title={whyStart} onclick={onStart}><Play size={16} />Start</Button>{/if}
      {#if onConfig}<Button onclick={onConfig}><File size={16} />Startup config</Button>{/if}
    </div>
  {/if}
</div>

<style>
  .told { display: flex; flex-direction: column; align-items: flex-start; gap: var(--sp-3); padding: var(--sp-5); color: var(--text); font-size: var(--fs-md); }
  h3, p { margin: 0; } h3 { font: var(--fw-strong) var(--fs-lg)/1.3 var(--font-ui); } p { max-width: 60ch; color: var(--muted); }
  .row { display: flex; flex-wrap: wrap; gap: var(--sp-2); }
</style>
