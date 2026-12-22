<script>
  // The Console login section of a device whose saved config is typed in at its console behind a login (brief DEC-C,
  // lane L6c: vSRX, vMX, vEOS, SR OS, VyOS, ...). Opens filled with the saved user name, else the vendor's public factory
  // one; the password is never sent back, so its field opens empty and is required until one is saved. "Boot from saved"
  // signs in with these. Kept with the lab's other device settings on the server, never in the lab file.
  import { untrack } from "svelte";
  import { get, post } from "./lib/api.js";
  import { loginForm, loginError, loginBody } from "./lib/decc.js";

  let { node, editable = true } = $props();
  let info = $state(null), form = $state(loginForm(null)), err = $state(""), said = $state(""), busy = $state(false), loadedFor = null;
  // a read that failed is not "this device has no login": what was shown stays, a Retry is offered, and a failure that
  // comes back late for another device changes nothing here (audit 12-08, M86)
  // `of`: the device the shown form belongs to. A new device starts with an empty form and no Save until its own read
  // came back: the previous device's form, kept while the read was pending or failed, was saved under the new device's
  // id (Codex part 3, C12)
  let failed = $state(false), of = $state(null);
  $effect(() => {
    const key = `${node.id}|${node.template}|${node.image}`;
    untrack(() => { if (key !== loadedFor) { loadedFor = key; load(); } });
  });
  async function load() {
    const id = node.id;
    err = ""; said = ""; failed = false;
    if (of !== id) { info = null; form = loginForm(null); of = null; }
    try {
      const all = await get("/configs/decc/logins");
      if (id !== node.id) return;
      info = all?.[String(id)] || null;           // none: not a login device, no section
      form = loginForm(info);
      of = id;
    } catch (e) {
      if (id !== node.id) return;                 // the answer of a device no longer shown
      failed = true;
    }
  }
  const changed = $derived(!!info && !!loginBody(form, info, node.id));
  async function save() {
    err = loginError(form); said = "";
    const body = loginBody(form, info, node.id);
    if (err || !body || of !== node.id) return;
    const id = node.id;
    busy = true;
    try {
      const r = await post("/configs/decc/login", body);
      if (id !== node.id) return;                 // answered after another device was chosen: nothing of it shown here
      info = { ...info, user: r.user, has_password: r.has_password, no_password: r.no_password, has_enable: r.has_enable, no_enable: r.no_enable, has_licence: r.has_licence };
      form = loginForm(info);
      said = "Saved";
    } catch (e) { err = e.message; }
    finally { busy = false; }
  }
</script>

{#if failed}
<section class="sec" data-login-failed>
  <h4>Console login</h4>
  <p class="hint">Its sign-in settings could not be read. <button class="ds-btn s" onclick={load}>Retry</button></p>
</section>
{/if}
{#if info}
<section class="sec" data-login>
  <h4>Console login</h4>
  {#if info.factory_user}<p class="hint">The factory user name is {info.factory_user}.</p>{/if}
  <label class="ds-field"><span class="lbl">User name</span>
    <input class="ds-input" autocomplete="off" spellcheck="false" bind:value={form.user} disabled={!editable} /></label>
  <label class="ds-field"><span class="lbl">Password{form.needsPassword || form.noPassword ? "" : " (saved; type to replace)"}</span>
    <input class="ds-input" type="password" autocomplete="new-password" required={form.needsPassword && !form.noPassword} bind:value={form.password} disabled={!editable || form.noPassword} /></label>
  <label class="check"><input type="checkbox" data-no-password bind:checked={form.noPassword} disabled={!editable} /> No password</label>
  {#if info.enable_asked}
  <label class="ds-field"><span class="lbl">Enable secret{info.has_enable ? " (saved; type to replace)" : ""}</span>
    <input class="ds-input" type="password" autocomplete="new-password" data-enable bind:value={form.enable} disabled={!editable || form.noEnable || form.dropEnable} /></label>
  <label class="check"><input type="checkbox" data-no-enable bind:checked={form.noEnable} disabled={!editable || form.dropEnable} /> Its enable secret is empty</label>
  {#if info.has_enable}
  <label class="check"><input type="checkbox" data-drop-enable bind:checked={form.dropEnable} disabled={!editable || form.noEnable} /> Remove the saved enable secret</label>
  {/if}
  {/if}
  {#if info.licence_asked}
  <label class="ds-field"><span class="lbl">Licence{info.has_licence ? " (saved; paste to replace)" : ""}</span>
    <textarea class="ds-input" rows="4" spellcheck="false" data-licence bind:value={form.licence} disabled={!editable || form.dropLicence}></textarea></label>
  {#if info.has_licence}
  <label class="check"><input type="checkbox" data-drop-licence bind:checked={form.dropLicence} disabled={!editable} /> Remove the saved licence</label>
  {/if}
  {/if}
  {#if form.needsPassword && !form.noPassword && info.has_config}<p class="hint warn">Boot from saved needs this device's password.</p>{/if}
  {#if info.enable_asked && !info.has_enable && !form.noEnable && info.has_config}<p class="hint warn">Boot from saved needs this device's enable secret when it asks for one.</p>{/if}
  {#if err}<p class="hint bad" role="alert">{err}</p>{:else if said}<p class="hint">{said}</p>{/if}
  {#if editable && changed}
    <div class="row">
      <button class="ds-btn s" onclick={() => { form = loginForm(info); err = ""; }}>Undo changes</button>
      <button class="ds-btn s primary" data-save-login disabled={busy} onclick={save}>Save</button>
    </div>
  {/if}
</section>
{/if}

<style>
  .sec { display: flex; flex-direction: column; gap: var(--sp-2); padding-top: var(--sp-3); border-top: 1px solid var(--border); }
  h4 { margin: 0; font: var(--fw-strong) var(--fs-sm) var(--font-ui); color: var(--text); }
  .lbl { font: var(--fw-strong) var(--fs-xs)/1.3 var(--font-ui); color: var(--muted); }
  .check { display: flex; align-items: center; gap: var(--sp-2); font-size: var(--fs-xs); color: var(--text); }
  .hint { margin: 0; color: var(--muted); font-size: var(--fs-xs); }
  .hint.warn { color: var(--warn-text); } .hint.bad { color: var(--bad-text); }
  .row { display: flex; justify-content: flex-end; gap: var(--sp-2); }
</style>
