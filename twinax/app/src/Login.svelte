<script>
  // Sign-in. It signs in through the platform's own API, so the same session works everywhere.
  import Message from "./ds/Message.svelte";
  import { onMount } from "svelte";
  import { i_eye as Eye, i_eye_off as EyeOff } from "./lib/lucide.js";
  import { signinSentence } from "./lib/api.js";
  import { ask, ownWindow } from "./lib/desktop.js";
  let username = $state("");
  let password = $state("");
  let seen = $state(false);                     // the password shown as typed
  let err = $state("");
  let busy = $state(false);
  const next = (() => { const n = new URLSearchParams(location.search).get("next") || "/"; return /^\/(?![\/\\])/.test(n) ? n : "/"; })();   // a path on this server only: never //host or /\\host

  let first = $state(null);                     // a fresh install: name the default account (only while it is unchanged)
  let note = $state("");                        // the server's account store is not ready yet: said, never a silent refusal
  onMount(() => {
    document.title = "Sign in · twinax lab";
    fetch("/api/twinax/firstrun", { cache: "no-store" }).then((r) => (r.ok ? r.json() : null)).then((j) => { if (j?.data?.default) first = j.data.user; note = j?.data?.accounts || ""; }).catch(() => {});
  });

  async function submit(e) {
    e.preventDefault();
    if (!username || !password) { err = "Enter your user name and password."; return; }
    busy = true; err = "";
    try {
      const r = await fetch("/api/auth/login", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, password, html5: "-1" }) });
      const j = await r.json().catch(() => ({}));
      if (r.ok && j.status === "success") {
        // land on the lab browser, not inside the lab left open last time: the user picks (running devices keep running)
        if (next === "/") await fetch("/api/twinax/lab/close", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-Requested-With": "twinax" }, body: "{}" }).catch(() => {});
        location.href = next; return;
      }
      // a wrong name or password (the API's 90014) in twinax's own words: the API's sentence names the old platform's
      // default account, which no twinax server has (second pass 12-08, P-37); scripts still read the API's text.
      // A 502/503 with no message while the server restarts is not a wrong password (C1-09).
      err = signinSentence(j.message);
    } catch (er) { err = "The server did not answer."; } finally { busy = false; }
  }
</script>

<div class="page">
  {#if ownWindow()}<div class="winhead"></div>{/if}
  <form class="box" data-login onsubmit={submit}>
    <div class="brand"><img class="lockup l" src="/brand/lockup-light.png" alt="twinax lab" width="280" height="130" /><img class="lockup d" src="/brand/lockup-dark.png" alt="twinax lab" width="280" height="130" /></div>
    <h1>Sign in</h1>
    <label class="ds-field"><span>User name</span><!-- svelte-ignore a11y_autofocus --><input class="ds-input" name="username" autocomplete="username" autofocus bind:value={username} /></label>
    <label class="ds-field"><span>Password</span><span class="pw"><input class="ds-input" name="password" type={seen ? "text" : "password"} autocomplete="current-password" bind:value={password} />
      <button type="button" class="ds-btn quiet icon s" aria-pressed={seen} aria-label="Show password" title={seen ? "Hide password" : "Show password"} onclick={() => (seen = !seen)}>{#if seen}<EyeOff size={16} />{:else}<Eye size={16} />{/if}</button></span></label>
    {#if first}<p class="first" data-firstrun>First sign-in: user <b>{first}</b>, password <b>twinax</b>. You choose your own password right after.</p>{/if}
    {#if note}<Message tone="bad" data-accounts-note>{note}</Message>{/if}
    {#if err}<Message tone="bad">{err}</Message>{/if}
    {#if err === signinSentence("(90014)")}<p class="first" data-forgot>Forgot the administrator password? As root on the server: <code>python3 /opt/twinax/accounts.py admin NAME</code></p>{/if}
    <button class="ds-btn primary" type="submit" disabled={busy}>{busy ? "Signing in" : "Sign in"}</button>
    {#if ownWindow()}<button class="ds-btn quiet" type="button" data-change-server onclick={() => ask("servers")}>Change server</button>{/if}
  </form>
</div>

<style>
  /* the rack photograph fills the page; the form sits on its dark, out-of-focus side */
  .page { min-height: 100%; display: grid; align-items: center; padding: var(--sp-6) max(6vw, var(--sp-4));
          background: var(--term-bg) image-set(url("/brand/login-rack-1280.webp") 1x, url("/brand/login-rack-1920.webp") 2x) right center / cover no-repeat; }
  @media (min-width: 1400px) { .page { background-image: url("/brand/login-rack-1920.webp"); } }
  @media (max-aspect-ratio: 1/1) { .page { background-position: 25% center; } }   /* portrait: keep the card on the dark side */
  .winhead { position: fixed; inset: 0 0 auto; height: var(--win-h); }
  :global(:root[data-desktop]:has(.winhead)) { --top-text: var(--shell-text); }   /* the window's buttons lie on the dark photograph */
  .box { width: min(380px, 100%); background: var(--panel); border: 1px solid var(--border); border-radius: var(--r-box); box-shadow: var(--shadow-2);
         padding: var(--sp-7) var(--sp-7) var(--sp-6); display: flex; flex-direction: column; gap: var(--sp-4); }
  /* the owner's whole logo (12-24: the arch alone, cut from it, read as a stray shape), light or dark with the theme */
  .brand { display: flex; justify-content: center; margin-bottom: var(--sp-2); }
  .lockup { width: 240px; height: auto; } .lockup.d { display: none; }
  :global(:root[data-theme="dark"]) .lockup.l { display: none; } :global(:root[data-theme="dark"]) .lockup.d { display: block; }
  h1 { margin: 0; font: var(--fw-display) var(--fs-title)/1.2 var(--font-display); color: var(--text); }
  .pw { position: relative; display: block; } .pw .ds-input { width: 100%; padding-right: var(--sp-8); } .pw .ds-btn { position: absolute; right: var(--sp-1); top: 50%; height: 30px; margin: 0; translate: 0 -50%; }
  .ds-field > span:first-child { font: var(--fw-strong) var(--fs-xs)/1.3 var(--font-ui); color: var(--muted); }
  .ds-input { height: 40px; }
  .ds-btn { height: 40px; margin-top: var(--sp-1); }
  .first { margin: 0; padding: var(--sp-2) var(--sp-3); border-radius: var(--r-ctl); background: var(--info-soft); color: var(--info-text); font-size: var(--fs-sm); }
</style>
