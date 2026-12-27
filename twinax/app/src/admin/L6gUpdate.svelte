<script>
  // Updates (admin): the release this server runs, the releases kept beside it, a new one from GitHub or from a file, going
  // back to the previous one, and which machines take the new agent. Every release is checked (its signature and every
  // package) before it is offered; installing it restarts the service, devices keep running.
  import { onMount } from "svelte";
  import { post } from "../lib/api.js";
  import { again } from "../lib/again.js";
  import { CHUNK, historyLine, newer, pieces, toBase64 } from "../lib/l6g.js";
  import { machineState, UNKNOWN } from "../lib/format.js";
  import { STATE_TONE, noteParts } from "../lib/admin.js";
  import { lget, peek, when } from "../panels/kit.js";
  import Message from "../ds/Message.svelte";
  import Wait from "../ds/Wait.svelte";

  let { confirm = () => {} } = $props();
  let d = $state(peek(null, "/manage/l6g/update") || null), msg = $state(null), loadError = $state(""), sending = $state(null), checking = $state(false);
  let fileInput = $state(null);
  async function load() {
    try { d = await lget(null, "/manage/l6g/update"); loadError = ""; } catch (e) { loadError = e.message; }
  }
  onMount(() => { load(); const t = setInterval(load, 3000); return () => clearInterval(t); });
  const act = async (fn, ok) => { try { const r = await fn(); msg = { text: typeof ok === "function" ? ok(r) : ok }; load(); } catch (e) { msg = { bad: true, text: e.message }; } };
  // the server in the middle of work (423): said, with "anyway" as the admin's own choice (audit 12-13, E1b-06)
  const midWork = (path, body, ok, label) => act(async () => {
    try { return await post(path, body); } catch (e) {
      if (e.code !== 423) throw e;
      confirm(e.message, () => act(() => post(path, { ...body, anyway: true }), ok), { ok: label, danger: true });
      return null;
    }
  }, (r) => (r ? ok : "Nothing was started."));
  const install = (v) => confirm(`Install twinax lab ${v}? The service restarts; devices keep running. If it fails, ${d.current || "this version"} comes back.`,
    () => midWork("/manage/l6g/update/install", { version: v }, `twinax lab ${v} is being installed.`, "Install anyway"), { ok: "Install" });
  const goBack = () => confirm(`Go back to ${d.previous}? The service restarts; devices keep running.`,
    () => midWork("/manage/l6g/update/fallback", {}, `Going back to ${d.previous}.`, "Go back anyway"), { ok: "Go back", danger: true });
  async function addFile(e) {
    const f = e.currentTarget.files?.[0]; e.currentTarget.value = "";
    if (!f) return;
    msg = null; sending = { name: f.name, done: 0, size: f.size };
    try {
      let id = null;
      for (const [a, b] of pieces(f.size, CHUNK)) {
        const data = toBase64(new Uint8Array(await f.slice(a, b).arrayBuffer()));
        const r = await again(() => post("/manage/l6g/update/upload", { id, offset: a, data }));
        id = r.id; sending = { ...sending, done: r.received };
      }
      sending = { ...sending, checking: true };
      const rel = await post("/manage/l6g/update/upload/finish", { id });
      msg = { text: `twinax lab ${rel.version} is checked and kept. Install it below.` };
    } catch (er) { msg = { bad: true, text: er.message }; }
    finally { sending = null; load(); }
  }
  const look = async () => { checking = true; await act(() => post("/manage/l6g/update/check", {}), (g) => (g.error ? `GitHub: ${g.error}` : (g.newer?.length ? "A newer release is on GitHub." : "This is the newest release."))); checking = false; };
  // owner 12-20: off by default; on, once a day, and a newer release is shown on the Labs page; nothing installs by itself
  const daily = () => act(() => post("/manage/l6g/update/daily", { on: !d.github.daily }),
    d.github.daily ? "twinax lab no longer looks on GitHub by itself." : "twinax lab looks on GitHub once a day; a new release is shown on the Labs page.");
  let getting = $state("");                                 // the release on its way: minutes on a slow line, and once is enough (Duet C-309)
  const fetchRel = async (v) => { if (getting) return; getting = v; try { await getRel(v); } finally { getting = ""; } };
  const getRel = (v) => act(() => post("/manage/l6g/update/fetch", { version: v }), (r) => `twinax lab ${r.version} is downloaded and checked. Install it below.`);
  const hold = (m) => act(() => post("/manage/l6g/update/hold", { member: m.id, hold: !m.held }), m.held ? `${m.name} follows this server again.` : `${m.name} keeps the version it runs.`);
  const pct = (s) => Math.floor((100 * s.done) / Math.max(1, s.size));
</script>

<div class="ad">
  <div class="ad-head"><h3>Updates</h3></div>
  {#if msg}<Message tone={msg.bad ? "bad" : "ok"}>{msg.text}</Message>{/if}
  {#if loadError}<Message tone="bad">{loadError} <button class="ds-btn s" onclick={load}>Try again</button></Message>
  {:else if !d}<Wait rows={5} />{/if}
  {#if d}
    {#if d.busy}<Message tone="info">{d.busy.mode === "fallback" ? "Going back to" : "Installing"} {d.busy.version}. This page comes back when the service does.</Message>{/if}
    {#if d.keys_error}<Message tone="bad">{d.keys_error}</Message>
    {:else if !d.keys}<Message tone="warn">This server has no release key yet, so it cannot check or install a release.</Message>{/if}
    {#if d.state_error}<Message tone="bad">{d.state_error}</Message>{/if}
    <section>
      <div class="ad-row"><p class="now">This server runs <b>twinax lab {d.current || UNKNOWN}</b></p>
        {#if d.previous}<button class="ds-btn" disabled={!!d.busy} onclick={goBack}>Go back to {d.previous}</button>{/if}</div>
      {#if d.kept.length}
        <table class="ds-table"><thead><tr><th>Release</th><th>Of</th><th>What is new</th><td></td></tr></thead><tbody>
          {#each d.kept as r (r.version)}
            <tr data-release={r.version}><td><b>{r.version}</b></td><td class="muted">{r.date || "–"}</td><td class="notes">{r.notes || ""}</td>
              <td class="acts">{#if r.version === d.current}<span class="muted">Running</span>{:else if r.version === d.previous}<span class="muted">Previous</span>
                {:else if !d.current || newer(r.version, d.current)}<button class="ds-btn s primary" disabled={!!d.busy || !d.keys} onclick={() => install(r.version)}>Install</button>{:else}<span class="muted">Older</span>{/if}</td></tr>
          {/each}
        </tbody></table>
      {:else}<p class="ad-note">No release kept yet.</p>{/if}
      <div class="ad-row">
        <input bind:this={fileInput} type="file" accept=".release" hidden onchange={addFile} />
        <button type="button" class="ds-btn" disabled={!!sending} onclick={() => fileInput.click()}>Add a release file</button>
        {#if d.github.repo}<button class="ds-btn" disabled={checking} onclick={look}>{checking ? "Looking on GitHub" : "Look on GitHub"}</button>{/if}
        {#if sending}<span class="ad-note" role="status">{sending.checking ? "Checking its signature and packages" : `Sending ${sending.name}: ${pct(sending)} %`}</span>
        {:else if d.github.checked_at}<span class="ad-note">Looked {when(d.github.checked_at)}{d.github.error ? `: ${d.github.error}` : ""}</span>{/if}
      </div>
      {#if d.github.repo}<div class="ad-row" data-daily-look><button type="button" class="ds-switch" role="switch" aria-checked={!!d.github.daily} aria-labelledby="daily-look" onclick={daily}><span class="track"></span></button>
        <span id="daily-look">Look on GitHub once a day<span class="sub">A new release is shown on the Labs page. Nothing is installed until you choose.</span></span></div>{/if}
      {#each d.github.repo ? d.github.newer : [] as r (r.version)}<div class="ad-row"><b>{r.name}</b><button class="ds-btn s" disabled={!!getting} onclick={() => fetchRel(r.version)}>{getting === r.version ? "Downloading" : `Get ${r.version}`}</button></div>{/each}
    </section>

    {#if d.members.length}
      <section class="ad-sec">
        <h3>Machines</h3>
        <table class="ds-table"><thead><tr><th>Machine</th><th>State</th><th>Machine software</th><td></td><th>Keep this version</th></tr></thead><tbody>
          {#each d.members as m (m.id)}
            <tr data-member-version={m.id}><td><b>{m.name}</b></td><td><span class="ds-state {STATE_TONE[m.state] || "off"}">{machineState(m.state)}</span></td><td>{m.agent || UNKNOWN}</td>
              <td>{#if m.behind === false}Up to date{:else if m.behind}Needs the update{/if}{#if m.note}{@const [say, how] = noteParts(m.note)}<span class="sub">{say}</span>
                {#if how}<details class="ds-details"><summary>How</summary><p class="how">{how}</p></details>{/if}{/if}</td>
              <td><button type="button" class="ds-switch" role="switch" aria-checked={!!m.held} aria-label="Keep this version on {m.name}" onclick={() => hold(m)}><span class="track"></span></button></td></tr>
          {/each}
        </tbody></table>
      </section>
    {/if}

    {#if d.history.length}
      <section class="ad-sec"><h3>Earlier updates</h3>
        <table class="ds-table hist"><tbody>{#each d.history as h}<tr><td class="muted">{when(h.at)}</td><td>{historyLine(h)}{#if h.result !== "ok"}<details class="ds-details"><summary>Details</summary><pre>{h.result}</pre></details>{/if}</td></tr>{/each}</tbody></table></section>
    {/if}
  {/if}
</div>

<style>
  section { display: flex; flex-direction: column; gap: var(--sp-3); } .ad section > .ad-note { margin: 0; } .now { margin: 0 var(--sp-2) 0 0; font-size: var(--fs-md); }
  .notes { white-space: pre-wrap; color: var(--muted); font-size: var(--fs-sm); } .hist td:first-child { width: 180px; }
  .ds-table td { padding-top: var(--sp-2); padding-bottom: var(--sp-2); }
  .how { margin: var(--sp-1) 0 0; max-width: 60ch; font-size: var(--fs-sm); user-select: text; }
</style>
