<script>
  // The one frame of every page (look work 2026-12-19): the places of twinax, then the theme, Settings and the account.
  // Machines and People are an administrator's (the server refuses them to anyone else).
  import Menu from "./Menu.svelte";
  import { ACCOUNT } from "./lib/commands.js";
  import { prefetch, prefetchStore } from "./panels/kit.js";
  import { i_network as Network, i_book_open as Book, i_package as Package, i_server as Server, i_users as Users, i_settings as Settings, i_moon as Moon, i_sun as Sun } from "./lib/lucide.js";
  let { page = "labs", me = null, dark = false, commands = [], ctx, onGo = () => {}, onTheme = () => {} } = $props();
  const PLACES = [["labs", "Labs", Network], ["examples", "Examples", Book], ["images", "Images", Package], ["machines", "Machines", Server], ["people", "People", Users]];
  const places = $derived(PLACES.filter(([id]) => me?.role === "admin" || !["machines", "people"].includes(id)));
  // the account's menu: Change password, About twinax lab, Change server (desktop app), Sign out (help.about is listed by id: its heading in commands.js is the lead's)
  const ORDER = ["file.password", "help.about", "file.server", "file.signout"];
  const items = $derived(commands.filter((c) => c.menu === ACCOUNT || c.id === "help.about").map((c) => ({ ...c, group: c.id === "file.signout" ? 9 : 1 }))
    .sort((a, b) => ORDER.indexOf(a.id) - ORDER.indexOf(b.id)));
  const warm = (id) => (id === "images" ? prefetchStore() : ["machines", "people", "settings"].includes(id) && me?.role === "admin" ? prefetch(null, id) : null);
  let open = $state(false), wrap = $state(null);
  $effect(() => { if (open) queueMicrotask(() => wrap?.querySelector("[data-menu]")?.focus({ preventScroll: true })); });
  const initials = $derived((me?.username || "?").slice(0, 2).toUpperCase());
  function done() { open = false; wrap?.querySelector("button")?.focus(); }
</script>

<svelte:document onpointerdown={(e) => { if (open && !wrap?.contains(e.target)) open = false; }} onkeydown={(e) => { if (e.key === "Escape" && open) done(); }} />

{#snippet place(id, label, Icon)}
  <button class:on={page === id} aria-current={page === id ? "page" : undefined} data-go={id} onpointerenter={() => warm(id)} onfocus={() => warm(id)} onclick={() => onGo(id)}><Icon size={20} />{label}</button>
{/snippet}

<nav class="rail" aria-label="twinax lab" data-rail>
  <span class="logo"><img src="/brand/lockup-dark.png" alt="twinax lab" width="280" height="130" /></span>
  {#each places as [id, label, Icon] (id)}{@render place(id, label, Icon)}{/each}
  <span class="sp"></span>
  <button data-theme-toggle onclick={onTheme}>{#if dark}<Sun size={20} />Light{:else}<Moon size={20} />Dark{/if}</button>
  {@render place("settings", "Settings", Settings)}
  <div class="me" bind:this={wrap}>
    <button class="avatar" data-account title={me?.username || ""} aria-haspopup="menu" aria-expanded={open} aria-label="Account" onclick={() => (open = !open)}><b>{initials}</b></button>
    {#if open}<div class="drop"><p>Signed in as <b>{me?.username}</b>, {me?.role}</p><Menu plain {items} {ctx} onDone={done} /></div>{/if}
  </div>
</nav>

<style>
  .rail { width: 4.75rem; flex: none; display: flex; flex-direction: column; gap: 2px; padding: var(--sp-3) var(--sp-2); background: var(--shell); color: var(--shell-muted); overflow: visible; z-index: 30; }
  .logo { display: grid; place-items: center; margin: 0 auto var(--sp-3); flex: none; } .logo img { width: 60px; height: auto; }   /* the owner's whole logo (12-24); the rail is dark in both themes */
  .rail button { display: flex; flex-direction: column; align-items: center; gap: var(--sp-1); width: 100%; padding: var(--sp-2) 0; border: 0; border-radius: var(--r-ctl); background: none; color: inherit; font: var(--fw-medium) var(--fs-xs)/1.2 var(--font-ui); cursor: pointer; }
  .rail button:hover { color: var(--shell-text); }
  .rail button.on { background: var(--shell-on); color: var(--shell-text); }
  .rail button:focus-visible { outline: 2px solid var(--shell-text); outline-offset: -2px; }
  .sp { flex: 1; }
  .me { position: relative; }
  .rail .avatar { padding: var(--sp-1) 0; }
  .avatar b { display: grid; place-items: center; width: 32px; height: 32px; border-radius: 50%; border: 1px solid var(--shell-muted); color: var(--shell-text); font: var(--fw-strong) var(--fs-xs) var(--font-ui); }
  .drop { position: absolute; left: calc(100% + var(--sp-2)); bottom: 0; min-width: 240px; padding: var(--sp-1); background: var(--panel); color: var(--text); border: 1px solid var(--border); border-radius: var(--r-box); box-shadow: var(--shadow-2); }
  .drop p { margin: 0; padding: var(--sp-2) var(--sp-3); color: var(--muted); font-size: var(--fs-sm); } .drop p b { color: var(--text); }
  .drop :global(.item) { flex-direction: row; font: var(--fs-md) var(--font-ui); color: var(--text); } .drop :global(.item:hover) { color: var(--accent-text); }
  @media (max-height: 620px) { .logo { margin-bottom: var(--sp-1); } .rail button { padding: var(--sp-1) 0; } }
</style>
