<script>
  // Automation: the lab as a file (download, create from a file), the device inventory for Ansible, the command line, API tokens.
  import Message from "../ds/Message.svelte";
  import Field from "../ds/Field.svelte";
  import Empty from "../ds/Empty.svelte";
  import Wait from "../ds/Wait.svelte";
  import { day0Said } from "../lib/day0.js";
  import { onMount, untrack } from "svelte";
  import { copyText, SELECTED } from "../lib/copy.js";
  import { get, post, request } from "../lib/api.js";
  import { lget, peek, lpost, lurl, act, look, next, poll, when } from "./kit.js";
  import { macFault } from "../lib/commands.js";
  import { deviceState, LABEL, LOOK } from "../lib/devstate.js";
  import { templateLabel } from "../lib/format.js";

  let { view = "labfile", live = {}, labPath, devices = [], confirm = () => {} } = $props();
  const lab0 = untrack(() => labPath);           // the lab this panel opened on: its cached answers fill the first draw
  let msg = $state(null), lab = $state(peek(lab0, "/lab") || null), web = $state(peek(lab0, "/web/nodes") || []), macs = $state({}), toks = $state(peek(null, "/token") || null), newTok = $state(null), tokName = $state("");
  let file = $state(null), newName = $state(""), picker = $state(null), ssh = $state(null);
  const say = (m) => (msg = next(msg, m));
  const load = () => look(say, async () => {
    if (view === "inventory") {
      [lab, web] = await Promise.all([lget(labPath, "/lab"), lget(labPath, "/web/nodes")]);
      if (!Object.keys(macs).length) {
        const d = await request(`/api/labs${lab.lab}/nodes`);
        macs = Object.fromEntries(Object.values(d || {}).filter((n) => n.type === "qemu").map((n) => [n.id, n.firstmac || ""]));
      }
    } else if (view === "cli") [lab, ssh] = await Promise.all([lget(labPath, "/lab"), get("/ssh").catch(() => null)]);
    else if (view === "tokens") toks = await lget(null, "/token");
  });
  onMount(() => poll(load, 6000));
  function save(name, data) {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([data], { type: "application/octet-stream" }));
    a.download = name; a.click(); URL.revokeObjectURL(a.href);
  }
  async function exportLab(as) {
    try {
      const d = await lget(labPath, `/labs/file${as ? `?as=${as}` : ""}`);
      save(d.name, d.text);
    } catch (e) { say({ bad: true, text: e.message }); }
  }
  async function testbed() {                      // devices reached on their consoles, each with its saved login when it has one
    try {
      const d = await lget(labPath, "/labs/testbed");
      save(d.name, d.text);
    } catch (e) { say({ bad: true, text: e.message }); }
  }
  let toldOf = $state(null);                     // what the last file for another tool leaves out, or needs there
  async function exportTo(as) {
    msg = toldOf = null;
    try {
      const d = await lget(labPath, `/labs/to?as=${as}`);
      save(d.name, Uint8Array.from(atob(d.data), (c) => c.charCodeAt(0)));
      toldOf = d.notes;
      say({ text: `${d.name} is downloaded. What to do there, and what stays here, is listed below.` });
    } catch (e) { say({ bad: true, text: e.message }); }
  }
  async function importLab() {
    let text;                                    // corrected on the disk since it was chosen: the browser reads it no more
    try { text = await file.text(); } catch (e) { file = null; say({ bad: true, text: "The file changed since it was chosen. Choose it again." }); return; }
    let what = { file: text };
    if (/\.json$/i.test(file.name)) { try { what = { topology: JSON.parse(text) }; } catch (e) { say({ bad: true, text: "This is not a twinax lab file." }); return; } }
    act(say, () => lpost(labPath, "/topology/import", { path: "/", name: newName.trim() || what.topology?.name, ...what }), (r) => `Created ${r.lab}.${day0Said(r)}${r.left_out ? ` Not as in the file: ${r.left_out.join("; ")}.` : ""}`);
  }
  async function saveMac(id, v) {
    v = v.trim();
    const fault = macFault(v);
    if (fault) { say({ bad: true, text: fault }); return; }
    try {
      await request(`/api/labs${lab.lab}/nodes/${id}`, { method: "PUT", body: JSON.stringify({ firstmac: v }) });
      say({ text: "MAC address saved. It applies at the next start." });
    } catch (e) { say({ bad: true, text: e.message }); }
  }
  const addr = (id) => web.find((w) => w.node === id)?.address || "–";
  const short = $derived((lab?.lab || "/lab.yaml").replace(/^\//, "").replace(/\.yaml$/, ""));
  const word = $derived(/^[\w./-]+$/.test(short) ? short : `'${short.replace(/'/g, `'\\''`)}'`);      // one word for the shell, whatever the name holds
  const setup = $derived(`chmod +x twinax\nexport TWINAX_URL=${location.origin}\nexport TWINAX_TOKEN=<your token>      # Automation > API tokens\n\n./twinax status\n./twinax export ${word} -o lab.yaml\n./twinax deploy lab.yaml --name copy --start --wait 300\n./twinax check ${word} checks.yml\n./twinax apply lab.yaml --lab ${word} --dry-run`);
  // the token is shown once: a "Copied" that did not copy would lose it
  const copy = async (t, el) => say((await copyText(t, el)) ? { text: "Copied" } : { bad: true, text: el ? SELECTED : "Select the text and copy it" });
  async function newToken() {
    const r = await act(say, () => post("/token", { name: tokName.trim() || "token" }), "Token created");
    if (r) { newTok = r.token; tokName = ""; load(); }
  }
</script>

<div class="ad">
  {#if msg}<Message tone={msg.bad ? "bad" : "ok"}>{msg.text}</Message>{/if}
  {#if view === "labfile"}
    <section>
      <h3>Download this lab</h3>
      <button class="ds-btn primary" onclick={() => exportLab()}>Download</button>
      <button class="ds-btn" onclick={() => exportLab("unl")}>Download as .unl</button>
    </section>
    <section class="ad-sec">
      <h3>Download it for another tool</h3>
      <div class="ad-row">
        {#each [["gns3", "GNS3"], ["containerlab", "containerlab"], ["netlab", "netlab"]] as [as, name] (as)}<button class="ds-btn" data-to={as} onclick={() => exportTo(as)}>{name}</button>{/each}
      </div>
      {#if toldOf?.length}<ul data-told>{#each toldOf as n}<li>{n}</li>{/each}</ul>{/if}
    </section>
    <section class="ad-sec">
      <h3>Create a lab from a file</h3>
      <div class="ad-line">
        <div class="ds-field"><span>File</span><button class="ds-btn" onclick={() => picker.click()}>{file ? file.name : "Choose a file"}</button><input bind:this={picker} type="file" accept=".yaml,.yml,.unl,.virl,.conf,.json" hidden onchange={(e) => { file = e.target.files[0] || file; e.target.value = ""; }} /></div>
        <Field label="Name of the new lab" id="au-name"><input id="au-name" class="ds-input" placeholder="The name in the file" bind:value={newName} /></Field>
        <button class="ds-btn" disabled={!file} onclick={importLab}>Create lab</button>
      </div>
    </section>
  {:else if view === "inventory"}
    {#if !lab}<Wait />
    {:else if !lab.nodes.length}<Empty text="This lab has no devices." />
    {:else}
      <div class="ad-head end"><a class="ds-btn s" download="inventory.ini" href={lurl(labPath, "/inventory?format=ansible")}>Download for Ansible</a><button class="ds-btn s" data-testbed onclick={testbed}>Download for pyATS</button></div>
      <table class="ds-table"><thead><tr><th>Device</th><th>Type</th><th>State</th><th>Address</th><th class="num">Boot time</th><th>First MAC address</th></tr></thead><tbody>
        {#each lab.nodes as n (n.id)}
          {@const st = deviceState(live, n.id).name}
          <tr data-inv={n.id}><td><b>{n.name}</b></td><td class="muted">{templateLabel(n.template, devices, n.image)}</td><td><span class="ds-state {LOOK[st]}">{LABEL[st]}</span></td>
            <td class="mono">{addr(n.id)}</td><td class="num">{n.boot_s != null ? `${n.boot_s} s` : "–"}</td>
            <td>{#if macs[n.id] !== undefined}<input class="ds-input mono mac" aria-label={`First MAC address of ${n.name}`} value={macs[n.id]} placeholder="Automatic" onchange={(e) => saveMac(n.id, e.target.value)} />{:else}<span class="muted">Automatic</span>{/if}</td></tr>
        {/each}
      </tbody></table>
    {/if}
  {:else if view === "cli"}
    <section>
      <h3>The command line</h3>
      <p class="ad-note">Python 3. YAML files need PyYAML.</p>
      <a class="ds-btn primary" href="/static/twinax-cli.py" download="twinax">Download</a>
    </section>
    <section class="ad-sec">
      <div class="ad-head"><h3>First commands</h3><button class="ds-btn s" onclick={(e) => copy(setup, e.currentTarget.parentElement.nextElementSibling)}>Copy</button></div>
      <pre class="code">{setup}</pre>
    </section>
    {#if ssh?.on}
      {@const line = `ssh -p ${ssh.port} ${ssh.user}@${location.hostname}`}
      {@const steps = `${line}\nlist\nopen ${short}/${lab?.nodes?.[0]?.name || "R1"}`}
      <section class="ad-sec" data-ssh>
        <div class="ad-head"><h3>Consoles in your own terminal</h3><button class="ds-btn s" onclick={(e) => copy(line, e.currentTarget.parentElement.nextElementSibling)}>Copy</button></div>
        <pre class="code">{steps}</pre>
      </section>
    {/if}
  {:else}
    <form class="ad-line" onsubmit={(e) => { e.preventDefault(); newToken(); }}>
      <Field label="Name of a new token" id="au-tok"><input id="au-tok" class="ds-input" bind:value={tokName} /></Field>
      <button class="ds-btn primary">Create token</button>
    </form>
    {#if newTok}<div class="newtok" role="status"><span>Copy it now: it is not shown again.</span><code>{newTok}</code><button class="ds-btn s" onclick={(e) => copy(newTok, e.currentTarget.previousElementSibling)}>Copy</button></div>{/if}
    {#if !toks}<Wait rows={3} />
    {:else if toks.length}
      <table class="ds-table"><thead><tr><th>Token</th><th>Created</th><td></td></tr></thead><tbody>
        {#each toks as t (t.id ?? t.name)}<tr><td><b>{t.name}</b></td><td class="muted">{when(t.created)}</td>
          <td class="acts"><button class="ds-btn s danger" onclick={() => confirm(`Revoke the token "${t.name}"? Scripts using it stop working.`, () => act(say, () => post("/token/revoke", { name: t.name, id: t.id }), () => { newTok = null; load(); return "Token revoked"; }))}>Revoke</button></td></tr>{/each}
      </tbody></table>
    {:else}<Empty text="No tokens yet." />{/if}
  {/if}
</div>

<style>
  [data-told] { margin: var(--sp-3) 0 0; padding-left: var(--sp-5); overflow-wrap: anywhere; } [data-told] li + li { margin-top: var(--sp-1); }
  .ad-head.end { justify-content: flex-end; }
  .mac { width: 100%; min-width: 170px; height: var(--ctl-h-s); }
  .code { margin: var(--sp-3) 0 0; padding: var(--sp-3) var(--sp-4); border-radius: var(--r-ctl); background: var(--term-bg); color: var(--term-text); font: var(--fs-sm)/1.6 var(--font-mono); white-space: pre-wrap; }
  .newtok { display: flex; align-items: center; gap: var(--sp-3); flex-wrap: wrap; padding: var(--sp-2) var(--sp-3); border-radius: var(--r-ctl); background: var(--warn-soft); color: var(--warn-text); font-size: var(--fs-sm); }
  .newtok code { flex: 1; overflow-wrap: anywhere; color: var(--text); }
</style>
