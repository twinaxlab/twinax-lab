<script>
  // Settings (look work 2026-12-19): a page of its own. What is yours (appearance, consoles), then this server's pages for an
  // administrator. One setting is one row: its name on the left, its choice on the right. Machines and People are pages of
  // their own in the rail.
  import { STREAK } from "./lib/symbols.js";
  import Message from "./ds/Message.svelte";
  import { onMount } from "svelte";
  import { iconUrl } from "./lib/devicons.js";
  import { symbolsSvg } from "./lib/symbolDefs.js";
  import DeviceIcon from "./DeviceIcon.svelte";
  import { TERM_SCHEMES } from "./lib/consoles.js";
  import { i_info as Info } from "./lib/lucide.js";
  import { i_palette as Palette } from "./lib/lucide.js";
  import { normalize as normTheme, PREVIEW, ACCENT_SWATCH, SCALES, normScale } from "./lib/theme.js";
  import { i_database as Database } from "./lib/lucide.js";
  import { i_terminal as Terminal } from "./lib/lucide.js";
  import Confirm from "./ds/Confirm.svelte";
  import Field from "./ds/Field.svelte";
  import Segmented from "./ds/Segmented.svelte";
  import BackupsPage from "./admin/Backups.svelte";
  import L6gLogs from "./admin/L6gLogs.svelte";
  import L6gUpdate from "./admin/L6gUpdate.svelte";
  import L6gSystem from "./admin/L6gSystem.svelte";
  import MoveIn from "./admin/MoveIn.svelte";
  import ImageSources from "./admin/ImageSources.svelte";
  import { i_package as Package } from "./lib/lucide.js";
  import { i_arrow_down_to_line as Download } from "./lib/lucide.js";
  import L6gHelpers from "./L6gHelpers.svelte";
  import { inDesktop } from "./lib/l6g.js";
  import { i_scroll_text as ScrollText } from "./lib/lucide.js";
  import { i_refresh_cw as RefreshCw } from "./lib/lucide.js";
  import { i_globe as Globe } from "./lib/lucide.js";
  import { i_cloud as Cloud } from "./lib/lucide.js";
  import NatCloud from "./admin/NatCloud.svelte";
  import { forget, lget, peek } from "./panels/kit.js";
  import { get, post } from "./lib/api.js";
  import { batches, ICON_MAX } from "./lib/packs.js";
  import { count } from "./lib/format.js";
  import { staleFocus } from "./lib/admin.js";
  const SCHEME_NAMES = { midnight: "Midnight", green: "Green screen", amber: "Amber", paper: "Paper" };   // the colours are the console's own (lib/consoles.js)

  let { tab = $bindable("appearance"), theme = "light", layout = {}, act = () => {}, setLayout = () => {}, role = "admin", onAbout = () => {} } = $props();
  const YOURS = [["appearance", "Appearance", Palette], ["consoles", "Consoles", Terminal]];
  const SERVER = [["backups", "Backups", Database], ["movein", "Move labs here", Download], ["sources", "Image sources", Package], ["updates", "Updates", RefreshCw], ["logs", "Logs", ScrollText], ["natcloud", "NAT cloud", Cloud], ["system", "System", Globe]];
  const groups = $derived([["Yours", YOURS], ...(role === "admin" ? [["This server", SERVER]] : []), ["", [["about", "About twinax lab", Info]]]]);   // the server refuses its pages to anyone else too (need_admin)
  const here = $derived(groups.some(([, items]) => items.some(([id]) => id === tab && id !== "about")) ? tab : "appearance");
  let pane = $state(null), list = $state(null);
  // every page opens at its top (row 28); the list is entered at the page that is open, never at the first one (row 10)
  $effect(() => { here; if (pane) pane.scrollTop = 0; if (here !== "movein") staleFocus(list, document.activeElement)?.focus({ preventScroll: true }); });   // Move labs here focuses its first field
  onMount(() => { if (here !== "movein") list?.querySelector("[aria-current]")?.focus({ preventScroll: true }); for (const p of ["/manage/backups", "/manage/l6g/update", "/manage/l6g/logs/sources", "/manage/l6g/proxy"]) if (role === "admin" && !peek(null, p)) lget(null, p).catch(() => {}); });
  let ask = $state(null);
  const confirm = (text, fn, opts = {}) => (ask = { text, fn, ...opts });   // opts: { ok, danger } (review 2)
  const STYLES = [["real3d", "Real 3D"], ["icons", "Line symbols"], ["panel", "Front panels"], ["affinity", "Affinity"]];
  const FX = [["traffic", "Traffic", "A streak runs along a busy cable, the busier way, faster with more traffic"], ["boot", "Booting", "A ring fills toward the device's last boot time"],
              ["linkstate", "Cable up or down", "The cable widens once and shows an arrow or a bar"],
              ["ports", "Pulled cables", "A cross where a cable is pulled"],
              ["memwall", "Memory limit", "An arc over a device from 85 % of its own limit"],
              ["news", "Console news", "A mark on a device whose console printed something new"],
              ["quality", "Cable quality", "Amber when degraded, red when suspended"], ["capture", "Capture", "A dot on every cable being recorded"]];
  let defs = $state(null);
  onMount(() => { if (defs) defs.innerHTML = symbolsSvg(); });
  let prefs = $state((() => { try { return JSON.parse(localStorage.getItem("twinax.prefs") || "{}"); } catch (e) { return {}; } })());
  function setPref(k, v) { prefs = { ...prefs, [k]: v }; try { localStorage.setItem("twinax.prefs", JSON.stringify(prefs)); } catch (e) { /* this page only */ } }
  const fxOn = (k) => layout.fx?.[k] ?? true;
  // icon packs (user 12-01): bring your own device icons, one file or many; the server cleans the names
  let packs = $state([]), packName = $state(""), packMsg = $state(null), packBusy = $state(false), packInput = $state(null);
  const loadPacks = async () => { try { packs = await get("/store/packs"); } catch (e) { packs = []; } };
  onMount(loadPacks);
  const b64 = (f) => new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(String(r.result).split(",")[1] || ""); r.onerror = no; r.readAsDataURL(f); });
  async function addPack(e) {
    const list = [...(e.currentTarget.files || [])]; e.currentTarget.value = "";
    if (!list.length) return;
    if (!packName.trim()) { packMsg = { bad: true, text: "Name the pack first." }; return; }
    packBusy = true; packMsg = null;
    const big = list.filter((f) => f.size > ICON_MAX), ok = list.filter((f) => f.size <= ICON_MAX);
    const saved = [], skipped = big.map((f) => ({ name: f.name, why: "larger than 512 KB" }));
    let pack = packName, n = 0;
    try {
      const parts = batches(ok);
      for (const part of parts) {
        packMsg = { text: `Adding icons: ${++n} of ${parts.length}`, info: true };
        const r = await post("/store/pack", { pack: packName, files: await Promise.all(part.map(async (f) => ({ name: f.name, data: await b64(f) }))) });
        pack = r.pack; saved.push(...r.saved); skipped.push(...r.skipped);
      }
      packMsg = { bad: !saved.length, text: `${count(saved.length, "icon")} added to ${pack}` + (skipped.length ? `; ${skipped.length} skipped (${skipped.slice(0, 3).map((x) => `${x.name}: ${x.why}`).join("; ")}${skipped.length > 3 ? "; and more" : ""})` : "") };
    } catch (er) { packMsg = { bad: true, text: `${saved.length} added, then: ${er.message}` }; }
    finally { packBusy = false; await loadPacks(); }
  }
  const dropPack = (p) => confirm(`Delete the icon pack ${p.pack} (${count(p.icons.length, "icon")})? Devices drawn with it go back to the default icons.`, async () => {
    try { await post("/store/pack/delete", { pack: p.pack }); if (layout.symbols === `pack:${p.pack}`) setLayout({ symbols: "icons" }); await loadPacks(); } catch (er) { packMsg = { bad: true, text: er.message }; }
  });
</script>

<svg width="0" height="0" style="position:absolute"><defs bind:this={defs}></defs></svg>

{#snippet drawn(k)}
  <svg viewBox="0 0 200 50" class="demo" style="overflow:visible" aria-hidden="true">
        {#if k === "traffic"}
          <line x1="10" y1="25" x2="190" y2="25" style="stroke:var(--link)" stroke-width="3"></line>
          <path d={STREAK} class="flowd"></path>
        {:else if k === "boot"}
          <rect x="88" y="14" width="24" height="18" rx="4" style="fill:var(--muted)"></rect>
          <circle cx="100" cy="23" r="19" fill="none" style="stroke:var(--border-control)" stroke-width="2" opacity=".5"></circle>
          <circle cx="100" cy="23" r="19" fill="none" style="stroke:var(--warn)" stroke-width="3" stroke-linecap="round" stroke-dasharray="72 120" transform="rotate(-90 100 23)"></circle>
        {:else if k === "ports"}
          <line x1="10" y1="25" x2="190" y2="25" style="stroke:var(--link)" stroke-width="3"></line>
          <path d="M156.5,21.5 L163.5,28.5 M163.5,21.5 L156.5,28.5" fill="none" style="stroke:var(--bad-text)" stroke-width="2" stroke-linecap="round"></path>
        {:else if k === "memwall"}
          <rect x="88" y="18" width="24" height="20" rx="4" style="fill:var(--muted)"></rect>
          <path d="M84,28 A16,16 0 0 1 116,28" fill="none" style="stroke:var(--border-control)" stroke-width="3" opacity=".45"></path>
          <path d="M84,28 A16,16 0 0 1 116,28" fill="none" style="stroke:var(--warn)" stroke-width="3" stroke-linecap="round" stroke-dasharray="34 60"></path>
          <text x="100" y="9" text-anchor="middle" font-weight="700" style="font-size:var(--fs-canvas-s);fill:var(--warn-text)">91 %</text>
        {:else if k === "news"}
          <rect x="88" y="14" width="24" height="20" rx="4" style="fill:var(--muted)"></rect>
          <rect x="81" y="8" width="14" height="12" rx="2.5" style="fill:var(--info);stroke:var(--panel)" stroke-width="1.5"></rect>
          <path d="M84,12 L86.5,14 L84,16 M88,16.5 H91.5" fill="none" style="stroke:var(--panel)" stroke-width="1.5" stroke-linecap="round"></path>
        {:else if k === "linkstate"}
          <line x1="10" y1="25" x2="190" y2="25" style="stroke:var(--link)" stroke-width="3"></line>
          <circle cx="100" cy="25" r="8" style="fill:var(--panel);stroke:var(--text)" stroke-width="1.4"></circle>
          <path d="M96.5,26.5 L100,23 L103.5,26.5" fill="none" style="stroke:var(--text)" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"></path>
        {:else if k === "quality"}
          <line x1="10" y1="16" x2="190" y2="16" style="stroke:var(--warn)" stroke-width="3" stroke-dasharray="10 4"></line>
          <text x="100" y="11" text-anchor="middle" style="font-size:var(--fs-canvas-s);fill:var(--warn-text)" font-weight="700">50 ms · 2%</text>
          <line x1="10" y1="38" x2="190" y2="38" style="stroke:var(--bad)" stroke-width="3" stroke-dasharray="2 6" stroke-linecap="round"></line>
          <circle cx="100" cy="38" r="8" style="fill:var(--panel);stroke:var(--bad)" stroke-width="2"></circle><path class="blink" d="M96,33 L101,37 L98,39 L104,44" fill="none" style="stroke:var(--bad)" stroke-width="2"></path>
        {:else if k === "capture"}
          <line x1="10" y1="25" x2="190" y2="25" style="stroke:var(--link)" stroke-width="3"></line>
          <circle cx="100" cy="25" r="8" class="radar" fill="none" style="stroke:var(--info)" stroke-width="2"></circle>
          <circle cx="100" cy="25" r="8" style="fill:var(--panel);stroke:var(--info)" stroke-width="2"></circle><circle class="blink" cx="100" cy="25" r="3.6" style="fill:var(--info)"></circle>
        {/if}
  </svg>
{/snippet}

<div class="split">
  <nav aria-label="Settings" bind:this={list}>
    {#each groups as [group, items] (group)}
      {#if group}<h2>{group}</h2>{:else}<span class="sp"></span>{/if}
      {#each items as [id, label, Icon] (id)}
        <button class:on={here === id} aria-current={here === id ? "page" : undefined} data-settings-tab={id} onclick={() => (id === "about" ? onAbout() : (tab = id))}><Icon size={16} />{label}</button>
      {/each}
    {/each}
  </nav>
  <div class="pane" bind:this={pane} data-settings-pane={here}>
    {#if here === "appearance"}
      <div class="ad">
        <div class="ad-head"><h3>Appearance</h3></div>
        <div class="set"><h4>Theme</h4><div class="picks">
          {#each [["light", "Light"], ["dark", "Dark"], ["system", "Follow system"]] as [id, label]}
            <button class="pick" class:on={normTheme(layout.theme, layout.accent).theme === id} aria-pressed={normTheme(layout.theme, layout.accent).theme === id} data-theme-pick={id} onclick={() => setLayout({ theme: id })}>
              <span class="win">{#each id === "system" ? ["light", "dark"] : [id] as t}<span class="half" style="background:{PREVIEW[t].bg}"><i style="background:{PREVIEW[t].panel};border-color:{PREVIEW[t].line}"></i><b style="background:{ACCENT_SWATCH[normTheme(layout.theme, layout.accent).accent][t]}"></b></span>{/each}</span>
              {label}
            </button>
          {/each}
        </div></div>
        <div class="set"><h4>Accent</h4><div class="picks">
          {#each [["petrol", "Petrol"], ["ink", "Graphite"], ["violet", "Violet"]] as [id, label]}
            <button class="pick row" class:on={normTheme(layout.theme, layout.accent).accent === id} aria-pressed={normTheme(layout.theme, layout.accent).accent === id} data-accent-pick={id} onclick={() => setLayout({ accent: id })}><span class="dot" style="background:{ACCENT_SWATCH[id][theme === 'dark' ? 'dark' : 'light']}"></span>{label}</button>
          {/each}
        </div></div>
        <div class="set"><h4>Display size</h4><Segmented label="Display size" attr="data-scale-pick" value={normScale(layout.scale)} options={SCALES.map((pc) => ({ value: pc, label: `${pc} %` }))} onchange={(pc) => setLayout({ scale: pc })} /></div>
        <div class="set"><h4>Device symbols</h4><div class="picks">
          {#each STYLES as [id, label]}
            <button class="pick" class:on={(layout.symbols || "icons") === id} aria-pressed={(layout.symbols || "icons") === id} data-symbols={id} onclick={() => setLayout({ symbols: id })}>
              <span class="sym">{#if id === "real3d"}{#each ["router", "switch", "firewall", "server"] as k}<img src="/brand/real3d-{k}.webp" alt="" />{/each}
                {:else if id === "icons"}{#each ["router", "switch", "firewall", "client"] as f}<DeviceIcon name={f} size={26} />{/each}
                {:else if id === "affinity"}{#each ["router", "switch", "firewall", "server"] as k}<img class="blueprint" src={iconUrl(k)} alt="" />{/each}
                {:else}{#each ["router", "switch", "switch_multilayer", "firewall"] as k}<svg width="48" height="32" aria-hidden="true"><use href="#sym-{id}-{k}" width="48" height="32"></use></svg>{/each}{/if}</span>
              {label}
            </button>
          {/each}
          {#each packs.filter((p) => p.icons.length) as p (p.pack)}
            <button class="pick" class:on={layout.symbols === `pack:${p.pack}`} aria-pressed={layout.symbols === `pack:${p.pack}`} data-symbols={`pack:${p.pack}`} onclick={() => setLayout({ symbols: `pack:${p.pack}` })}>
              <span class="sym">{#each p.icons.slice(0, 4) as f}<img src={p.base + f} alt="" />{/each}</span>{p.pack}
            </button>
          {/each}
        </div></div>
        {#if role === "admin"}<div class="set"><h4>Your own symbols</h4><div class="own">
          <div class="ad-line">
            <Field label="Name of the set" id="pk-name" hint="SVG or PNG, each named after its kind: router, switch, firewall, server, pc, cloud, lan."><input id="pk-name" class="ds-input" placeholder="for example blue" maxlength="40" bind:value={packName} /></Field>
            <input bind:this={packInput} type="file" accept=".svg,.png,image/svg+xml,image/png" multiple hidden onchange={addPack} />
            <button type="button" class="ds-btn" disabled={packBusy} onclick={() => packInput.click()}>{packBusy ? "Adding icons" : "Add icons"}</button>
          </div>
          {#if packMsg}<Message tone={packMsg.bad ? "bad" : packMsg.info ? "info" : "ok"}>{packMsg.text}</Message>{/if}
          {#if packs.length}<table class="ds-table"><tbody>{#each packs as p (p.pack)}<tr><td><b>{p.pack}</b></td><td class="num">{count(p.icons.length, "icon")}</td><td class="acts"><button class="ds-btn s danger" onclick={() => dropPack(p)}>Delete</button></td></tr>{/each}</tbody></table>{/if}
        </div></div>{/if}
        <div class="set"><h4>Shown on the drawing</h4><ul class="fx">
          {#each FX as [k, label, hint] (k)}
            <li><button class="ds-switch fxr" role="switch" aria-checked={fxOn(k)} data-fx={k} onclick={() => setLayout({ fx: { ...(layout.fx || {}), [k]: !fxOn(k) } })}>
              {@render drawn(k)}<span class="fxt"><b>{label}</b><small>{hint}</small></span><span class="track"></span></button></li>
          {/each}
        </ul></div>
      </div>
    {:else if here === "consoles"}
      <div class="ad">
        <div class="ad-head"><h3>Consoles</h3></div>
        <div class="set"><h4>Where they open</h4><div class="picks wide">
          <button class="pick left" class:on={!prefs.ownTerminal} aria-pressed={!prefs.ownTerminal} onclick={() => setPref("ownTerminal", false)}><b>Inside twinax lab</b><small>Beside the drawing. Any tab can have a window of its own.</small></button>
          <button class="pick left" class:on={!!prefs.ownTerminal} aria-pressed={!!prefs.ownTerminal} onclick={() => setPref("ownTerminal", true)}><b>In my own terminal app</b><small>Any app that opens telnet addresses. On Linux it needs the telnet program installed.</small></button>
        </div></div>
        {#if prefs.ownTerminal}{#if !inDesktop()}<div class="set"><h4>Helper for this computer</h4><L6gHelpers /></div>{/if}
        {:else}
          <div class="set"><h4>Colours</h4><div class="picks">
            {#each [["theme", "Follow theme", "var(--term-bg)", "var(--term-text)"], ...Object.entries(SCHEME_NAMES).map(([id, label]) => [id, label, TERM_SCHEMES[id].background, TERM_SCHEMES[id].foreground])] as [id, label, bg, fg]}
              <button class="pick" class:on={(prefs.termScheme || "theme") === id} aria-pressed={(prefs.termScheme || "theme") === id} onclick={() => setPref("termScheme", id)}><span class="term" style="background:{bg};color:{fg}">R1#<i style="background:{fg}"></i></span>{label}</button>
            {/each}
          </div></div>
          <div class="set"><h4>Text size</h4><div><Segmented label="Text size" value={Number(prefs.termFont) || 13} options={[12, 13, 14, 16, 18].map((z) => ({ value: z, label: String(z) }))} onchange={(z) => setPref("termFont", z)} /></div></div>
        {/if}
      </div>
    {:else}
      {#key here}
        <svelte:boundary>
          {#if here === "backups"}<BackupsPage {confirm} />
          {:else if here === "logs"}<L6gLogs />
          {:else if here === "updates"}<L6gUpdate {confirm} />
          {:else if here === "natcloud"}<div class="ad nat"><h3>NAT cloud</h3><NatCloud {role} /></div>
          {:else if here === "system"}<L6gSystem />
          {:else if here === "sources"}<ImageSources {confirm} />
          {:else}<MoveIn {act} />
          {/if}
          {#snippet failed(error, reset)}
            <div class="ad">
              <Message tone="bad" details={String(error?.message || error)}>This page could not be shown.
                <button class="ds-btn s" onclick={() => { forget(null, { backups: "/manage/backups", updates: "/manage/l6g/update", logs: "/manage/l6g/logs/sources", system: "/manage/l6g/proxy" }[here]); reset(); }}>Try again</button>
              </Message>
            </div>
          {/snippet}
        </svelte:boundary>
      {/key}
    {/if}
  </div>
  <Confirm {ask} onclose={() => (ask = null)} />   <!-- the one confirmation, a modal above the page (F48 review) -->
</div>

<style>
  .split { position: relative; display: grid; grid-template-columns: 220px minmax(0, 1fr); height: 100%; min-height: 0; }
  nav { border-right: 1px solid var(--border); padding: var(--sp-3) var(--sp-2); display: flex; flex-direction: column; gap: 2px; background: var(--panel-2); overflow-y: auto; }
  nav h2 { margin: var(--sp-3) var(--sp-3) var(--sp-1); font: var(--fw-medium) var(--fs-sm) var(--font-ui); color: var(--muted); } nav h2:first-child { margin-top: 0; }
  nav button { display: flex; align-items: center; gap: var(--sp-3); min-height: var(--ctl-h); flex: none; text-align: left; background: none; border: 0; padding: 0 var(--sp-3); border-radius: var(--r-ctl); cursor: pointer; color: var(--text); font: var(--fs-md) var(--font-ui); }
  nav button > :global(svg) { color: var(--muted); flex: none; } nav button.on { background: var(--accent-soft); color: var(--accent-text); font-weight: var(--fw-strong); } nav button.on > :global(svg) { color: var(--accent-text); }
  nav .sp { flex: 1; }
  nav button:hover:not(.on) { background: var(--panel); } nav button:focus-visible { outline: 2px solid var(--focus); outline-offset: -2px; }
  .pane { overflow: hidden auto; min-height: 0; background: var(--panel); } .pane > :global(.ad) { max-width: 1040px; padding: var(--sp-5) var(--sp-6) var(--sp-8); }
  /* one setting, one row: its name, then its choice */
  .set { display: grid; grid-template-columns: 180px minmax(0, 1fr); gap: var(--sp-3) var(--sp-5); align-items: start; justify-items: start; padding-top: var(--sp-4); border-top: 1px solid var(--border); } .set > :global(*) { min-width: 0; }
  h4 { margin: 0; padding-top: var(--sp-1); font: var(--fw-strong) var(--fs-md) var(--font-ui); color: var(--text); }
  .picks { display: flex; flex-wrap: wrap; gap: var(--sp-2); } .own { width: 100%; display: flex; flex-direction: column; gap: var(--sp-3); }
  .pick { display: flex; flex-direction: column; align-items: center; gap: var(--sp-2); padding: var(--sp-2) var(--sp-2); border: 1px solid var(--border-strong); border-radius: var(--r-ctl); background: var(--panel); cursor: pointer; color: var(--text); font: var(--fs-sm) var(--font-ui); }
  .pick:hover { border-color: var(--accent); } .pick.on { border-color: var(--accent); box-shadow: 0 0 0 1px var(--accent); font-weight: var(--fw-strong); } .pick:focus-visible { outline: 2px solid var(--focus); outline-offset: 2px; }
  .pick.row { flex-direction: row; min-height: var(--ctl-h); padding: 0 var(--sp-3); } .pick.left { align-items: flex-start; gap: var(--sp-1); padding: var(--sp-3); text-align: left; width: 300px; font-weight: var(--fw-regular); } .pick.left b { font-size: var(--fs-md); } .pick small { color: var(--muted); font-size: var(--fs-xs); }
  .win { display: flex; width: 132px; height: 52px; border-radius: var(--r-ctl); overflow: hidden; box-shadow: 0 0 0 1px var(--border); }
  .half { flex: 1; position: relative; } .half i { position: absolute; inset: 9px; border: 1px solid; border-radius: var(--r-ctl); } .half b { position: absolute; left: 16px; top: 16px; width: 24px; height: 6px; border-radius: var(--r-ctl); }
  .dot { width: 14px; height: 14px; border-radius: 50%; box-shadow: 0 0 0 1px var(--border); }
  .sym { display: flex; gap: var(--sp-1); align-items: center; justify-content: center; height: 44px; min-width: 160px; } .sym img { width: 36px; height: 36px; object-fit: contain; }
  .fx { width: 100%; margin: 0; padding: 0; list-style: none; } .fx li { border-bottom: 1px solid var(--border); } .fx li:last-child { border-bottom: 0; }
  .fxr { width: 100%; gap: var(--sp-4); padding: var(--sp-2) 0; text-align: left; } .fxt { flex: 1; display: flex; flex-direction: column; } .fxt b { font-weight: var(--fw-strong); } .fxt small { color: var(--muted); font-size: var(--fs-sm); }
  .demo { width: 130px; height: 40px; flex: none; background: var(--panel-2); border-radius: var(--r-ctl); }
  /* the small drawings move only while one looks at their row: nothing on this page moves by itself */
  .blink { animation: blink 1s steps(2) infinite; } .radar { transform-box: fill-box; transform-origin: center; animation: radar 1.6s var(--ease-out) infinite; }
  .flowd { fill: var(--flow); transform: translate(130px, 25px); animation: flowd 1.4s -.8s linear infinite; }   /* at rest, and with no motion: half-way along */
  .fxr:not(:hover, :focus-visible) :is(.blink, .radar, .flowd) { animation-play-state: paused; }
  @keyframes radar { to { transform: scale(2.6); opacity: 0; } } @keyframes flowd { from { transform: translate(40px, 25px); opacity: 0; } 15%, 85% { opacity: 1; } to { transform: translate(190px, 25px); opacity: 0; } } @keyframes blink { 50% { opacity: .25; } }
  .term { width: 108px; height: 40px; border-radius: var(--r-ctl); font: var(--fw-strong) var(--fs-sm) var(--font-mono); display: flex; align-items: center; gap: 2px; padding: 0 var(--sp-2); border: 1px solid var(--border); } .term i { width: 7px; height: 14px; }
</style>
