<script>
  // The design system's own page (/ds): every token and component in the live app's CSS, in both themes and all
  // accents, for reviews and for the streams that build on it. It reads no lab data and needs no sign-in.
  import Button from "./Button.svelte";
  import Field from "./Field.svelte";
  import Select from "./Select.svelte";
  import Switch from "./Switch.svelte";
  import Segmented from "./Segmented.svelte";
  import Tabs from "./Tabs.svelte";
  import Chip from "./Chip.svelte";
  import Dialog from "./Dialog.svelte";
  import Message from "./Message.svelte";
  import Empty from "./Empty.svelte";

  const q = new URLSearchParams(location.search);
  let theme = $state(q.get("theme") === "dark" ? "dark" : "light");
  let accent = $state(["ink", "violet"].includes(q.get("accent")) ? q.get("accent") : "petrol");
  $effect(() => { document.documentElement.dataset.theme = theme; document.documentElement.dataset.accent = accent; });

  const COLOURS = ["--bg", "--panel", "--panel-2", "--border", "--border-strong", "--text", "--muted", "--faint", "--accent", "--accent-soft",
                   "--ok", "--warn", "--bad", "--info", "--canvas", "--grid", "--link", "--flow", "--device", "--shell", "--term-bg"];
  let swatches = $state([]);
  $effect(() => { theme; accent; requestAnimationFrame(() => { const cs = getComputedStyle(document.documentElement); swatches = COLOURS.map((c) => [c, cs.getPropertyValue(c).trim()]); }); });

  let name = $state("core-sw1"), image = $state("vios-l2"), on = $state(true), view = $state("icons"), tab = $state("general"), dlg = $state(false), dirty = $state(true);
  const rows = [["R1", "vIOS", "running", 512], ["SW1", "vIOS-L2", "starting", 768], ["PC3", "VPCS", "failed", 32]];
  const mark = { running: "run", starting: "boot", failed: "fail" };
</script>

<div class="page">
  <header class="bar">
    <h1>Design system</h1>
    <Segmented label="Theme" bind:value={theme} options={[{ value: "light", label: "Light" }, { value: "dark", label: "Dark" }]} />
    <Segmented label="Accent" bind:value={accent} options={[{ value: "petrol", label: "Petrol" }, { value: "ink", label: "Graphite" }, { value: "violet", label: "Violet" }]} />
  </header>

  <section><h2>Colour</h2>
    <div class="sw">{#each swatches as [n, v]}<div><span style="background:var({n})"></span><b>{n}</b><code>{v}</code></div>{/each}</div></section>

  <section><h2>Type</h2>
    <p class="t20">Title 20 · Red Hat Display</p><p class="t16">Large 16 · the lab is running on 3 machines</p>
    <p class="t14">Body 14 · Start all devices in the lab</p><p class="t13">Text 13 · Port Gi0/1 is connected to SW1</p>
    <p class="t12">Small 12 · last saved 2 minutes ago</p><pre class="mono">R1# show ip interface brief</pre></section>

  <section><h2>Buttons</h2>
    <div class="row"><Button variant="primary">Start all</Button><Button>Save point</Button><Button variant="quiet">Cancel</Button><Button variant="danger">Delete</Button>
      <Button size="s">Small</Button><Button disabled>Disabled</Button></div></section>

  <section><h2>Fields</h2>
    <div class="grid">
      <Field label="Device name" id="g-name" hint="Shown on the canvas and in consoles"><input id="g-name" class="ds-input" bind:value={name} /></Field>
      <Field label="Image" id="g-img"><Select id="g-img" bind:value={image} options={[{ value: "vios-l2", label: "vIOS-L2" }, { value: "vios", label: "vIOS" }]} /></Field>
      <Field label="RAM (MB)" id="g-ram" error="At least 256 MB for this image"><input id="g-ram" class="ds-input" value="128" /></Field>
    </div>
    <div class="row"><Switch bind:checked={on} label="Snap to grid" />
      <Segmented label="Symbols" bind:value={view} options={[{ value: "icons", label: "Icons" }, { value: "panel", label: "Front panel" }, { value: "real3d", label: "3D" }]} /></div></section>

  <section><h2>Tabs and chips</h2>
    <Tabs label="Device" bind:active={tab} tabs={[{ id: "general", label: "General" }, { id: "interfaces", label: "Ports" }, { id: "config", label: "Startup config" }]} />
    <div class="row" style="margin-top:12px"><Chip tone="ok">Running</Chip><Chip tone="warn">Starting</Chip><Chip tone="bad">Failed to start</Chip><Chip tone="info">Saved</Chip><Chip>Stopped</Chip></div></section>

  <section><h2>Messages and empty states</h2>
    <div class="col"><Message tone="bad" details="node: a number">The server did not accept this: check the device.</Message><Message tone="warn">The machine it runs on answers slowly.</Message>
      <Message tone="ok">Lab file saved.</Message><Message>Changes apply at the next start.</Message><Empty text="No save points yet." action="Take a save point" onaction={() => (dlg = true)} /></div></section>

  <section><h2>Table</h2>
    <table class="ds-table"><thead><tr><th>Device</th><th>Image</th><th>State</th><th class="num">RAM (MB)</th></tr></thead>
      <tbody>{#each rows as [d, img, s, ram]}<tr><td>{d}</td><td>{img}</td><td><span class="ds-state {mark[s]}">{s[0].toUpperCase() + s.slice(1)}</span></td><td class="num">{ram}</td></tr>{/each}</tbody></table></section>

  <section><h2>Popup</h2>
    <div class="row"><Button variant="primary" onclick={() => (dlg = true)}>Open popup</Button><Switch bind:checked={dirty} label="Unsaved changes" /></div></section>
</div>

<Dialog open={dlg} title="Rename device" size="s" canClose={() => !dirty || window.confirm("Discard unsaved changes?")} onclose={() => (dlg = false)}>
  <Field label="Name" id="g-dlg"><input id="g-dlg" class="ds-input" bind:value={name} /></Field>
  {#snippet footer()}<Button variant="quiet" onclick={() => (dlg = false)}>Cancel</Button><Button variant="primary" onclick={() => ((dirty = false), (dlg = false))}>Rename</Button>{/snippet}
</Dialog>

<style>
  .page { height: 100%; overflow: auto; padding: 0 var(--sp-7) var(--sp-8); }
  .bar { position: sticky; top: 0; z-index: 1; display: flex; align-items: center; gap: var(--sp-4); padding: var(--sp-4) 0; background: var(--bg); border-bottom: 1px solid var(--border); flex-wrap: wrap; }
  h1 { margin: 0 auto 0 0; font: var(--fw-display) var(--fs-title) var(--font-display); }
  section { margin-top: var(--sp-6); padding: var(--sp-5); background: var(--panel); border: 1px solid var(--border); border-radius: var(--r-box); }
  h2 { margin: 0 0 var(--sp-4); font: var(--fw-strong) var(--fs-md) var(--font-ui); color: var(--muted); }
  .row { display: flex; gap: var(--sp-3); align-items: center; flex-wrap: wrap; }
  .col { display: flex; flex-direction: column; gap: var(--sp-3); align-items: stretch; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: var(--sp-4); margin-bottom: var(--sp-4); }
  .sw { display: grid; grid-template-columns: repeat(auto-fill, minmax(170px, 1fr)); gap: var(--sp-3); }
  .sw div { display: grid; grid-template-columns: 28px 1fr; gap: 0 var(--sp-2); align-items: center; font-size: var(--fs-xs); }
  .sw span { grid-row: span 2; width: 28px; height: 28px; border-radius: var(--r-ctl); box-shadow: 0 0 0 1px var(--border-strong); }
  .sw code { color: var(--muted); font-family: var(--font-mono); }
  p { margin: 0 0 var(--sp-2); } .t20 { font: var(--fw-display) var(--fs-title) var(--font-display); } .t16 { font-size: var(--fs-lg); }
  .t14 { font-size: var(--fs-md); } .t13 { font-size: var(--fs-sm); } .t12 { font-size: var(--fs-xs); color: var(--muted); }
  .mono { font: var(--fs-sm) var(--font-mono); background: var(--term-bg); color: var(--term-text); padding: var(--sp-3); border-radius: var(--r-ctl); margin: 0; }
</style>
