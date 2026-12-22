<script>
  // First sign-in with the default account (admin / twinax): the user chooses a new password before going on. The popup
  // cannot be dismissed: the default password must not stay (user 2026-12-01).
  import Dialog from "./ds/Dialog.svelte";
  import Field from "./ds/Field.svelte";
  import Button from "./ds/Button.svelte";
  import { i_eye as Eye, i_eye_off as EyeOff } from "./lib/lucide.js";
  import { get, post, request } from "./lib/api.js";
  import { followRestore, restoreOffer } from "./lib/restore.js";

  // forced = the default account's first sign-in (cannot be closed); otherwise any user's own password change (audit M39)
  let { user = "admin", ondone = () => {}, forced = true, oncancel = () => {} } = $props();
  let seen = $state(false), pw = $state(""), again = $state(""), err = $state(""), busy = $state(false);
  const problem = $derived(!pw ? "" : pw.length < 8 ? "Use at least 8 characters." : pw === "twinax" ? "Choose a password other than the default."
                            : again && again !== pw ? "The two passwords are not the same." : "");
  // A move from another server: its backup, copied into the backups folder, brings its accounts with their own passwords;
  // choosing a password first would keep this account and leave the backup's out (cutover 12-10)
  let backup = $state(null), said = $state(""), restoring = $state(false);
  $effect(() => { if (forced) get("/manage/backups").then((d) => { ({ backup, said } = restoreOffer(d)); }).catch(() => {}); });

  async function restore() {
    restoring = true; err = "";
    try {
      await post("/manage/backups/restore", { name: backup.name });
      await followRestore(get);
    } catch (er) { if (er.code !== 401) { err = er.message || "The server did not answer."; restoring = false; return; } }
    location.reload();                     // sign in with the backup's password
  }

  async function save(e) {
    e?.preventDefault?.();
    if (problem || !pw || pw !== again) { err = problem || "Type the new password twice."; return; }
    busy = true; err = "";
    try {
      await request(`/api/users/${encodeURIComponent(user)}`, { method: "PUT", body: JSON.stringify({ password: pw }) });
      if (forced && (await get("/firstrun")).default) throw new Error("The password did not change. Try again.");
      ondone();
    } catch (er) { err = er.message || "The server did not answer."; } finally { busy = false; }
  }
</script>

<Dialog open title={forced ? "Choose a new password" : "Change password"} size="s" canClose={() => !forced} onclose={oncancel}>
  <form class="fp" onsubmit={save}>
    {#if forced}<p>You signed in with the default account <b>{user}</b>. Choose your own password to continue.</p>
    {:else}<p>A new password for <b>{user}</b>. Your other sessions are signed out.</p>{/if}
    <Field label="New password" id="fp-new" error={problem && pw && !again ? problem : ""}><span class="eye"><input id="fp-new" class="ds-input" type={seen ? "text" : "password"} autocomplete="new-password" bind:value={pw} /><button type="button" class="ds-btn quiet icon" aria-pressed={seen} aria-label={seen ? "Hide the passwords" : "Show the passwords"} title={seen ? "Hide the passwords" : "Show the passwords"} onclick={() => (seen = !seen)}>{#if seen}<EyeOff size={16} />{:else}<Eye size={16} />{/if}</button></span></Field>
    <Field label="New password again" id="fp-again" error={err || (again ? problem : "")}><input id="fp-again" class="ds-input" type={seen ? "text" : "password"} autocomplete="new-password" bind:value={again} /></Field>
    <button type="submit" hidden aria-label="Save password"></button>
    {#if said}<p>{said}.{backup ? "" : " This account is still the default one."}</p>{/if}
    {#if backup}<p>Moving from another server? Restore its backup from {new Date(backup.created * 1000).toLocaleString()} instead: its labs and accounts come back, and you sign in with its password.</p>{/if}
  </form>
  {#snippet footer()}{#if backup}<Button disabled={busy || restoring} onclick={restore}>{restoring ? "Restoring" : "Restore the backup"}</Button>{/if}{#if !forced}<Button disabled={busy} onclick={oncancel}>Cancel</Button>{/if}<Button variant="primary" disabled={busy || restoring || !!problem || !pw || pw !== again} onclick={save}>{busy ? "Saving" : "Save password"}</Button>{/snippet}
</Dialog>

<style>
  .fp { display: flex; flex-direction: column; gap: var(--sp-4); }
  .fp p { margin: 0; color: var(--muted); font-size: var(--fs-md); }
  .fp p b { color: var(--text); }
  .eye { display: flex; gap: var(--sp-1); } .eye input { flex: 1; }
  #fp-again { width: calc(100% - var(--ctl-h) - var(--sp-1)); }   /* as wide as the field above, which has the eye beside it */
</style>
