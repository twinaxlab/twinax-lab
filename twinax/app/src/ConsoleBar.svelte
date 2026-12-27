<script>
  // The strip above every console and every screen (rows 1, 3, 77): whose it is and how it stands on the left, what can be done
  // with it on the right. Nothing is ever drawn over the device's own lines. Share and Recording open under the strip.
  // Share and Recording name a device, not one of its parts: a part's console has neither (audit M35).
  import { onMount } from "svelte";
  import Chip from "./ds/Chip.svelte";
  import Message from "./ds/Message.svelte";
  import Segmented from "./ds/Segmented.svelte";
  import { get, post } from "./lib/api.js";
  import { outside } from "./lib/outside.js";
  import { i_users as Users, i_x as X, i_circle_dot as Rec } from "./lib/lucide.js";
  let { node, name = "", alone = false, mode = "console", tone = "neutral", word = "", note = "", sharing: canShare = true, recording: canRecord = false, onback = () => {}, children, tabs = null, more = null } = $props();
  const who = $derived(name || "this device");
  let open = $state(null);                                   // "share" | "record"
  let people = $state([]), watching = $state([]), pick = $state(""), minutes = $state(15), write = $state(false), busy = $state(false), err = $state("");
  let recOn = $state(null), ask = $state(false), said = $state("");
  function shut() { open = null; ask = false; onback(); }
  const toggle = (k) => { if (open === k) { shut(); return; } open = k; err = said = ""; if (k === "share") loadShare(); };
  async function loadShare() {
    pick = "";
    try { people = await get("/console/users"); } catch (e) { people = []; err = e.message; }
    refresh();
  }
  async function refresh() {
    try { watching = (await get("/console/shares")).mine.filter((s) => s.node === String(node) && s.mode === mode); } catch (e) { /* keep last */ }
  }
  async function send() {
    busy = true; err = "";
    try { await post("/console/share", { node, mode, name, to: pick, minutes, write }); pick = ""; await refresh(); } catch (e) { err = e.message; }
    busy = false;
  }
  async function revoke(id) { try { await post("/console/revoke", { id }); } catch (e) { err = e.message; } refresh(); }
  onMount(() => { if (canRecord) get("/console/record").then((r) => (recOn = r.on)).catch(() => (recOn = null)); });
  async function setRec(v) {
    said = "";
    try {
      const r = await post("/console/record", { on: v === "on" });
      recOn = r.on;
      // a machine whose recorder did not confirm it (an older version, or no answer) is named, never hidden
      if (r.not_followed?.length) said = `Not confirmed by ${r.not_followed.join(", ")}. Devices there may still be recorded.`;
    } catch (e) { said = e.message; return false; }
  }
  async function dropRec() { said = ""; ask = false; try { await post("/console/record/delete", { node }); said = `The record of ${who} was deleted.`; } catch (e) { said = e.message; } }
  $effect(() => {
    if (!open) return;
    const t = open === "share" ? setInterval(refresh, 3000) : null;
    const k = (e) => { if (e.key === "Escape") { e.stopPropagation(); shut(); } };
    addEventListener("keydown", k, true);
    return () => { clearInterval(t); removeEventListener("keydown", k, true); };
  });
  // how tall it is, for what lies under it (--strip on the pane)
  function tall(el) {
    const o = new ResizeObserver(() => { if (el.offsetHeight) el.parentElement?.style.setProperty("--strip", `${el.offsetHeight}px`); });   // 0: another tab is in front
    o.observe(el);
    return { destroy: () => o.disconnect() };
  }
</script>

<!-- in the side (tabs: the open consoles) this is the one row over the device's lines: what its buttons do is in their titles, and a
     connection that is as it should be is not said again beside the device's own mark -->
<div class="strip" class:one={!!tabs} data-consolebar use:tall>
  {@render tabs?.()}
  {#if !alone && !tabs}<b title={name}>{who}</b>{/if}{#if word && !(tabs && word === "Connected")}<Chip {tone}>{word}</Chip>{/if}{#if note}<span class="note">{note}</span>{/if}
  <span class="sp"></span>
  {@render children?.()}
  {#if canRecord && recOn !== null}<button class="ds-btn s quiet" data-record aria-expanded={open === "record"} title={recOn ? "Recording" : "Not recorded"} aria-label={recOn ? "Recording" : "Not recorded"} onclick={() => toggle("record")}><span class="dot" class:on={recOn}><Rec size={16} /></span><span class="w">{recOn ? "Recording" : "Not recorded"}</span></button>{/if}
  {#if canShare}<button class="ds-btn s quiet" data-share aria-expanded={open === "share"} title="Share" aria-label="Share" onclick={() => toggle("share")}><Users size={16} /><span class="w">Share</span>{#if watching.length}<i>{watching.length}</i>{/if}</button>{/if}
  {@render more?.()}
</div>
{#if open === "record"}
  <div class="pop" role="dialog" aria-label="Console record" use:outside={() => (open = null)}>
    <h4>Console record</h4>
    <p>{recOn ? "What every console of this lab shows is kept." : "This lab's consoles are not recorded."}</p>
    <Segmented label="Record this lab's consoles" value={recOn ? "on" : "off"} options={[{ value: "on", label: "Record" }, { value: "off", label: "Do not record" }]} onchange={setRec} />
    {#if ask}<p>Delete what was recorded of {who}?</p><div class="row"><button class="ds-btn s danger" onclick={dropRec}>Delete</button><button class="ds-btn s" onclick={() => (ask = false)}>Keep</button></div>
    {:else}<button class="ds-btn s" onclick={() => (ask = true)}>Delete the record of {who}</button>{/if}
    {#if said}<Message>{said}</Message>{/if}
  </div>
{:else if open === "share"}
  <div class="pop" role="dialog" aria-label="Share" use:outside={() => (open = null)}>
    <h4>Share {who}</h4>
    {#if people.length}
      <label class="ds-field">With<select class="ds-select" bind:value={pick}><option value="" disabled>Choose a person</option>{#each people as u}<option value={u}>{u}</option>{/each}</select></label>
      <Segmented label="What they can do" bind:value={write} options={[{ value: false, label: "View only" }, { value: true, label: "Can type" }]} />
      <Segmented label="For how long" bind:value={minutes} options={[{ value: 5, label: "5 min" }, { value: 15, label: "15 min" }, { value: 60, label: "1 hour" }]} />
      <div class="row"><button class="ds-btn s primary" disabled={!pick || busy} onclick={send}>Share</button></div>
    {:else if !err}<p>Nobody else has an account here yet.</p>{/if}
    {#if err}<Message tone="bad">{err}</Message>{/if}
    {#each watching as w (w.id)}
      <div class="who"><span>{w.to}, {w.write ? "can type" : "view only"}, {w.state === "joined" ? "watching" : "invited"}</span><button class="ds-btn s quiet icon" title="Stop sharing with {w.to}" aria-label="Stop sharing with {w.to}" onclick={() => revoke(w.id)}><X size={16} /></button></div>
    {/each}
  </div>
{/if}

<style>
  .strip { position: absolute; inset: 0 0 auto 0; min-height: 34px; display: flex; flex-wrap: wrap; align-items: center; gap: var(--sp-1); padding: 0 var(--sp-2) 0 var(--sp-3); background: var(--panel); border-bottom: 1px solid var(--border); color: var(--text); font-size: var(--fs-sm); }
  b { margin-right: var(--sp-2); overflow-wrap: anywhere; }
  .note { color: var(--muted); margin-left: var(--sp-2); overflow-wrap: anywhere; }
  .sp { flex: 1; }
  .strip.one { min-height: 2.25rem; padding-left: 0; background: var(--panel-2); } .one .sp { flex: 0; } .one :global(.w) { display: none; } .one > :global(.ds-btn) { min-width: 28px; padding: 0 var(--sp-1); justify-content: center; }
  .strip i { font-style: normal; font-variant-numeric: tabular-nums; }
  .dot { display: grid; color: var(--muted); } .dot.on { color: var(--bad); }
  .pop { position: absolute; right: var(--sp-2); top: calc(var(--strip, 34px) + 4px); z-index: 6; width: 300px; max-width: calc(100% - 2 * var(--sp-2)); max-height: calc(100% - var(--strip, 34px) - 12px); overflow: auto; display: flex; flex-direction: column; align-items: flex-start; gap: var(--sp-3); padding: var(--sp-4);
         background: var(--panel); color: var(--text); border: 1px solid var(--border-strong); border-radius: var(--r-box); box-shadow: var(--shadow-2); font-size: var(--fs-sm); }
  h4, p { margin: 0; } h4 { font: var(--fw-strong) var(--fs-md) var(--font-ui); }
  .row { display: flex; gap: var(--sp-2); } .who { align-self: stretch; display: flex; align-items: center; justify-content: space-between; }
</style>
