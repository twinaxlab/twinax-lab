<script module>
  const OKD = new Set();                                    // the moves whose message was closed: the server keeps them, and every reading brought it back (Duet C-209)
</script>
<script>
  import Dialog from "./ds/Dialog.svelte";
  import DeviceIcon from "./DeviceIcon.svelte";
  import Message from "./ds/Message.svelte";
  import Wait from "./ds/Wait.svelte";
  import Told from "./Told.svelte";
  import { copyText, SELECTED } from "./lib/copy.js";
  import { modelKind } from "./lib/devicons.js";
  // The Details of the side panel (F19, F20); its name, state and power are in the strip above (Facts.svelte). A device: its
  // properties (image, CPU, RAM, ports, console: from its template's own options), where it runs, its interfaces and, while
  // it runs, its live numbers. With a cable: its ends, quality and actions. The list of every device is the Devices view.
  import { i_x as X, i_play as Play, i_square as Stop, i_terminal as Terminal, i_copy as Copy, i_pencil as Pencil, i_radio as Radio } from "./lib/lucide.js";
  import { lget, peek } from "./panels/kit.js";
  import { placedOf } from "./lib/model.js";
  import { netWord } from "./lib/glyphs.js";
  import { untrack } from "svelte";
  import { get, post, request } from "./lib/api.js";
  import { deviceState, failSentence, LABEL, onItsWay, TONE } from "./lib/devstate.js";
  import { consoleUrl, screenKind } from "./lib/consoles.js";
  import { count, sentence, measured, templateLabel, kindLabel, machineState, machineName, NONE } from "./lib/format.js";
  import { ICONS } from "./lib/icons.js";
  import { readItem, ABOVE } from "./lib/texts.js";
  import { isSwitch } from "./lib/l6f.js";
  import L6fSwitchPorts from "./L6fSwitchPorts.svelte";
  import L6fOvsNet from "./L6fOvsNet.svelte";
  import DecCSlots from "./DecCSlots.svelte";
  import DecCParts from "./DecCParts.svelte";
  import DecCLogin from "./DecCLogin.svelte";

  let { lab, links = [], running = new Set(), busy = new Set(), doing = {}, booting = new Set(), failed = new Set(), failWhy = {}, unavailable = {},
        machines = null, states = {}, placement = {}, pins = {}, engine = null, selection = [], runtime = null, symbolStyle = "icons", models = null, devices = [], catOf = () => "router",
        onAction = () => {}, onSelect = () => {}, told = {}, commands = [], ctx = null } = $props();
  // The action buttons are the right-click menu's own commands (same labels, same rules, same behaviour), not copies.
  const LINK_ACTS = ["link.quality", "link.suspend", "link.resume", "link.capture", "link.live", "link.style", "link.delete"];
  const cmd = (id) => commands.find((c) => c.id === id);
  const cmds = (ids, target) => ids.map(cmd).filter((c) => c && (!c.visible || c.visible(ctx, target)));
  const can = (c, target) => !!c && c.enabled(ctx, target) === true;
  const why = (c, target) => (c ? (c.enabled(ctx, target) === true ? c.label : c.enabled(ctx, target)) : "");

  const nodes = $derived(Object.values(lab?.nodes || {}));
  const one = $derived(selection.length === 1 ? selection[0] : null);
  const node = $derived(one?.startsWith("n:") ? lab.nodes[one.slice(2)] : null);
  const net = $derived(one?.startsWith("w:") ? lab.networks[one.slice(2)] : null);
  const link = $derived(one?.startsWith("l:") ? links.find((l) => l.id === one.slice(2)) : null);
  const drawn = $derived(one?.startsWith("t:") && lab.texts?.[one.slice(2)] ? { id: Number(one.slice(2)), it: readItem(lab.texts[one.slice(2)].data) } : null);
  const KIND_WORD = { text: "Text", rect: "Box", ellipse: "Ellipse", line: "Line" };
  const rt = (id) => runtime?.nodes?.find((n) => n.id === Number(id));
  const rtLink = (n, i) => runtime?.links?.find((l) => l.node === Number(n) && l.iface === Number(i));
  // one state per device, the same function as the canvas badge (F16)
  const stateOf = (id) => deviceState({ states, busy, doing, running, booting, failed, failWhy, unavailable }, id);
  const isUp = (id) => ["running", "booting"].includes(stateOf(id).name);
  const nodeName = (id) => lab.nodes[String(id)]?.name ?? "a device";
  const pic = (n) => (symbolStyle === "real3d" && models ? models[modelKind(n, catOf(n))] || models.router : "");
  const up = $derived(nodes.filter((n) => isUp(n.id)).length);
  const editable = $derived(ctx?.role !== "user");

  function peer(nid, ifid) {
    const l = links.find((x) => (x.a.node === Number(nid) && x.a.iface === Number(ifid)) || (x.b.node === Number(nid) && x.b.iface === Number(ifid)));
    if (!l) return { text: "", link: null };
    if (l.b.network !== undefined) return { text: lab.networks[String(l.b.network)]?.name ?? "a switch", link: l };
    const other = l.a.node === Number(nid) && l.a.iface === Number(ifid) ? l.b : l.a;
    return { text: `${nodeName(other.node)} ${lab.nodes[String(other.node)]?.interfaces?.[String(other.iface)]?.name ?? ""}`.trim(), link: l };
  }
  const rate = (k) => (!k ? "unlimited" : k >= 1000000 ? `${k / 1000000} Gbit/s` : k >= 1000 ? `${k / 1000} Mbit/s` : `${k} kbit/s`);

  // ---------------------------------------------------------------- properties (F19): what the template allows, as it allows it
  const tplCache = new Map();
  let optsBad = $state(""), optsAsk = $state(0);             // a failed read is said and asked again, never kept as "no settings"
  const nodeId = $derived(node?.id);
  let opts = $state(null), form = $state({}), formFor = null;
  $effect(() => {
    const t = node?.template;
    optsAsk; optsBad = "";
    if (!t) { opts = null; return; }
    if (isSwitch(node)) { opts = {}; return; }              // a built-in switch: its Ports section holds its settings (brief L6f)
    nodeId; devices;                                        // asked at each device, and when the types were read again: an image added meanwhile is offered (Duet C-204)
    const had = tplCache.get(t);
    opts = had ?? null;
    let live = true;
    request(`/api/list/templates/${encodeURIComponent(t)}`).then((d) => { const o = d?.options || {}; tplCache.set(t, o); if (live) opts = o; }).catch((e) => { if (live && !had) { opts = {}; optsBad = e.message; } });
    return () => { live = false; };
  });
  const listOf = (o) => (Array.isArray(o?.list) ? o.list.map((v) => ({ value: String(v), label: String(v) })) : o?.list && typeof o.list === "object" ? Object.entries(o.list).map(([v, l]) => ({ value: String(v), label: String(l) })) : null);
  const CONSOLE = { telnet: "Telnet", vnc: "VNC", rdp: "RDP", spice: "SPICE", ssh: "SSH", http: "Web page", https: "Web page (https)" };
  const byDefault = (o) => listOf(o).map((x) => (x.value === "" ? { value: "", label: "Device type's default" } : x));
  const FIELDS = $derived(opts ? [
    opts.image && { key: "image", label: "Image", list: listOf(opts.image) },
    opts.cpu && { key: "cpu", label: "vCPUs", num: true, min: 1, max: 64 },
    opts.ram && { key: "ram", label: "RAM (MB)", num: true, min: 16, max: 1048576, step: 64 },
    opts.ethernet && { key: "ethernet", label: node?.type === "iol" ? "Port groups (4 ports each)" : "Ports", num: true, min: 1, max: 128 },
    opts.console && { key: "console", label: "Console", list: listOf(opts.console)?.map((x) => ({ ...x, label: CONSOLE[x.value.toLowerCase()] || x.label })) },
    // the rest of the device form a definition offers, each read at the device's next start
    opts.serial && { key: "serial", label: "Serial groups (4 ports each)", num: true, min: 0, max: 16 },
    opts.nvram && { key: "nvram", deep: true, label: "NVRAM (KB)", num: true, min: 1, max: 65536 },
    opts.idlepc && { key: "idlepc", deep: true, label: "Idle-PC", text: true },
    // a Nokia bundle's VMs take their own architecture: the field would change nothing there
    opts.qemu_arch && !opts.timos_line && { key: "qemu_arch", deep: true, label: "Architecture", list: byDefault(opts.qemu_arch) },
    opts.qemu_nic && { key: "qemu_nic", deep: true, label: "Network card", list: byDefault(opts.qemu_nic) },
    opts.qemu_options && { key: "qemu_options", deep: true, label: "QEMU options", text: true },
    opts.delay && { key: "delay", label: "Boot delay (s)", num: true, min: 0, max: 3600 },
    // Nokia SR OS (brief L6d): read at the device's next start; the licence is the user's own, never a definition's
    opts.management_address && { key: "management_address", label: "Management address", text: true },
    opts.timos_line && { key: "timos_line", label: "Chassis and card", text: true },
    opts.timos_license && { key: "timos_license", label: "Licence file", text: true },
    // a Nokia licence is tied to the UUID of the VM it runs on (Nokia's vSIM guide): its control card takes the device's
    opts.timos_license && { key: "uuid", label: "Machine UUID (the licence names it)", text: true },
  ].filter(Boolean) : []);
  $effect(() => {                                           // the form follows the device and what others change on it
    const n = node, f = FIELDS;
    untrack(() => {
      const key = n ? `${n.id}|${f.map((x) => `${x.key}=${n[x.key]}`).join(",")}` : null;
      if (key === formFor) return;
      formFor = key;
      form = n ? Object.fromEntries(f.map((x) => [x.key, n[x.key] == null ? "" : String(n[x.key])])) : {};
    });
  });
  const changed = $derived(node ? Object.fromEntries(FIELDS.filter((x) => String(form[x.key] ?? "") !== String(node[x.key] ?? "")).map((x) => [x.key, x.num ? Number(form[x.key]) : form[x.key]])) : {});
  const badNum = $derived(FIELDS.find((x) => x.num && x.key in changed && !(Number.isInteger(changed[x.key]) && changed[x.key] >= x.min && changed[x.key] <= x.max)));
  const hwLocked = $derived(node ? isUp(node.id) || onItsWay(stateOf(node.id)) : false);
  function applyProps() {
    if (!Object.keys(changed).length || badNum) return;
    ctx.send({ op: "set_node", id: node.id, attrs: { ...changed } });   // the server refuses a port count under a cabled port
  }

  // ---------------------------------------------------------------- its ports by name, the uncabled ones too (the lab holds only what is cabled)
  let portNames = $state({}), portsOf = null;
  const portCache = new Map();                              // lab and device -> its port names, so a device picked again opens filled
  const portsKey = $derived(node && !isSwitch(node) ? `${node.id}|${node.template}|${node.ethernet}|${node.serial ?? ""}|${lab?.id}` : "");
  $effect(() => {
    if (!portsKey) { portNames = {}; return; }
    const { id, type } = untrack(() => node), key = portsKey, same = portsOf === id;
    portsOf = id;
    let live = true;
    const asks = [`/lab/ifaces?node=${id}`, ...(["iol", "dynamips"].includes(type) ? [`/lab/serials?node=${id}`] : [])];
    const ask = () => Promise.all(asks.map((p) => get(p))).then((all) => { const d = Object.assign({}, ...all); portCache.set(key, d); if (live) portNames = d; }).catch(() => {});   // not told: only the cabled ones, as before
    portNames = portCache.get(key) || {};
    ask();
    const t = same ? setTimeout(ask, 700) : 0;              // its port count was just changed here: the server may have answered before it took it
    return () => { live = false; clearTimeout(t); };
  });
  const freePorts = $derived(Object.entries(portNames).filter(([i]) => !node?.interfaces?.[i]).map(([, n]) => n));
  const FREE_SHOWN = 12;

  // ---------------------------------------------------------------- where it runs (cluster): one dropdown, Automatic first
  let members = $state([]), placed = $state({}), placeMsg = $state(""), placing = $state(false), moveNow = $state(null);
  // the machines a person is offered (row 23, as on Home): an administrator all of them; anyone else those that answer, any a device is pinned to, and the one this device is on or was lost with (it is started elsewhere from here)
  const seen = $derived(ctx?.role === "admin" ? members : members.filter((m) => m.id === "master" || ["healthy", "degraded"].includes(m.state) || Object.values(placed?.pins || {}).includes(m.id)
    || (node && [placed?.where?.[node.id], gone(node.id)?.from_id].includes(m.id))));
  const placeNode = $derived(node && seen.length > 1 ? node : null);
  const placeNeed = (n) => (n?.type === "vpcs" ? "vpcs" : n?.type === "qemu" ? "kvm" : null);
  // the machine's own word on each kind (server: placement.can_of); a server without it: the older two-kind answer
  const CAN = { qemu: "qemu", vpcs: "vpcs", iol: "iol", docker: "container", dynamips: "dynamips", ethswitch: "switch", ethhub: "switch", frswitch: "switch", atmswitch: "switch" };
  // a kind not in CAN stays on the master, as the server says (placement.py: other types stay on the master; review D15)
  const placeOk = (m, n) => (m.can ? (CAN[n?.type] ? !!m.can[CAN[n.type]] : m.id === "master") : m.id === "master" || (!!placeNeed(n) && m[placeNeed(n)]));
  $effect(() => {
    const id = node?.id, labId = lab?.id;
    placeMsg = "";
    if (id == null || !labId) return;
    let active = true;
    // The machines and where each device runs come with the lab (the engine's objects in the socket snapshot, kept current
    // by events): the panel opens filled and asks nothing. An older server sends no such objects: both are asked, as before.
    const tiles = machines?.length > 1 ? machines.map((m) => ({ ...m, kvm: !!m.can?.qemu, vpcs: !!m.can?.vpcs })) : null;   // `can` kept: placeOk reads it
    if (tiles && engine?.nodes) { members = tiles; placed = untrack(() => placedOf({ engine, placement, states, pins })); return; }
    if (tiles) members = tiles;
    Promise.all([tiles ? Promise.resolve(tiles) : lget(null, "/lab/placement/members"), lget(null, "/lab/placement")])
      .then(([m, p]) => { if (active) { members = m; placed = p; } })
      .catch(() => { if (active && !tiles) members = []; });          // a master without the cluster module: no selector
    return () => { active = false; };
  });
  const pinOf = (nid) => placed?.pins?.[nid] || "auto";
  const gone = (nid) => placed?.moves?.[nid];
  const freeOf = (m) => (m.free_mb == null ? "" : m.free_mb >= 1024 ? `${(m.free_mb / 1024).toFixed(1)} GB free` : `${m.free_mb} MB free`);
  const healthy = (m) => m.id === "master" || ["healthy", "degraded"].includes(m.state);
  // the machine's readable name, never its raw id (F11); a device that does not run claims no machine
  const whereName = (nid) => { const id = placed?.where?.[nid] || placement?.[nid]?.id || "master"; return machineName({ id, name: members.find((m) => m.id === id)?.name || placement?.[nid]?.name || "Another machine" }); };
  let tick = $state(Date.now());
  const syncAt = (nid) => (placed?.where?.[nid] && placed.where[nid] !== "master" ? placed?.synced?.[nid] : null);
  const syncAgo = (at) => { const m = Math.max(0, Math.round((tick / 1000 - at) / 60)); return m < 1 ? "just now" : `${m} min ago`; };
  const hhmm = (at) => new Date(at * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  $effect(() => {
    if (placeNode?.type !== "qemu") return;
    const t = setInterval(() => { tick = Date.now(); lget(null, "/lab/placement").then((p) => { placed = p; }).catch(() => {}); }, 30000);
    return () => clearInterval(t);
  });
  // Move a RUNNING device: the popup lists where it can go and says what will happen there (keeps running, or restarts).
  let mv = $state({ open: false, plan: null, pick: null, err: "", busy: false });
  const moving = (nid) => { const j = placed?.moving?.[nid]; return j && !(j.id && OKD.has(j.id)) ? j : undefined; };
  const secs = (s) => (s < 90 ? `about ${Math.max(5, Math.round(s / 5) * 5)} s` : `about ${Math.round(s / 60)} min`);
  // one machine is always chosen (row 80)
  async function loadPlan(nid) {
    try { mv.plan = await lget(null, `/lab/placement/move_plan?node=${nid}`); if (!mv.plan?.targets?.some((t) => t.member === mv.pick)) mv.pick = mv.plan?.targets?.[0]?.member ?? null; } catch (e) { mv.err = e.message; }
  }
  $effect(() => {                                           // filled before it opens: fetched as soon as a running device is selected
    const id = node?.id;
    if (id == null || !running.has(Number(id)) || !placeNode) { mv.plan = null; return; }
    loadPlan(id);
  });
  $effect(() => {                                           // progress while a move runs
    const id = node?.id;
    if (id == null || !(moving(id)?.state === "running" || moving(id)?.state === "starting")) return;
    const t = setInterval(() => lget(null, "/lab/placement").then((p) => { placed = p; }).catch(() => {}), 1000);
    return () => clearInterval(t);
  });
  const chosen = $derived(mv.plan?.targets?.find((x) => x.member === mv.pick));   // none once the device has stopped: its plan is dropped
  $effect(() => { node?.id; untrack(() => { mv.open = false; }); });   // the popup is about one device
  function openMove() { mv.open = true; mv.pick = mv.plan?.targets?.[0]?.member ?? null; mv.err = ""; loadPlan(node.id); }
  const closeMove = () => { mv.open = false; };
  async function confirmMove() {
    const t = chosen;
    if (!t) return;
    mv.busy = true; mv.err = "";                            // the popup closes when the server took it, and keeps its refusal (row 59)
    try {
      await post("/lab/placement/move", { node: node.id, member: t.member, kind: t.kind, confirm: true });
      mv.open = false;
      placed = await lget(null, "/lab/placement");
    } catch (e) { await loadPlan(node.id); mv.err = e.message; } finally { mv.busy = false; }
  }
  async function quickInstead(member) {                       // after a refused warm move: the user picks the quick one
    try {
      await post("/lab/placement/move", { node: node.id, member, kind: "quick", confirm: true });
      placed = await lget(null, "/lab/placement");
    } catch (e) { mv.err = e.message; }
  }
  async function cancelMove() {
    try { await post("/lab/placement/move/cancel", { node: node.id }); } catch (e) { mv.err = e.message; }
  }
  async function reapply() {                                  // types the config that was read before the move into the device again
    const nid = node.id;                                     // it runs on the server (minutes: device boot + typing); we follow it
    try {
      await post("/lab/placement/reapply", { node: nid });
      if (placed?.moving?.[nid]) placed.moving[nid].reapply = "running";
      placed = { ...placed };
      for (let i = 0; i < 180; i++) {
        await new Promise((r) => setTimeout(r, 2000));
        placed = await lget(null, "/lab/placement");
        const j = placed?.moving?.[nid];
        if (!j || j.reapply !== "running") {
          if (j?.reapply === "failed") mv.err = j.reapply_msg;
          break;
        }
      }
    } catch (e) { mv.err = e.message; }
  }
  const dismissMove = () => { OKD.add(moving(node.id)?.id); mv.err = ""; if (placed?.moving) delete placed.moving[node.id]; placed = { ...placed }; };
  async function moveTo(nid, member, now = false, list = null) {
    placing = true; placeMsg = ""; moveNow = null;
    try {
      if (gone(nid)) {                                       // leave the dead machine, then start it where chosen
        const r = await post("/lab/placement/move", { node: nid, member, confirm: true, now });
        placeMsg = r.message || "";
        if (r.needs_now) { putBack(list); moveNow = { nid, member }; return; }   // said first: the user chooses to move now (M-28)
        onAction("start", { id: nid });
      } else await post("/lab/placement", { node: nid, member });
      placed = await lget(null, "/lab/placement");
    } catch (e) {
      placeMsg = e.message; putBack(list);
    } finally { placing = false; }
  }

  // a refused choice: the list says again where the device is placed; its value alone, unchanged, never put it back (Duet C-208)
  const putBack = (list) => { if (list && node) list.value = pinOf(node.id); };

  // ---------------------------------------------------------------- live numbers and addresses (only while it runs)
  let addrData = $state(null), clock = $state(Date.now());
  const addrNode = $derived(node && running.has(Number(node.id)) ? node.id : null);
  const addrsOf = (ifid) => addrData?.[String(addrNode)]?.[String(ifid)];
  const learnedAgo = (t) => `learned from traffic, ${Math.max(0, Math.round(clock / 1000 - t))} s ago`;
  // the clipboard needs a secure page; on plain http the text is selected for Ctrl+C instead, never an error
  // A screen's address is this server's door for a desktop viewer, opened for one minute when the signed-in user asks
  // for that device's link. The address shown here was built without asking, so a viewer given it was shut out with no
  // reason (second pass 12-08, P-32). Copy asks, copies the address the server gives, and says how long it holds.
  let doorSaid = $state(""), addrSaid = $state("");
  async function copyAddr(n, addr, el) {
    doorSaid = "";
    if (!screenKind(n)) { doorSaid = (await copyText(addr, el)) ? "Copied." : SELECTED; return; }
    try {
      const d = await get(`/console/screen?node=${n.id}`);
      if (d.reason) { doorSaid = d.reason; return; }
      // the server's address may differ from the one shown (RDP): then the one shown is not selected, the right one is said
      const url = d.url || addr;
      const ok = await copyText(url, url === addr ? el : null);
      doorSaid = (ok ? "Copied." : url === addr ? SELECTED : `Not copied (this page cannot reach the clipboard over http): ${url}`) + " Connect within one minute.";
    } catch (e) { doorSaid = e.message; }
  }
  $effect(() => { node?.id; doorSaid = addrSaid = ""; });        // what a copy said belongs to the device it was said for
  $effect(() => {
    const id = addrNode, labId = lab?.id;
    if (id == null || !labId) { addrData = null; return; }
    const path = "/lab/addrs";
    addrData = peek(null, path) || null;
    let active = true, pending = false;
    async function refresh() {
      if (document.hidden || pending) return;
      pending = true;
      try {
        const data = await lget(null, path);
        if (active) { addrData = data; clock = Date.now(); }
      } catch { /* keep the last data */ } finally { pending = false; }
    }
    refresh();
    const timer = setInterval(refresh, 5000);
    document.addEventListener("visibilitychange", refresh);
    return () => { active = false; clearInterval(timer); document.removeEventListener("visibilitychange", refresh); };
  });

  let historyMinutes = $state(60), historyData = $state(null), historyError = $state("");
  const historyNode = $derived(node && running.has(Number(node.id)) ? node.id : null);
  const historyPoints = $derived(historyData?.points || []);
  const historySeries = (index) => historyPoints.map((p) => [p[0], index === 3 ? p[3] + p[4] : p[index]]).filter((p) => p[1] != null);
  const spark = (series, floor = 0) => {
    const first = series[0]?.[0] ?? 0, span = (series.at(-1)?.[0] ?? first) - first;
    const max = Math.max(floor, ...series.map((p) => p[1]), 1);
    return series.map(([t, v]) => `${span ? (t - first) * 100 / span : 50},${30 - Math.max(0, v) * 28 / max}`).join(" ");
  };
  const trafficRate = (v) => v >= 1000000 ? `${(v / 1000000).toFixed(1)} Mbit/s` : v >= 1000 ? `${(v / 1000).toFixed(1)} kbit/s` : `${Math.round(v)} bit/s`;
  $effect(() => {
    const id = historyNode, labId = lab?.id, minutes = historyMinutes;
    if (id == null || !labId) { historyData = null; historyError = ""; return; }
    const path = `/history?node=${encodeURIComponent(id)}&minutes=${minutes}&scope=${encodeURIComponent(labId)}`;
    historyData = peek(null, path) || null;
    historyError = "";
    let active = true, pending = false;
    async function refresh() {
      if (document.hidden || pending) return;
      pending = true;
      try {
        const data = await lget(null, path);
        if (active) { historyData = data; historyError = ""; }
      } catch (e) {
        if (active) historyError = e.message;
      } finally { pending = false; }
    }
    refresh();
    const timer = setInterval(refresh, 15000);
    document.addEventListener("visibilitychange", refresh);
    return () => { active = false; clearInterval(timer); document.removeEventListener("visibilitychange", refresh); };
  });

  // D11: the console's address on request, only while it runs, built by the function the Console action uses
  const consoleAddr = (n) => {
    const r = rt(n.id);
    if (!r?.console || !running.has(Number(n.id))) return null;
    return consoleUrl(n, location.hostname, r.console);
  };
</script>

{#snippet prop(f)}
        <label class="ds-field"><span class="lbl">{f.label}</span>
          {#if f.list}
            <select class="ds-select" data-prop={f.key} bind:value={form[f.key]} disabled={hwLocked || !editable}>
              {#if form[f.key] && !f.list.some((o) => o.value === form[f.key])}<option value={form[f.key]}>{form[f.key]}</option>{/if}
              {#each f.list as o}<option value={o.value}>{o.label}</option>{/each}
            </select>
          {:else if f.text}
            <input class="ds-input" type="text" data-prop={f.key} spellcheck="false" bind:value={form[f.key]} disabled={hwLocked || !editable} />
          {:else}
            <input class="ds-input" type="number" data-prop={f.key} min={f.min} max={f.max} step={f.step || 1} bind:value={form[f.key]} disabled={hwLocked || !editable} />
          {/if}
        </label>
{/snippet}
{#snippet act(c, target, word = true)}
  {@const Icon = ICONS[c.iconFor?.(target) || c.icon]}
  <button class="ds-btn s {c.tone === 'bad' ? 'danger' : 'quiet'}" data-cmd={c.id} disabled={!can(c, target)} title={why(c, target)} onclick={() => c.run(ctx, target)}>
    {#if Icon}<Icon size={16} />{/if}{#if word}<span>{c.label}</span>{/if}</button>
{/snippet}

<section class="pane" data-pane="inspector" aria-label="Properties">
  <div class="body">
    {#if node}
      {@const st = stateOf(node.id)}
      {@const r = rt(node.id)}
      {#if ["failed", "unavailable"].includes(st.name) || st.reason}<div class="cannot"><Told name={node.name} state={st} {...told} /></div>{/if}

      <section class="sec">
        <h3>Properties</h3>
        <dl class="props"><dt>Type</dt><dd>{templateLabel(node.template, devices, node.image)}</dd>
          {#if syncAt(node.id)}<dt>Disk synced</dt><dd data-synced>{syncAgo(syncAt(node.id))}</dd>{/if}</dl>
        {#if opts === null}<Wait rows={3} />
        {:else if FIELDS.length}
          {#if hwLocked && editable}{@const stop = commands.find((c) => c.id === "node.stop")}
            <div class="first">Stop the device to change these.<button class="ds-btn s" data-stop-first disabled={!can(stop, node)} title={why(stop, node)} onclick={() => ctx.send({ op: "stop", node: node.id })}><Stop size={16} class="stop" />Stop</button></div>{/if}
          <div class="form" data-props>
            {#each FIELDS.filter((x) => !x.deep) as f (f.key)}{@render prop(f)}{/each}
          </div>
          {#if FIELDS.some((x) => x.deep)}
            <details class="deep"><summary>Advanced</summary><div class="form">{#each FIELDS.filter((x) => x.deep) as f (f.key)}{@render prop(f)}{/each}</div></details>
          {/if}
          {#if !editable}<p class="hint">Your role can run labs but not change them.</p>{/if}
          {#if "image" in changed && states[node.id]?.name !== "never_built"}<p class="hint warn">Its disk was made from the old image: wipe the device after this change. It does not start before that.</p>{/if}
          {#if badNum}<p class="hint bad">{badNum.label}: a whole number from {badNum.min} to {badNum.max}.</p>{/if}
          {#if Object.keys(changed).length}
            <div class="row end">
              <button class="ds-btn s" onclick={() => { formFor = null; form = Object.fromEntries(FIELDS.map((x) => [x.key, node[x.key] == null ? "" : String(node[x.key])])); }}>Undo changes</button>
              <button class="ds-btn s primary" data-apply disabled={!!badNum || hwLocked} onclick={applyProps}>Apply</button>
            </div>
          {/if}
        {:else if optsBad}
          <Message tone="bad">{optsBad} <button class="ds-btn s" onclick={() => optsAsk++}>Try again</button></Message>
        {:else if !isSwitch(node)}
          <p class="muted">This device has no settings to change.</p>
        {/if}
      </section>
      {#if isSwitch(node)}<L6fSwitchPorts {node} {editable} running={hwLocked} send={(op) => ctx.send(op)} />{/if}
      <DecCParts {node} running={isUp(node.id)} onOpen={(p) => onAction("partconsole", p)} />
      <DecCLogin {node} {editable} />
      {#if node.type === "dynamips"}<DecCSlots {node} {editable} running={hwLocked} send={(op) => ctx.send(op)} />{/if}

      {#if placeNode}
        {@const locked = hwLocked || placing}
        <section class="sec" data-runson>
          <h3>Runs on</h3>
          {#if isUp(node.id)}<p class="where" data-where>{whereName(node.id)}</p>{/if}
          <label class="ds-field"><span class="lbl">{gone(node.id) ? `${gone(node.id).from} does not answer: start it on` : "Place it on"}</span>
            <select class="ds-select" data-place disabled={(locked && !gone(node.id)) || !editable} value={pinOf(node.id)} onchange={(e) => moveTo(node.id, e.currentTarget.value, false, e.currentTarget)}
                    title={locked && !gone(node.id) ? "Stop the device to place it elsewhere" : ""}>
              <option value="auto">Automatic (the best machine at start)</option>
              {#each seen as m (m.id)}
                {@const ok = placeOk(m, node) && healthy(m) && gone(node.id)?.from_id !== m.id}
                <option value={m.id} disabled={!ok}>{machineName(m)}{healthy(m) ? (freeOf(m) ? `, ${freeOf(m)}` : "") : `, ${machineState(m.state).toLowerCase()}`}{m.tight ? ", host tight" : ""}{placeOk(m, node) ? "" : `, ${kindLabel(node.type).toLowerCase()} not supported`}</option>
              {/each}
            </select>
          </label>
          {#if running.has(Number(node.id)) && !gone(node.id) && mv.plan?.targets?.length && !moving(node.id)}
            <button class="ds-btn s" data-move onclick={openMove}>Move to another machine</button>
          {:else if running.has(Number(node.id)) && !gone(node.id) && !moving(node.id) && mv.plan?.why}
            <details class="ds-details"><summary>No other machine can take it now</summary><p class="muted" data-move-why>{mv.plan?.why}</p></details>   <!-- the server says why (a serial peer here, machines off) -->
          {/if}
          {#if moving(node.id)}
            {@const j = moving(node.id)}
            <div class="moving" data-moving role="status">
              {#if j.state === "failed"}
                <span>{j.reason}</span>
                {#if mv.err}<span class="bad" role="alert">{mv.err}</span>{/if}
                <div class="row">{#if j.offer_quick}<button class="ds-btn s" data-quick onclick={() => quickInstead(j.to)}>Quick move</button>{/if}
                  <button class="ds-btn s" onclick={dismissMove}>OK</button></div>
              {:else if j.state === "done"}
                <span>Moved to {members.find((m) => m.id === j.to)?.name || "the other machine"}.{j.notice ? " " + j.notice : ""}</span>
                {#if j.reapply === "running"}<span data-reapplying>Re-applying the settings</span>
                {:else if j.notice && !j.fixed}<button class="ds-btn s" data-reapply onclick={reapply}>Re-apply settings</button>{/if}
                {#if mv.err}<span class="bad">{mv.err}</span>{/if}
                <button class="ds-btn s" onclick={dismissMove}>OK</button>
              {:else}
                <span>{j.kind === "live" ? "Moving, it keeps running" : "Moving, it restarts there"}: {j.phase}</span>
                <i class="bar"><i style="width:{j.pct}%"></i></i>
                <button class="ds-btn s" onclick={cancelMove}>Cancel</button>
              {/if}
            </div>
          {/if}
          {#if gone(node.id) && node.type === "qemu"}
            <small class="hint" data-asof>{gone(node.id).as_of ? `It starts from its disk as of ${hhmm(gone(node.id).as_of)}.` : "Its disk was never synced: it starts fresh."}</small>
          {/if}
          {#if placeMsg}<p class="hint bad" role="alert">{placeMsg}</p>{/if}
          {#if moveNow}<button class="ds-btn" disabled={placing} onclick={() => moveTo(moveNow.nid, moveNow.member, true)}>Move now</button>{/if}
          {#if mv.open}
            <Dialog open title="Move {node.name}" size="s" data-movepop onclose={closeMove}>   <!-- the one popup (F48 review) -->
              <div class="pop">
                <div class="targets" role="radiogroup" aria-label="Where to">
                  {#each mv.plan?.targets || [] as t (t.member)}
                    <label class="target" class:on={mv.pick === t.member} data-target={t.member}><input type="radio" name="target" value={t.member} bind:group={mv.pick} />
                      <span><b>{machineName({ id: t.member, name: t.name })}</b>
                      <small>{t.kind === "live" ? "Keeps running" : t.kind === "warm" ? "Restarts there, cables back in about 1 s" : "Restarts there"}, {secs(t.est_s)}</small>
                      {#if t.unsaved}<small class="warn" data-unsaved>{t.unsaved}</small>{/if}</span>
                    </label>
                  {:else}<p class="muted">No other machine can take it right now.</p>{/each}
                </div>
                {#if mv.err}<Message tone="bad">{mv.err}</Message>{/if}
                <div class="row end">
                  <button class="ds-btn s" onclick={closeMove}>Close</button>
                  <button class="ds-btn s primary" disabled={!mv.pick || mv.busy} onclick={confirmMove}>
                    {mv.pick ? (chosen?.kind === "live" ? "Move, keep it running" : "Move and restart it") : "Move"}</button>
                </div>
              </div>
            </Dialog>
          {/if}
        </section>
      {/if}

      <section class="sec">
        <h3>{isSwitch(node) ? "Cables" : "Ports"} {#if Object.keys(node.interfaces || {}).length + freePorts.length}<span class="muted">{Object.keys(node.interfaces || {}).length + freePorts.length}</span>{/if}</h3>   <!-- a built-in switch lists its ports above: here only what is cabled (row 82) -->
        {#if Object.keys(node.interfaces || {}).length + freePorts.length}
          <table class="ds-table ifs">
            <thead><tr><th>Port</th><th>Connected to</th><th class="num">State</th></tr></thead>
            <tbody>
              {#each Object.entries(node.interfaces || {}) as [ifid, f]}
                {@const lr = rtLink(node.id, ifid)}
                {@const pr = peer(node.id, ifid)}
                {@const on = lr?.up !== false && running.has(Number(node.id))}
                <tr data-if={ifid}>
                  <td><b>{f.name}</b></td>
                  <td class="peer">{pr.text}</td>
                  <td class="num"><span class="led" class:on title={on ? "Up" : lr?.up === false ? "Traffic stopped" : "Not running"}></span>
                    {#if pr.link && lr?.capturing}<span class="rec" title="Capturing"><Radio size={16} /></span>{/if}</td>
                </tr>
                {#if addrsOf(ifid)}
                  {@const a = addrsOf(ifid)}
                  <tr class="addr" data-addrs><td></td><td colspan="2">
                    {#each [...a.ipv4, ...a.ipv6] as ip (ip)}{@const at = a.at?.[ip] ?? a.last_seen}<span class="ip" class:old={clock / 1000 - at > 600} title={learnedAgo(at)}>{ip}<button type="button" class="cp" title="Copy {ip}" aria-label="Copy {ip}" onclick={async (e) => (addrSaid = (await copyText(ip, e.currentTarget.previousSibling)) ? `Copied ${ip}.` : SELECTED)}><Copy size={16} /></button></span>{/each}
                    <span class="mac">{a.mac}</span></td></tr>
                {/if}
              {/each}
              {#if freePorts.length}<tr data-free><td colspan="3" class="free" title={freePorts.join(", ")}>Free: {freePorts.slice(0, FREE_SHOWN).join(", ")}{freePorts.length > FREE_SHOWN ? ` and ${freePorts.length - FREE_SHOWN} more` : ""}</td></tr>{/if}
            </tbody>
          </table>
          {#if addrSaid}<p class="hint" data-addr-said>{addrSaid}</p>{/if}
        {:else}
          <p class="muted">No cables yet. Pick Cable in the row above the drawing, then click this device.</p>
        {/if}
      </section>

      {#if historyNode != null}
        <section class="sec" data-live>
          <div class="hrow"><h3>Live</h3>
            <div class="ds-seg" role="radiogroup" aria-label="History period">
              {#each [[60, "1 h"], [1440, "24 h"], [10080, "7 d"]] as [minutes, label]}
                <button type="button" role="radio" aria-checked={historyMinutes === minutes} onclick={() => (historyMinutes = minutes)}>{label}</button>
              {/each}
            </div>
          </div>
          {#if historyError}<p class="hint" role="status">No history: {historyError}</p>{/if}
          {#each [[1, "CPU", " %", "cpu", r?.cpu_pct], [2, "Memory", " MB", "ram", r?.mem_mb], [3, "Traffic", "", "traffic", null]] as [index, label, unit, key, now]}
            {@const series = historySeries(index)}
            {@const v = series.at(-1)?.[1] ?? now}
            <div class="historyrow">
              <div><span>{label}</span><b data-metric={key}>{index === 3 ? (v == null ? NONE : trafficRate(v)) : measured(v, unit)}{index === 2 && v != null && node.ram ? ` of ${node.ram} MB` : ""}</b></div>
              {#if series.length > 1}<svg viewBox="0 0 100 32" preserveAspectRatio="none" role="img" aria-label={`${label} history`}><polyline points={spark(series, index === 1 ? 100 : 0)} /></svg>{/if}
            </div>
          {/each}
          {#if r?.boot_s}<p class="muted">Its last boot took {r.boot_s} s</p>{/if}
        </section>
      {/if}

      {#if consoleAddr(node)}
        {@const addr = consoleAddr(node)}
        <details class="conn" data-connection>
          <summary>Connection details</summary>
          <p class="hint">For your own terminal program.</p>
          <div class="addrline"><code>{addr}</code><button class="ds-btn s quiet" data-copy title="Copy the address" onclick={(e) => copyAddr(node, addr, e.currentTarget.previousElementSibling)}><Copy size={16} /> Copy</button></div>
          {#if doorSaid}<p class="hint" data-door>{doorSaid}</p>{/if}
        </details>
      {/if}
    {:else if link}
      {@const q = rtLink(link.a.node, link.a.iface)?.quality || {}}
      {@const lr = rtLink(link.a.node, link.a.iface)}
      <div class="ends">
        <div><b>{nodeName(link.a.node)}</b><small>{lab.nodes[String(link.a.node)]?.interfaces?.[String(link.a.iface)]?.name}</small></div>
        <span class="wire" class:down={lr?.up === false}></span>
        <div><b>{link.b.node !== undefined ? nodeName(link.b.node) : lab.networks[String(link.b.network)]?.name}</b><small>{link.b.node !== undefined ? lab.nodes[String(link.b.node)]?.interfaces?.[String(link.b.iface)]?.name : netWord(lab.networks[String(link.b.network)] || {})}</small></div>
      </div>
      <dl class="props">
        <dt>State</dt><dd class:bad={lr?.up === false}>{lr?.up === false ? "Traffic stopped" : lr?.live ? "Up" : "Not running"}</dd>
        {#if lr?.link?.not_applied}<dt>Not applied</dt><dd class="bad">{sentence(lr.link.not_applied)}</dd>{/if}
        <dt>Delay</dt><dd>{q.delay_ms || 0} ms{q.jitter_ms ? `, ±${q.jitter_ms} ms` : ""}</dd>
        <dt>Loss</dt><dd>{q.loss_pct || 0} %</dd>
        <dt>Bandwidth</dt><dd>{rate(q.rate_kbit)}</dd>
        <dt>Capture</dt><dd>{lr?.capturing ? "Recording" : "Off"}</dd>
      </dl>
      <div class="acts">{#each cmds(LINK_ACTS, link) as c (c.id)}{@render act(c, link)}{/each}</div>
    {:else if net}
      {@const members_ = nodes.filter((n) => Object.values(n.interfaces || {}).some((f) => Number(f.network_id) === Number(net.id)))}
      <section class="sec"><h3>Connected <span class="muted">{count(members_.length, "device")}</span></h3>
        {#each members_ as n (n.id)}<button class="rowbtn" onclick={() => onSelect([`n:${n.id}`])}><DeviceIcon name={n.icon || n.template} src={pic(n)} size={22} />{n.name}</button>
        {:else}<p class="muted">Nothing is connected yet.</p>{/each}
      </section>
      {#if net.type === "ovs"}<L6fOvsNet {net} {editable} send={(op) => ctx.send(op)} />{/if}
    {:else if drawn}
      <!-- a text or a shape: what it is and its Style dialog (F8); one made with another tool is moved and deleted only -->
      {#if drawn.it}
        <h3 class="labname">{KIND_WORD[drawn.it.kind]}</h3>
        {#if drawn.it.kind === "text"}<p class="quote">{drawn.it.text}</p>{/if}
        <dl class="props">
          <dt>Size</dt><dd>{Math.round(drawn.it.width)} × {Math.round(drawn.it.height)}</dd>
          {#if drawn.it.rotation}<dt>Rotation</dt><dd>{drawn.it.rotation} degrees</dd>{/if}
          <dt>Layer</dt><dd>{drawn.it.z >= ABOVE ? "In front of devices" : "Behind devices"}</dd>
        </dl>
        <div class="row"><button class="ds-btn s" data-style disabled={!editable} onclick={() => ctx.open("shape", { id: drawn.id, item: drawn.it })}>Style</button></div>
      {:else}
        <p class="muted">This drawing was made with another tool: it can be moved or deleted here, not edited.</p>
      {/if}
    {:else if selection.length > 1}
      <p class="muted">{count(selection.length, "item")} selected</p>
    {:else}
      <p class="muted">Select a device, a cable or a switch to see its details.</p>
    {/if}
  </div>
</section>

<style>
  .pane { display: flex; flex-direction: column; height: 100%; background: var(--panel); min-width: 0; color: var(--text); font-size: var(--fs-sm); }
  .body { flex: 1; overflow: auto; padding: var(--sp-4); display: flex; flex-direction: column; gap: var(--sp-4); }
  .cannot { margin: calc(-1 * var(--sp-4)) calc(-1 * var(--sp-4)) 0; border-bottom: 1px solid var(--border); }
  .row { display: flex; align-items: center; gap: var(--sp-2); flex-wrap: wrap; } .row.end { justify-content: flex-end; }
  .acts { display: flex; flex-wrap: wrap; gap: var(--sp-1); }
  .sec { display: flex; flex-direction: column; gap: var(--sp-2); } .sec + :global(.sec), :global(.sec) + .sec { padding-top: var(--sp-4); border-top: 1px solid var(--border); }
  h3 { margin: 0; display: flex; align-items: baseline; gap: var(--sp-2); font: var(--fw-strong) var(--fs-md) var(--font-ui); color: var(--text); } h3 .muted { font-weight: var(--fw-regular); font-size: var(--fs-sm); }
  .props { display: grid; grid-template-columns: max-content 1fr; gap: var(--sp-1) var(--sp-4); margin: 0; }
  .props dt { color: var(--muted); } .props dd { margin: 0; overflow-wrap: anywhere; font-variant-numeric: tabular-nums; } dd.bad { color: var(--bad-text); font-weight: var(--fw-strong); }
  .form { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: var(--sp-3); align-items: end; }
  .form > :global(.ds-field:first-child:has(select)) { grid-column: 1 / -1; }
  .deep summary { cursor: pointer; width: max-content; color: var(--muted); } .deep summary:hover { color: var(--text); } .deep .form { margin-top: var(--sp-2); }
  .lbl { font: var(--fw-medium) var(--fs-sm)/1.3 var(--font-ui); color: var(--muted); }
  .ds-input, .ds-select { width: 100%; font-size: var(--fs-sm); }
  .first { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: var(--sp-2); padding: var(--sp-2) var(--sp-3); border: 1px solid var(--border); border-radius: var(--r-ctl); background: var(--panel-2); }
  .hint { margin: 0; color: var(--muted); } .hint.warn, .warn { color: var(--warn-text); } .hint.bad, .bad { color: var(--bad-text); }
  .where { margin: 0; font-weight: var(--fw-strong); }
  .peer { color: var(--muted); overflow-wrap: anywhere; }
  .led { display: inline-block; width: 8px; height: 8px; border-radius: 50%; border: 2px solid var(--device-off); vertical-align: middle; } .led.on { background: var(--ok); border-color: var(--ok); }
  .rec { color: var(--bad); margin-left: var(--sp-1); vertical-align: middle; }
  .addr td { height: auto; border-bottom: 0; padding-top: 0; color: var(--muted); }
  .addr .ip.old { color: var(--muted); }
  .addr .ip { display: inline-flex; align-items: center; gap: 2px; margin-right: var(--sp-2); color: var(--text); font-family: var(--font-mono); } .addr .mac { font-family: var(--font-mono); }
  .cp { display: inline-grid; place-items: center; width: 24px; height: 24px; border: 0; background: none; color: var(--muted); cursor: pointer; border-radius: var(--r-ctl); } .cp:hover { color: var(--text); background: var(--panel-2); }
  .hrow { display: flex; align-items: center; justify-content: space-between; gap: var(--sp-2); }
  .historyrow div { display: flex; justify-content: space-between; gap: var(--sp-2); color: var(--muted); } .historyrow b { color: var(--text); font-variant-numeric: tabular-nums; }
  .historyrow svg { display: block; width: 100%; height: 28px; color: var(--accent); } .historyrow polyline { fill: none; stroke: currentColor; stroke-width: 1.5; vector-effect: non-scaling-stroke; }
  .conn { border-top: 1px solid var(--border); padding-top: var(--sp-4); } .conn summary { cursor: pointer; font-weight: var(--fw-strong); } .conn .hint { margin: var(--sp-2) 0 var(--sp-1); }
  .addrline { display: flex; align-items: center; gap: var(--sp-2); } .addrline code { flex: 1; min-width: 0; overflow-wrap: anywhere; font: var(--fs-sm) var(--font-mono); padding: var(--sp-1) var(--sp-2); background: var(--panel-2); border-radius: var(--r-ctl); user-select: all; }
  .ends { display: grid; grid-template-columns: minmax(0, max-content) minmax(40px, 120px) minmax(0, max-content); align-items: center; gap: var(--sp-3); } .ends b { display: block; } .ends :is(b, small) { overflow-wrap: anywhere; } .ends small { color: var(--muted); font-size: var(--fs-sm); }
  .wire { height: 2px; background: var(--link); } .wire.down { background: repeating-linear-gradient(90deg, var(--bad) 0 4px, transparent 4px 8px); }
  .quote { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; color: var(--text); }
  .muted { color: var(--muted); margin: 0; }
  .rowbtn { display: flex; align-items: center; gap: var(--sp-2); width: 100%; padding: var(--sp-1) 0; border: 0; background: none; color: var(--text); font: inherit; cursor: pointer; text-align: left; }
  .moving { display: flex; flex-direction: column; align-items: flex-start; gap: var(--sp-2); } .moving .bar { display: block; align-self: stretch; height: 6px; border-radius: var(--r-pill); background: var(--panel-2); overflow: hidden; } .moving .bar i { display: block; height: 100%; background: var(--accent); }
  .pop { display: flex; flex-direction: column; gap: var(--sp-3); }   /* inside the shared Dialog */
  .targets { display: flex; flex-direction: column; gap: var(--sp-2); }
  .target { display: flex; align-items: flex-start; gap: var(--sp-3); padding: var(--sp-3); border: 1px solid var(--border-strong); border-radius: var(--r-ctl); cursor: pointer; } .target span { display: flex; flex-direction: column; gap: 2px; }
  .target input { margin: 2px 0 0; accent-color: var(--accent); } .target small { color: var(--muted); font-size: var(--fs-sm); } .target.on { border-color: var(--accent); background: var(--accent-soft); }
</style>
