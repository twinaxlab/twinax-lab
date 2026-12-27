<script>
  // The pages beside a lab: Examples, Images, Machines, People, Settings. Fetched after the first page is drawn, kept apart from
  // the popups (Dialogs.svelte): nothing here covers a lab, which stays connected behind (App.svelte).
  import { untrack } from "svelte";
  import PageHead from "./PageHead.svelte";
  import Tabs from "./ds/Tabs.svelte";
  import Settings from "./Settings.svelte";
  import Catalogue from "./Catalogue.svelte";
  import Store from "./panels/Store.svelte";
  import Templates from "./panels/Templates.svelte";
  import Cluster from "./admin/Cluster.svelte";
  import Users from "./admin/Users.svelte";
  import Message from "./ds/Message.svelte";
  let { page, tab = "", role = "user", me = "", folder = "/", labName = "", layout = {}, theme = "light", act = () => {}, setLayout = () => {}, open = () => {}, onTab = () => {}, onBack = () => {} } = $props();
  const TITLE = { examples: "Examples", images: "Images", machines: "Machines", people: "People", settings: "Settings" };
  const admin = $derived(role === "admin"), refused = $derived(["machines", "people"].includes(page) && !admin);
  const confirm = (text, fn, no, opts = {}) => act("confirm", { text, fn, ...(typeof no === "object" && no ? no : opts) });
  const IMAGES = [{ id: "store", label: "Images" }, { id: "templates", label: "Device types" }];
  const types = $derived(tab === "templates" && admin);     // device types are the administrator's: no tab that only says so
  let stab = $state(untrack(() => tab || "appearance"));      // from the first drawing: the list is entered at the open page
  $effect(() => { if (page === "settings") stab = tab || "appearance"; });
</script>

<PageHead title={TITLE[page]} back={labName} onback={onBack}>
  {#snippet after()}{#if page === "images" && admin}<Tabs tabs={IMAGES} active={types ? "templates" : "store"} label="Images" onchange={(t) => onTab(t === "store" ? "" : t)} />{/if}{/snippet}
</PageHead>
<section class="body {page}" data-page={page} aria-label={TITLE[page]}>
  {#if refused}<div class="pad"><Message>Only an administrator sees this page.</Message></div>
  {:else if page === "examples"}<Catalogue {folder} {act} />
  {:else if page === "images"}{#if types}<div class="pad"><Templates {confirm} /></div>{:else}<div class="whole" data-store><Store {confirm} {admin} say={(t, bad) => act("say", t, bad)} onstart={() => act("imagewatch")} /></div>{/if}
  {:else if page === "machines"}<div class="pad"><Cluster {confirm} /></div>
  {:else if page === "people"}<Users {me} {confirm} />
  {:else}<Settings bind:tab={() => stab, (t) => { stab = t; onTab(t); }} {theme} {layout} {act} {setLayout} {role} onAbout={() => open("about")} />{/if}
</section>

<style>
  .body { flex: 1; min-height: 0; overflow: auto; position: relative; } .pad { padding: var(--sp-5); } .whole { height: 100%; } .body.settings, .body.people { overflow: hidden; } .body:is(.machines, .people, .images) { background: var(--panel); }
</style>
