<script>
  // Move labs here (admin): a GNS3 project becomes a twinax lab. From a GNS3 server (2.2 or 3.x), a project file sent from
  // this browser, or a folder or file already on this server. Listed first (what comes, what cannot), then brought; the
  // project itself is only read. One run at a time on the server; its progress shows here, and it can be stopped.
  import Message from "../ds/Message.svelte";
  import { onMount, tick } from "svelte";
  import { post } from "../lib/api.js";
  import { again } from "../lib/again.js";
  import { lget, peek, forget } from "../panels/kit.js";
  import { CHUNK, pieces, toBase64, bareSource as bare, sameSource as same } from "../lib/l6g.js";
  import { copyText, SELECTED } from "../lib/copy.js";
  import { count } from "../lib/format.js";
  import { labTitle } from "../lib/homedata.js";
  import Field from "../ds/Field.svelte";
  import Segmented from "../ds/Segmented.svelte";
  import Wait from "../ds/Wait.svelte";

  let { act = () => {} } = $props();
  const FROM = [["server", "A GNS3 server"], ["file", "A project file"], ["path", "A path on this server"]];
  let from = $state("server"), server = $state(""), user = $state(""), password = $state(""), project = $state(""), path = $state("");
  let upload = $state(null), sending = $state(null), name = $state(""), run = $state(null), msg = $state(null);
  // the source the shown list was made from (never the password): Bring brings that one, and the list hides once a field
  // differs from it, so a changed address or path never brings what was not listed
  // a second open draws from the last answer read (row 26); an answer of a start or stop is never kept, so what is kept
  // is always the newest the page read
  const MV = "/manage/movein", kept = peek(null, MV);
  let listedSrc = $state(null), restored = $state(false), fileInput = $state(null), loaded = $state(!!kept), page = $state(null);
  const sent = (r) => (forget(null, MV), r);

  const source = () => (from === "server" ? { server, user, password, project }
    : from === "file" ? { upload: upload?.id } : { path });
  function restore(s) {                     // the page reopened: the run's source comes back, the password is asked again
    from = s.server ? "server" : s.upload ? "file" : "path";
    server = s.server || ""; user = s.user || ""; project = s.project || ""; path = s.path || "";
    if (s.upload) upload = { id: s.upload, name: "The file sent earlier" };
    listedSrc = bare(s); restored = true;
  }
  // the fields show only once the first answer is in: a restore never overwrites what was typed or picked meanwhile; a
  // run already brought (its file gone) is not restored
  async function load(first = false) {
    try {
      run = await lget(null, MV);
      if (first && run?.source && !run.result?.open && (run.running || run.result)) restore(run.source);
    } catch (e) { msg = { bad: true, text: e.message }; }
    finally { if (first) loaded = true; }
  }
  if (kept) { run = kept; if (kept.source && !kept.result?.open && (kept.running || kept.result)) restore(kept.source); }
  onMount(() => { (kept ? (load(), tick()) : load(true).then(tick)).then(() => page?.querySelector("input:not([type=file])")?.focus({ preventScroll: true }));   // opened to be filled
    const t = setInterval(() => { if (run?.running) load(); }, 1000); return () => clearInterval(t); });
  const start = async (kind, src) => {
    msg = null;
    if (kind === "list") listedSrc = bare(src);
    try { run = sent(await post(`/manage/movein/${kind}`, src)); } catch (e) { msg = { bad: true, text: e.message }; }
  };
  const list = () => { project = ""; start("list", source()); };
  const pick = (p) => { project = p.name; start("list", source()); };
  const bring = () => start("bring", { ...listedSrc, password, name });
  const stop = async () => { try { run = sent(await post("/manage/movein/stop", {})); } catch (e) { msg = { bad: true, text: e.message }; } };
  async function send(e) {
    const f = e.currentTarget.files?.[0]; e.currentTarget.value = "";
    if (!f) return;
    msg = null; upload = null; sending = { name: f.name, done: 0, size: f.size };
    try {
      let id = null;
      for (const [a, b] of pieces(f.size, CHUNK)) {
        const data = toBase64(new Uint8Array(await f.slice(a, b).arrayBuffer()));
        const r = await again(() => post("/manage/movein/upload", { id, offset: a, data }));
        id = r.id; sending = { ...sending, done: r.received };
      }
      upload = { id, name: f.name };
      list();
    } catch (er) { msg = { bad: true, text: er.message }; }
    finally { sending = null; }
  }
  const pct = (s) => Math.floor((100 * s.done) / Math.max(1, s.size));
  const res = $derived(run?.result || null);
  const ready = $derived(from === "server" ? !!server.trim() : from === "file" ? !!upload : !!path.trim());
  const listed = $derived(!!res && Array.isArray(res.devices) && !res.open && same(listedSrc, source()));
  const projects = $derived(!!res?.projects && from === "server" && same(listedSrc, source(), ["server", "user"]));
  const askPw = $derived(restored && from === "server" && !!user.trim() && !password);
  // why a listing from a server failed belongs to its address; the rest is said where the run was started. The run's own
  // lines are kept behind "Show details", without the ones that say the same again (row 22)
  // a failure is shown only while the fields hold the source it was about: a page opened later (fields empty) or changed
  // never shows an old run's failure (owner 12-24); a run that kept no source (cut by a restart) is always said
  const about = (r) => !r?.source || same(bare(r.source), source(), ["server", "upload", "path"]);
  const failed = $derived(run?.error && !run.running && about(run) ? run.error : "");
  const onAddress = $derived(from === "server" && run?.kind !== "bring" && !!run?.source?.server ? failed : "");
  const lines = $derived((run?.lines || []).filter((l) => !/^not imported:/.test(l) && l !== failed));
  const title = $derived(run?.running ? (run.kind === "bring" ? "Bringing the lab" : "Reading the project") : run?.kind === "bring" ? "Brought" : "Listed");
  const DISK = "cd /opt/twinax && sudo python3 -m movein.copystep /mnt/old-disk";
  let said = $state(null);
  const copyCmd = async (e) => { said = (await copyText(DISK, e.currentTarget.previousElementSibling)) ? { text: "Command copied." } : { bad: true, text: SELECTED }; };
</script>

<div class="ad" data-movein data-ready={loaded || undefined} bind:this={page}>
  <div class="ad-head"><div><h3>Move labs here</h3></div></div>
  {#if msg}<Message tone="bad">{msg.text}</Message>{/if}

  {#if !loaded}<Wait rows={3} />
  {:else}
  <section>
    <fieldset disabled={run?.running}><Segmented label="Where the lab comes from" attr="data-from" bind:value={from} options={FROM.map(([value, label]) => ({ value, label }))} /></fieldset>
    {#if from === "server"}
      <form id="mv" class="ad-line" onsubmit={(e) => { e.preventDefault(); if (ready && !run?.running) list(); }}>
        <Field label="Address" id="mv-at" error={onAddress} hint="GNS3 version 2.2 or 3.x."><input id="mv-at" class="ds-input" placeholder="http://192.168.1.10:3080" bind:value={server} spellcheck="false" /></Field>
        <Field label="User" id="mv-user"><input id="mv-user" class="ds-input" placeholder="If it asks for one" bind:value={user} autocomplete="off" /></Field>
        <Field label="Password" id="mv-pw" hint={askPw ? "Give it again to go on with this server." : ""}><input id="mv-pw" class="ds-input" type="password" bind:value={password} autocomplete="new-password" /></Field>
      </form>
    {:else if from === "file"}
      <div class="ad-row">
        <input bind:this={fileInput} type="file" accept=".gns3project,.gns3p,.zip,.yml,.yaml" hidden onchange={send} />
        <button type="button" class="ds-btn" disabled={!!sending || run?.running} onclick={() => fileInput.click()}>Choose a project file</button>
        {#if sending}<span class="ad-note" role="status">Sending {sending.name}: {pct(sending)} %</span>
        {:else if upload}<span class="ad-note">{upload.name} is here</span>{/if}
      </div>
      <p class="ad-note">From GNS3: File, Export portable project, with "include base images".</p>
      <p class="ad-note">From containerlab: its .clab.yml. Its bind files come only by path.</p>
    {:else}
      <div class="path"><Field label="Path" id="mv-path" hint="A project folder, a .gns3project file or a .clab.yml file."><input id="mv-path" class="ds-input" placeholder="/home/me/GNS3/projects/lab1" bind:value={path} spellcheck="false" /></Field></div>
    {/if}
    <div class="ad-row">
      <button class="ds-btn {listed || projects ? '' : 'primary'}" data-movein-list disabled={!ready || run?.running || !!sending} onclick={list}>List what comes</button>
      {#if run?.running}<button class="ds-btn danger" onclick={stop}>Stop</button><span class="ad-note" role="status">{lines.at(-1) || title}</span>{/if}
    </div>
    {#if failed && !onAddress}<Message tone="bad">{failed}</Message>{/if}
  </section>
  {/if}

  {#if projects && !run?.running}
    <section class="ad-sec">
      <h3>Projects on this server</h3>
      {#if res.projects.length}
        <table class="ds-table"><tbody>{#each res.projects as p (p.id)}<tr><td><b>{p.name}</b></td><td class="muted">{p.status === "opened" ? "Open there" : "Closed"}</td><td class="acts"><button class="ds-btn s" onclick={() => pick(p)}>List what comes</button></td></tr>{/each}</tbody></table>
      {:else}<p class="ad-note">This server has no project.</p>{/if}
    </section>
  {/if}

  {#if listed && !run?.running}
    <section class="ad-sec">
      <h3>{count(res.devices.length, "device")}, {count(res.cables, "cable")}, {count(res.drawings, "drawing")}{res.gigabytes ? `, ${res.gigabytes} GB to copy` : ""}</h3>
      <ul>{#each res.devices as d}<li>{d}</li>{/each}{#each res.networks || [] as n}<li>{n}</li>{/each}</ul>
      {#if res.images_to_fetch?.length}<p class="ad-note">Fetched after it comes: {res.images_to_fetch.join(", ")}</p>{/if}
      {#if res.notes?.length}<h4>What does not come as it was</h4><ul>{#each res.notes as n}<li>{n}</li>{/each}</ul>{/if}
      {#if res.stays_in_the_project?.length}<h4>Stays in the project</h4><ul>{#each res.stays_in_the_project as n}<li>{n}</li>{/each}</ul>{/if}
      <div class="ad-line">
        <Field label="Lab name" id="mv-name"><input id="mv-name" class="ds-input" placeholder="The project's own name" bind:value={name} /></Field>
        <button class="ds-btn primary" onclick={bring}>Bring the lab</button>
      </div>
    </section>
  {/if}

  {#if res?.open && !run?.running}
    <Message tone="ok">The lab is here: {labTitle(res.open)}
      <button class="ds-btn s" onclick={() => act("openlab", res.open)}>Open the lab</button>
      {#if res.images_to_fetch?.length}<button class="ds-btn s" onclick={() => act("openimages")}>Images</button>{/if}
    </Message>
    {#if res.notes?.length}<ul>{#each res.notes as n}<li>{n}</li>{/each}</ul>{/if}
  {/if}
  {#if lines.length && !(failed && lines.length < 2)}
    <details class="ds-details"><summary>Show details</summary><h4>{title}</h4><pre role="log" aria-live="off">{lines.slice(-40).join("\n")}</pre></details>
  {/if}

  <!-- the whole-server copy has no page of its own: said here, with what it leaves (audit E3-11, E3-02) -->
  <section class="ad-sec" data-movein-disk>
    <h3>A whole old lab server, from its disk</h3>
    <p class="ad-note">It leaves the machine's own settings and home folders, its icons and stock device types.</p>
    <p class="ad-note">Save points, lab history, config sets and the cluster pairing come with its backup.</p>
    <details class="ds-details"><summary>From the server's terminal</summary>
      <ol>
        <li>Mount the old disk read only here, at <code>/mnt/old-disk</code>. The copy never changes it.</li>
        <li>List what would come:
          <div class="ad-row cmd"><code>{DISK}</code><button class="ds-btn s" onclick={copyCmd}>Copy</button></div></li>
        <li>Copy it: the same command with <code>--do</code> at its end. Run it again at the switch-over to bring what changed.</li>
        <li>Make a backup on the old server first. It comes to Backups: restore it, then copy again.</li>
      </ol>
      {#if said}<Message tone={said.bad ? "bad" : "ok"}>{said.text}</Message>{/if}
    </details>
  </section>
</div>

<style>
  section { display: flex; flex-direction: column; gap: var(--sp-3); } .ad section > .ad-note { margin: 0; } fieldset { border: 0; margin: 0; padding: 0; min-width: 0; }
  ul, ol { margin: 0; padding-left: var(--sp-5); font-size: var(--fs-md); line-height: 1.6; } ul { max-height: 16em; overflow: auto; } ol { margin-top: var(--sp-2); }
  h4 { margin: 0; font: var(--fw-strong) var(--fs-sm) var(--font-ui); } .path { max-width: 560px; } code { font-family: var(--font-mono); font-size: var(--fs-sm); } .cmd code { padding: var(--sp-1) var(--sp-2); background: var(--panel-2); border-radius: var(--r-ctl); }
</style>
