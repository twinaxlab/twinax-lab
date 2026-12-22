<script>
  // Firefox is not supported yet (owner 12-04): the canvas lags behind a drag there. Shown instead of the app until it is
  // confirmed good there; then this page goes and Firefox is listed again.
</script>

<div class="page">
  <div class="box" data-unsupported>
    <img class="lockup l" src="/brand/lockup-light.png" alt="twinax lab" width="280" height="130" /><img class="lockup d" src="/brand/lockup-dark.png" alt="twinax lab" width="280" height="130" />
    <h1>Firefox is not supported yet</h1>
    <p>Open twinax lab in a Chromium-based browser, such as Chrome or Edge.</p>
  </div>
</div>

<style>
  .page { min-height: 100%; display: grid; place-items: center; padding: var(--sp-6); background: var(--bg); }
  .box { width: min(420px, 100%); background: var(--panel); border: 1px solid var(--border); border-radius: var(--r-box); box-shadow: var(--shadow-2);
         padding: var(--sp-7); display: flex; flex-direction: column; gap: var(--sp-3); text-align: center; }
  .lockup { width: 200px; height: auto; align-self: center; margin-bottom: var(--sp-2); } .lockup.d { display: none; }
  :global(:root[data-theme="dark"]) .lockup.l { display: none; } :global(:root[data-theme="dark"]) .lockup.d { display: block; }
  h1 { margin: 0; font: var(--fw-display) var(--fs-title)/1.2 var(--font-display); color: var(--text); }
  p { margin: 0; color: var(--muted); font-size: var(--fs-md); }
</style>
