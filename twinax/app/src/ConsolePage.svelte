<script>
  // /console?node=N[&lab=/L.unl&mode=shell|screen&kind=vnc|spice|rdp&part=P&name=R1]: one console filling its own window. The
  // device's name and state are read from the lab, so the window says whose it is even when its link carried no name (row 3).
  import { onMount, untrack } from "svelte";
  import Console from "./Console.svelte";
  import L6bScreen from "./L6bScreen.svelte";
  import Toasts from "./ds/Toasts.svelte";
  import { setLab, get, post } from "./lib/api.js";
  import { ordered, reached } from "./lib/poll.js";
  import { toasts } from "./lib/toasts.js";
  import { initState } from "./lib/model.js";
  import { deviceState } from "./lib/devstate.js";
  const q = new URLSearchParams(location.search);
  const node = Number(q.get("node"));
  const lab = q.get("lab") || null;
  setLab(lab);
  // a console somebody shared, opened from the list of labs: its ticket is all this window has, the lab itself may be closed to it
  const share = q.get("share") ? { ticket: q.get("share"), write: q.get("write") === "1", owner: q.get("owner") || "" } : null;
  const mode = ["shell", "screen"].includes(q.get("mode")) ? q.get("mode") : "console";
  const kind = ["vnc", "spice", "rdp"].includes(q.get("kind")) ? q.get("kind") : "vnc";
  const part = /^[a-z]{1,8}[0-9]{0,2}$/.test(q.get("part") || "") ? q.get("part") : "";   // a multi-VM device's part (DEC-C)
  let name = $state(q.get("name") || ""), dev = $state(null), online = $state(true);
  let busy = 0;                                              // when Start was pressed here
  const told = toasts();
  let notices = $state.raw([]);
  const read = ordered(reached(get, (there) => (online = there)), (snap) => {      // a dead line is said in the strip, as the lab's own page does (row 71)
    const st = initState(snap), n = st.base?.nodes?.[String(node)];
    if (!n) return;
    name = part ? `${n.name} ${part}` : n.name;
    const now = deviceState(st, node);
    if (busy && now.name === "stopped" && Date.now() - busy < 8000) return;      // asked to start a moment ago: not there yet
    busy = 0; dev = now;
  });
  onMount(() => {
    const on = () => (online = navigator.onLine);
    addEventListener("offline", on); addEventListener("online", on);
    if (!share) read("/lab/live");
    const t = setInterval(() => !share && !document.hidden && read("/lab/live"), 4000);
    return () => { clearInterval(t); removeEventListener("offline", on); removeEventListener("online", on); };
  });
  // nothing else is in this window: the console takes the keyboard when it opens and each time its device is up again
  const up = $derived(!dev || ["running", "booting"].includes(dev.name));
  let grab = $state(1);
  $effect(() => { if (up) untrack(() => grab++); });
  async function start() {
    busy = Date.now(); dev = { name: "starting", reason: "" };
    try { await post("/lab/op", { op: { op: "start", node } }); } catch (e) { busy = 0; told.add(e.message, { bad: true }); notices = told.list; }
    read("/lab/live");
  }
  $effect(() => { document.title = `${name || "Device"} · ${mode === "screen" ? "Screen" : "Console"} · twinax lab`; });
</script>

<main class="full">
  {#if mode === "screen"}<L6bScreen {grab} {node} {kind} {name} {lab} {dev} {online} {share} told={{ onStart: start }} />
  {:else}<Console {grab} {node} {mode} {part} {name} {lab} {dev} {online} {share} told={{ onStart: start }} />{/if}
</main>
<Toasts items={notices} onclose={(id) => { told.close(id); notices = told.list; }} />

<style>.full { position: fixed; inset: 0; }</style>
