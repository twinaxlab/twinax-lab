<script>
  // Git history: the lab and its configs as versions in a Git repository (GitHub or any Git server), with diffs and restore.
  import Message from "../ds/Message.svelte";
  import Field from "../ds/Field.svelte";
  import Switch from "../ds/Switch.svelte";
  import Chip from "../ds/Chip.svelte";
  import Empty from "../ds/Empty.svelte";
  import Wait from "../ds/Wait.svelte";
  import { onMount, untrack } from "svelte";
  import { lget, peek, lpost, ago, act, look, next, poll, restoredSaid } from "./kit.js";
  import { copyText, SELECTED } from "../lib/copy.js";
  import { count } from "../lib/format.js";
  import { exportSaid, exportShort } from "../lib/l6c-configs.js";
  import { i_chevron_down as Down } from "../lib/lucide.js";
  import { i_chevron_right as Right } from "../lib/lucide.js";

  let { labPath, role = "admin", confirm = () => {} } = $props();   // role: in this lab; one who only runs it saves and restores nothing
  const lab0 = untrack(() => labPath);           // the lab this panel opened on: its cached answers fill the first draw
  let log = $state(peek(lab0, "/git/log") || []), remote = $state(peek(lab0, "/git/remote") || null), msg = $state(null), open = $state(null);
  let note = $state(""), exp = $state(false), repoName = $state(""), url = $state("");
  const say = (m) => (msg = next(msg, m));
  const load = () => look(say, async () => {
    [log, remote] = await Promise.all([lget(labPath, "/git/log"), lget(labPath, "/git/remote")]);
    if (!repoName) repoName = remote.suggested || "";
    if (!url && remote.url && !remote.url.startsWith("https://github.com")) url = remote.url;
  });
  onMount(() => poll(load, 4000));
  let saving = $state(false);                                  // reading each device takes a minute: once, and seen
  const save = async () => { if (saving) return; saving = true; await keep(); saving = false; };
  const keep = () => act(say, () => lpost(labPath, "/git/commit", { message: note.trim() || undefined, export: exp }),
    (r) => { note = ""; load(); return `Version saved${r.read && exportShort(r.read) ? `. ${exportSaid(r.read)}` : ""}`; });
  async function toggle(c) {
    if (open?.commit === c.commit) { open = null; return; }
    try { const r = await lget(labPath, `/git/show?commit=${c.commit}`); open = { commit: c.commit, text: r.text.slice(Math.max(0, r.text.indexOf("diff --git"))) }; } catch (e) { say({ bad: true, text: e.message }); }
  }
  const restore = (c) => confirm(`Restore the device configs from "${c.message}"? Wipe and start a device to boot from it.`,
    () => act(say, () => lpost(labPath, "/git/restore", { commit: c.commit }), (r) => restoredSaid(r)));
  const lineCls = (l) => (l.startsWith("diff --git") ? "file" : l.startsWith("+") && !l.startsWith("+++") ? "add" : l.startsWith("-") && !l.startsWith("---") ? "del" : l.startsWith("@@") ? "hunk" : "");
  const copyKey = async (e) => say((await copyText(remote.public_key, e.currentTarget.previousElementSibling)) ? { text: "Key copied" } : { bad: true, text: SELECTED });
  const pushed = (lp) => (!lp ? "not sent yet" : lp.ok ? `last sent ${ago(lp.at)}` : "the last send failed");
</script>

<div class="ad">
  {#if msg}<Message tone={msg.bad ? "bad" : "ok"}>{msg.text}</Message>{/if}
  {#if !remote}{#if !msg}<Wait />{/if}
  {:else}
    {@const gh = remote.github}
    {@const lp = remote.last_push}
    {#if role !== "user"}<form class="ad-line" onsubmit={(e) => { e.preventDefault(); save(); }}>
      <Field label="Save a version" id="gv-note"><input id="gv-note" class="ds-input" bind:value={note} placeholder="What changed (optional)" /></Field>
      <Field hint="Takes about a minute per device."><Switch label="Read the running configs first" bind:checked={exp} /></Field>
      <button class="ds-btn primary" data-saveversion disabled={saving}>{saving ? (exp ? "Reading the devices" : "Saving") : "Save a version"}</button>
    </form>{/if}
    {#if log.length}<div class="ad-row"><Chip tone={remote.changed ? "warn" : "neutral"}>{remote.changed ? "Changed since the last version" : "No changes since the last version"}</Chip></div>{/if}

    {#if log.length}
      <ul class="ds-list">
        {#each log as c (c.commit)}
          {@const on = open?.commit === c.commit}
          <li>
            <button class="ds-name head" aria-expanded={on} onclick={() => toggle(c)}>{#if on}<Down size={16} />{:else}<Right size={16} />{/if}<span>{c.message}</span></button>
            <small>{c.author === "automatic" ? "Saved by itself" : c.author}, {ago(c.date)}, <code>{c.commit.slice(0, 7)}</code>{c.files.length ? `: ${c.files.map((f) => f.replace(/^configs\//, "")).join(", ")}` : ""}</small>
            {#if on}
              <pre class="diff">{#each open.text.split("\n") as l}<span class={lineCls(l)}>{lineCls(l) === "file" ? l.replace(/^diff --git a\/(\S+).*/, "$1") : l || " "}
</span>{/each}</pre>
              <div class="ad-row">{#if role !== "user"}<button class="ds-btn s" onclick={() => restore(c)}>Restore the configs of this version</button>{/if}
                {#if remote.web?.includes("github.com")}<a class="ds-btn s" href="{remote.web}/commit/{c.commit}" target="_blank" rel="noopener">See it on GitHub</a>{/if}</div>
            {/if}
          </li>
        {/each}
      </ul>
    {:else}<Empty text="No versions yet." />{/if}

    {#if role !== "user"}<section class="ad-sec">
      <h3>Copy on a Git server</h3>
      {#if remote.url}
        <div class="ad-row"><b>{remote.name || remote.url}</b><small>{count(remote.commits, "version")}, {pushed(lp)}{gh.connected ? `, GitHub account ${gh.account}` : ""}</small>
          {#if remote.web}<a class="ds-btn s" href={remote.web} target="_blank" rel="noopener">Open it</a>{/if}</div>
        {#if lp && !lp.ok}<Message tone="bad">{lp.error}</Message>{/if}
        <div><button type="button" class="ds-switch" role="switch" aria-checked={!!remote.auto} onclick={() => act(say, () => lpost(labPath, "/git/auto", { enable: !remote.auto }), () => { load(); return remote.auto ? "Automatic copy off" : "Automatic copy on"; })}><span class="track"></span>Send a version each time the lab is saved</button></div>
      {:else if gh.connected && role === "admin"}
        <p class="ad-note">GitHub account {gh.account}</p>
        <div class="ad-line"><Field label="Repository" id="gv-repo"><input id="gv-repo" class="ds-input" bind:value={repoName} /></Field><button class="ds-btn" onclick={() => act(say, () => lpost(labPath, "/github/create", { name: repoName.trim() || undefined }), (r) => { load(); return `Repository created: ${r.web}`; })}>Create private repository</button></div>
      {:else if gh.pending && role === "admin"}
        <p class="ad-note">Open <a href={gh.url} target="_blank" rel="noopener">{gh.url}</a> and enter this code:</p><div class="code">{gh.code}</div>
      {:else if role === "admin"}
        <div><button class="ds-btn" onclick={() => act(say, () => lpost(labPath, "/github/connect", {}), (r) => (r.connected ? "GitHub connected" : "Enter the code shown here on github.com"))}>Connect GitHub</button></div>
      {/if}
      <details>
        <summary>Use another Git server</summary>
        <div class="ad-line"><Field label="Address" id="gv-url" hint="Like git@server:you/repo.git"><input id="gv-url" class="ds-input mono" bind:value={url} /></Field>
          <button class="ds-btn" disabled={!url.trim()} onclick={() => act(say, () => lpost(labPath, "/git/remote", { url: url.trim() }), "Address saved")}>Save address</button></div>
        <p class="ad-note">{remote.key_error || "Add this key on that server, with the right to write:"}</p>
        {#if !remote.key_error}<div class="keyline"><code class="key">{remote.public_key}</code><button class="ds-btn s" onclick={copyKey}>Copy key</button></div>{/if}
      </details>
    </section>{/if}
  {/if}
</div>

<style>
  small { color: var(--muted); font-size: var(--fs-sm); }
  .ds-list > li { padding: var(--sp-2) 0; display: flex; flex-direction: column; align-items: flex-start; gap: var(--sp-1); } .ds-list small { padding-left: var(--sp-6); }
  .head { white-space: normal; text-align: left; }
  .code { font: var(--fw-strong) var(--fs-title) var(--font-mono); letter-spacing: .1em; }
  .diff { width: 100%; margin: var(--sp-2) 0; padding: var(--sp-3); border-radius: var(--r-ctl); background: var(--term-bg); color: var(--term-text); font: var(--fs-sm)/1.5 var(--font-mono); max-height: 340px; overflow: auto; white-space: pre; }
  .diff .add { color: var(--term-add); } .diff .del { color: var(--term-del); } .diff .hunk { color: var(--term-info); } .diff .file { display: block; font-weight: var(--fw-strong); color: var(--term-warn); }
  details { font-size: var(--fs-sm); } summary { width: fit-content; cursor: pointer; text-decoration: underline; text-underline-offset: 2px; } details[open] { display: flex; flex-direction: column; gap: var(--sp-3); } details[open] summary { margin-bottom: var(--sp-3); } details p { margin: var(--sp-3) 0 var(--sp-2); }
  .keyline { display: flex; align-items: flex-start; gap: var(--sp-2); } .key { flex: 1; min-width: 0; overflow-wrap: anywhere; font-size: var(--fs-xs); padding: var(--sp-2) var(--sp-3); border-radius: var(--r-ctl); background: var(--panel-2); }
</style>
