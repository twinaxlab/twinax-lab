<script>
  // The session ended while something is being written: the page stays, and one popup says so (Duet C-105, C-408: a laptop back
  // from sleep went to the sign-in page at once and what was typed was gone). It closes by itself after the sign-in.
  import Dialog from "./ds/Dialog.svelte";
  import { get, session } from "./lib/api.js";
  let open = $state(false), other = $state(""), typedIn = null;
  const wrote = new WeakSet();
  // a popup something was typed or chosen in, or a text of several lines written outside one; a console's own hidden field is not one
  const writing = () => !!typedIn?.isConnected && typedIn.open || [...document.querySelectorAll("textarea:not(.xterm-helper-textarea)")].some((t) => wrote.has(t) && !t.closest("dialog"));
  session.ended = () => open || (open = writing() || !!session.unsent?.());      // or edits drawn while the line was down still wait to be sent (Duet C-104)
  // somebody else signed in meanwhile: what waits here is never saved under their name (Duet V-49)
  session.other = (name) => { if (open || writing() || session.unsent?.()) { other = name; open = true; } else location.reload(); };
  async function back() {
    if (!open) return;
    try {
      const me = (await get("/status")).user?.username || "";
      other = session.user && me !== session.user ? me : "";
      open = !!other;
    } catch (e) { /* asked again at the next look */ }
  }
</script>

<svelte:window onfocus={back} />
<svelte:document oninputcapture={(e) => { wrote.add(e.target); typedIn = e.target.closest?.("dialog") || typedIn; }} onclosecapture={(e) => { if (e.target === typedIn) typedIn = null; }} />
{#if open}<Dialog open title={other ? "Another account is signed in" : "Your session ended"} size="s" data-dialog="signedout" canClose={() => !other} onclose={() => (open = false)}>
  <p>{#if other}{other} is signed in now. What you did is still here: sign in as {session.user}, then come back.{:else}What you did is still here. Sign in again in a new tab, then come back.{/if}</p>
  {#snippet footer()}{#if other}<button class="ds-btn" onclick={() => location.reload()}>Discard and reload</button>{/if}<a class="ds-btn primary" href="/login" target="_blank" rel="opener">Sign in</a>{/snippet}
</Dialog>{/if}
