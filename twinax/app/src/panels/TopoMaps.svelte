<script>
  import { asking } from "../lib/desktop.js";
  import Message from "../ds/Message.svelte";
  import Wait from "../ds/Wait.svelte";
  import DeviceIcon from "../DeviceIcon.svelte";
  // Logical topology (D10): the user's own picture of the network as a live view of this lab. Areas drawn on it stand for
  // devices (their state shows, a click opens the console); a cable drawn between two areas becomes a real link.
  import { onMount, untrack, tick } from "svelte";
  import { lget, lpost, lurl, peek, poll } from "./kit.js";
  import { outside } from "../lib/outside.js";
  import { cable, settle, pairKey, forget, held } from "../lib/topocable.js";
  import { leaveGuard, keepDraft, readDraft, dropDraft } from "../lib/unsaved.js";
  import { i_upload as UploadIcon, i_square as BoxIcon, i_circle as CircleIcon, i_spline as LineIcon,
           i_mouse_pointer_2 as PointerIcon, i_maximize as FullIcon, i_zoom_in as ZoomInIcon, i_zoom_out as ZoomOutIcon, i_trash as TrashIcon,
           i_terminal as ConsoleIcon, i_play as PlayIcon, i_square_stop as StopIcon, i_pencil as EditIcon,
           i_tag as LabelIcon, i_rotate_ccw as ReloadIcon, i_refresh_cw as WipeIcon, i_arrow_up_to_line as FrontIcon,
           i_arrow_down_to_line as BackIcon, i_crosshair as FindIcon } from "../lib/lucide.js";

  let { labPath, lab, act = () => {}, send = () => {}, onClose = () => {}, confirm = () => {}, setGuard = () => {}, onempty = () => {} } = $props();
  let maps = $state(untrack(() => peek(labPath, "/topomaps")) || []);
  let selected = $state(untrack(() => maps[0]?.id) || null);
  let edit = $state(false), dirty = $state(false), name = $state(""), areas = $state([]), lines = $state([]);
  let tool = $state("select"), device = $state(""), net = $state(""), sel = $state(null), drag = $state(null), draft = $state(null);
  let role = $state(peek(null, "/status")?.user?.role || null), runtime = $state({}), traffic = $state({}), msg = $state(null), busy = $state(false);
  let zoom = $state("fit"), showLabels = $state(true), hover = $state(null), dropping = $state(false);
  let imageBox = $state(null), stage = $state(null), fileInput = $state(null), hideTimer = null;
  let menu = $state(null);                                         // right-click menu: { x, y, kind: area|line, i }
  let undoStack = [], redoStack = [], lastSnap = null, restoring = false;   // editor history (Ctrl+Z / Ctrl+Y)
  let templates = $state([]), pending = $state(null), newTpl = $state(""), newName = $state("");   // creating real devices from the picture
  let ask = $state(null);                                          // the question on top of the editor: { text, choices, done }
  let saving = $state(false);                                      // the editor is frozen while its diagram is saved (audit 12-02)
  let kept = $state(null);                                         // an unsaved diagram kept from before (a reload, a new sign-in)
  const made = new Map();                                          // cables made from this editor (lib/topocable.js)
  const store = typeof sessionStorage === "undefined" ? null : sessionStorage;

  // ---- unsaved work (F72): Escape, an outside click, the close button, another diagram and Cancel all go through one
  // question (Save, Discard, Keep editing), asked only when something changed. Escape on the question keeps editing.
  function question(text, choices) {
    return new Promise((done) => { ask = { text, choices, done: (c) => { ask = null; done(c); } }; tick().then(() => stage?.querySelector("[data-ask] [data-first]")?.focus()); });
  }
  const leave = leaveGuard({
    dirty: () => dirty,
    ask: () => question(`Save the changes to “${name.trim() || current?.name || "this diagram"}”?`,
      [{ id: "save", label: "Save", primary: true }, { id: "discard", label: "Discard" }, { id: "keep", label: "Keep editing" }]),
    save: () => save(),
    discard: () => { dropDraft(store); choose(selected); },
  });
  // registered for as long as this panel is shown; cleared when it goes (the popup itself never clears it: a child's
  // effect runs before its parent's, and a reset there wiped this guard at once, F72 as reported)
  $effect(() => {
    setGuard(leave);
    return () => setGuard(null);
  });
  // a reload, a closed tab or another lab while the diagram is unsaved: the browser's own leave warning
  $effect(() => {
    if (!dirty) return;
    const warn = (e) => { if (asking()) return; e.preventDefault(); e.returnValue = ""; };       // (the desktop window's own buttons)
    addEventListener("beforeunload", warn);
    return () => removeEventListener("beforeunload", warn);
  });
  // kept in this tab while unsaved, so an ended session (sent to sign in) offers it back; written when a drag ends
  $effect(() => {
    const d = { lab: labPath, id: selected, name, areas, lines: lines.filter((l) => l.net) };
    if (edit && dirty && !drag && store) untrack(() => keepDraft(store, JSON.parse(JSON.stringify(d))));
  });

  const current = $derived(maps.find((m) => m.id === selected));
  const canEdit = $derived(role === "editor" || role === "admin");
  const nodes = $derived(Object.entries(lab?.nodes || {}).map(([id, n]) => ({ ...n, id: Number(id) })).sort((a, b) => a.name.localeCompare(b.name)));
  const nets = $derived(Object.entries(lab?.networks || {}).map(([id, n]) => ({ ...n, id: Number(id) })));
  const nodeOf = (id) => nodes.find((n) => n.id === Number(id));
  const unmapped = $derived(nodes.filter((n) => !areas.some((a) => a.node === n.id)));
  const members = (netId) => nodes.flatMap((n) => Object.entries(n.interfaces || {}).filter(([, i]) => i.network_id === Number(netId)).map(([ifid]) => [n.id, ifid]));
  const nodeState = (id) => { const r = runtime[id]; return !r ? "unknown" : r.status === 2 ? "running" : "stopped"; };
  const netUp = (netId) => { const m = members(netId); return m.length > 0 && m.every(([n]) => nodeState(n) === "running"); };
  const pps = (netId) => Math.max(0, ...members(netId).map(([n, i]) => traffic[`${n}:${i}`] || 0));
  const flow = (p) => (p <= 0 ? 0 : Math.max(0.35, 2.4 - Math.log10(p + 1) * 0.6));     // seconds per dash cycle: more traffic, faster
  const netName = (id) => nets.find((n) => n.id === Number(id))?.name || "a deleted cable or switch";
  const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
  const fmt = (s) => (s == null ? "–" : s < 3600 ? `${Math.floor(s / 60)} min` : `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`);
  const waiting = $derived(lines.some((l) => !l.net));             // a cable the server has not confirmed yet

  // a cable whose answer never came gets its line as soon as the lab shows it (F73: never a request to draw it again)
  // (audit 12-02) it runs when the lab changes AND when a waiting line is added: either can come first; the cable found
  // goes to the lab's Undo history once
  const waitingKeys = $derived(lines.filter((l) => l.pend).map((l) => l.pend).join(","));
  $effect(() => {
    const L = lab;
    if (!waitingKeys) return;
    untrack(() => { const r = settle(lines, made, L); if (r.lines !== lines) lines = r.lines; r.recovered.forEach((op) => act("recorded", op)); });
  });

  // every finished change while editing becomes one undo step (a drag counts once, when it ends)
  $effect(() => {
    const s = JSON.stringify({ areas, lines }), dragging = !!drag || pending != null, editing = edit;     // a box still waiting for its new device is no step
    untrack(() => {
      if (!editing) { lastSnap = s; undoStack = []; redoStack = []; return; }
      if (dragging) return;
      if (restoring) { restoring = false; lastSnap = s; return; }
      if (lastSnap !== null && s !== lastSnap) { undoStack.push(lastSnap); if (undoStack.length > 100) undoStack.shift(); redoStack = []; }
      lastSnap = s;
    });
  });
  function restore(from, to) {
    if (!from.length || pending != null) return;
    to.push(JSON.stringify({ areas, lines }));
    const s = JSON.parse(from.pop());
    restoring = true; areas = s.areas; lines = s.lines; sel = null; draft = null; dirty = true;
  }
  function onKey(e) {
    if (saving && e.key !== "Escape") return;                     // nothing changes while a save is on its way
    if (ask) {                                                    // the question takes Escape (keep editing), not the popup
      if (e.key === "Escape") { ask.done(ask.choices.at(-1).id); e.preventDefault(); e.stopImmediatePropagation(); }
      return;
    }
    if (e.target.closest?.("input, textarea, select")) return;
    if (e.key === "Escape" && (menu || draft || pending != null || (edit && sel))) {   // step back before closing the popup
      if (menu) menu = null; else if (draft) draft = null; else if (pending != null) cancelPending(); else sel = null;
      e.preventDefault(); e.stopImmediatePropagation(); return;
    }
    if (edit && e.key === "Delete" && sel) { e.preventDefault(); e.stopImmediatePropagation(); askRemove(); return; }   // F9: Delete asks first
    if (!edit || !(e.ctrlKey || e.metaKey)) return;
    const k = e.key.toLowerCase();
    if (k === "z" && !e.shiftKey) restore(undoStack, redoStack);
    else if (k === "y" || (k === "z" && e.shiftKey)) restore(redoStack, undoStack);
    else return;
    e.preventDefault(); e.stopImmediatePropagation();             // the canvas's own undo must not run too
  }
  async function askRemove() {
    const what = sel?.kind === "line" ? "this cable from the diagram" : `the area of ${nodeOf(areas[sel?.i]?.node)?.name || "this device"}`;
    if ((await question(`Remove ${what}? The lab itself is not changed.`, [{ id: "remove", label: "Remove", danger: true }, { id: "keep", label: "Cancel" }])) === "remove") removeSelected();
  }

  function choose(id) {
    selected = id;
    const m = maps.find((x) => x.id === id);
    name = m?.name || "";
    areas = (m?.areas || []).map((a) => ({ shape: "rect", label: "", ...a }));
    lines = (m?.links || []).map((l) => ({ ...l, points: l.points.map((p) => [...p]) }));
    edit = false; dirty = false; sel = null; draft = null; drag = null; tool = "select";
  }
  const select = async (id) => { if (await leave()) choose(id); };
  async function load() {
    try {
      maps = await lget(labPath, "/topomaps"); asked = true;
      if (!selected || !maps.some((m) => m.id === selected)) choose(maps[0]?.id || null);
      else if (!dirty && !edit) choose(selected);
      if (!edit && !kept && store) kept = readDraft(store, labPath, maps.map((m) => m.id));
    } catch (e) { msg = { bad: true, text: e.message }; }
  }
  function takeKept() {
    const d = kept; kept = null;
    choose(d.id); startEdit();
    name = d.name; areas = d.areas; lines = d.lines; dirty = true;
  }
  function dropKept() { kept = null; dropDraft(store); }
  async function loadRuntime() {
    try { runtime = Object.fromEntries(((await lget(labPath, "/lab")).nodes || []).map((n) => [n.id, n])); } catch (e) { /* next round */ }
    if (lines.length) { try { traffic = await lget(labPath, "/lab/traffic"); } catch (e) { /* next round */ } }
  }
  let asked = $state(untrack(() => !!peek(labPath, "/topomaps")));            // the list of diagrams has been read once
  $effect(() => { onempty(asked && !maps.length); });
  onMount(() => {
    if (selected) choose(selected);
    load();
    lget(null, "/status").then((s) => (role = s.user?.role)).catch(() => {});
    const stop = poll(loadRuntime, 2500);
    const onPaste = (e) => {                                          // paste a screenshot straight into a new diagram
      const f = [...(e.clipboardData?.files || [])].find((x) => /^image\/(png|jpeg)$/.test(x.type));
      if (f && canEdit && !edit) { e.preventDefault(); upload(f, `Pasted diagram ${maps.length + 1}`); }
    };
    window.addEventListener("paste", onPaste);
    window.addEventListener("keydown", onKey, true);
    return () => { stop(); window.removeEventListener("paste", onPaste); window.removeEventListener("keydown", onKey, true); };
  });

  async function run(fn) {
    busy = true; msg = null;
    try { return await fn(); } catch (e) { msg = { bad: true, text: e.message }; return null; } finally { busy = false; }
  }
  const readFile = (f) => new Promise((ok, bad) => { const r = new FileReader(); r.onload = () => ok(String(r.result).split(",", 2)[1]); r.onerror = () => bad(new Error("Could not read the image")); r.readAsDataURL(f); });
  async function upload(f, label) {
    if (!f) return;
    if (!(await leave())) return;                                  // a new picture replaces the editor: ask first (F72)
    await run(async () => {
      if (!/^image\/(png|jpeg)$/.test(f.type)) throw new Error("Use a PNG or JPEG picture.");
      if (f.size > 8 * 1024 * 1024) throw new Error("A picture is at most 8 MB.");
      const item = await lpost(labPath, "/topomaps", { name: (label || f.name.replace(/\.[^.]+$/, "")).slice(0, 120), image: await readFile(f) });
      maps = [...maps, item]; choose(item.id);
      startEdit();                                                   // straight into placing devices
    });
  }
  function onDrop(e) {
    e.preventDefault(); dropping = false;
    if (canEdit) upload([...(e.dataTransfer?.files || [])][0]);
  }
  // true once the server has the diagram; a failed save keeps the editor open and the changes marked unsaved
  // Editing is frozen while the save is on its way (Saving on the button), so the answer can never replace changes made
  // after the snapshot it carries (audit 12-02).
  async function save() {
    if (waiting) { msg = { bad: true, text: "A cable is still waiting for the server. Save once it shows, or remove it." }; return false; }
    if (saving) return false;
    saving = true; sel = null; draft = null; drag = null;
    const item = await run(() => lpost(labPath, "/topomaps/save", { id: selected, name, areas, links: lines }));
    saving = false;
    if (!item) return false;
    maps = maps.map((m) => (m.id === item.id ? item : m)); choose(item.id); dropDraft(store);
    return true;
  }
  // the editor's own question (Escape cancels only it, never the popup: audit 12-02)
  async function removeMap() {
    if ((await question(`Delete “${current.name}” and its picture?`, [{ id: "delete", label: "Delete", danger: true }, { id: "keep", label: "Cancel" }])) !== "delete") return;
    await run(async () => {
      await lpost(labPath, "/topomaps/delete", { id: selected });
      maps = maps.filter((m) => m.id !== selected); choose(maps[0]?.id || null);
    });
  }
  async function askWipe(n) {
    if ((await question(`Wipe ${n.name}? Its disk goes back to the image (unsaved changes are lost).`, [{ id: "wipe", label: "Wipe", danger: true }, { id: "keep", label: "Cancel" }])) === "wipe") send({ op: "wipe", node: n.id });
  }
  function startEdit() {
    if (!templates.length) lget(null, "/devices").then((d) => (templates = d)).catch(() => {});
    edit = true; tool = "rect"; device = unmapped[0] ? String(unmapped[0].id) : "new"; hover = null; }
  async function stopEdit() { if (await leave()) choose(selected); }

  // ---- drawing and editing (coordinates are % of the picture, so a diagram fits any screen size)
  function point(e) {
    const r = imageBox.getBoundingClientRect();
    return { x: Math.max(0, Math.min(100, ((e.clientX - r.left) * 100) / r.width)), y: Math.max(0, Math.min(100, ((e.clientY - r.top) * 100) / r.height)) };
  }
  const box = (a, b) => ({ x: Math.min(a.x, b.x), y: Math.min(a.y, b.y), w: Math.abs(b.x - a.x), h: Math.abs(b.y - a.y) });
  const clamp = (a) => ({ ...a, x: Math.max(0, Math.min(100 - a.w, a.x)), y: Math.max(0, Math.min(100 - a.h, a.y)) });
  function down(e) {
    if (!edit || e.button !== 0) return;
    const p = point(e), hit = e.target.closest("[data-area]"), handle = e.target.closest("[data-handle]");
    if (tool === "link") {
      draft = { points: [...(draft?.points || []), [p.x, p.y]], at: p };
      return;
    }
    if (tool === "select") {
      if (hit) {
        const i = Number(hit.dataset.area); sel = { kind: "area", i };
        drag = { mode: handle ? "resize" : "move", i, from: p, orig: { ...areas[i] } };
        imageBox.setPointerCapture(e.pointerId); e.preventDefault();
      } else if (!e.target.closest("[data-line]")) sel = null;
      return;
    }
    if (!device) { msg = { bad: true, text: "Pick the device this area stands for" }; return; }
    drag = { mode: "draw", from: p, to: p }; imageBox.setPointerCapture(e.pointerId); e.preventDefault();
  }
  function move(e) {
    if (draft && tool === "link") { draft = { ...draft, at: point(e) }; return; }
    if (!drag) return;
    const p = point(e), dx = p.x - drag.from.x, dy = p.y - drag.from.y;
    if (drag.mode === "draw") drag = { ...drag, to: p };
    else if (drag.mode === "move") areas[drag.i] = clamp({ ...drag.orig, x: drag.orig.x + dx, y: drag.orig.y + dy });
    else areas[drag.i] = { ...drag.orig, w: Math.max(1, Math.min(100 - drag.orig.x, drag.orig.w + dx)), h: Math.max(1, Math.min(100 - drag.orig.y, drag.orig.h + dy)) };
    if (drag.mode !== "draw") dirty = true;
  }
  function up(e) {
    if (!drag) return;
    if (drag.mode === "draw") {
      const r = box(drag.from, point(e));
      if (r.w >= 1 && r.h >= 1) {
        if (device === "new") {                                        // an area for a device that does not exist yet
          areas = [...areas, { ...r, node: 0, shape: tool === "ellipse" ? "ellipse" : "rect", label: "" }];
          pending = areas.length - 1; sel = { kind: "area", i: pending }; dirty = true; newName = ""; drag = null;
          if (!newTpl && templates[0]) newTpl = templates[0].template;
          return;
        }
        areas = [...areas, { ...r, node: Number(device), shape: tool === "ellipse" ? "ellipse" : "rect", label: "" }];
        sel = { kind: "area", i: areas.length - 1 }; dirty = true;
        const next = nodes.find((n) => n.id !== Number(device) && !areas.some((a) => a.node === n.id));   // place the next device
        device = next ? String(next.id) : "";
        if (!next) device = "new";
      }
    }
    drag = null;
  }
  async function finishLine() {
    if (!draft || draft.points.length < 2) { draft = null; return; }
    const pts = draft.points;
    const line = net ? { points: pts, net: Number(net) } : await run(() => realCable(pts));
    if (!line) return;
    lines = [...lines, line]; sel = { kind: "line", i: lines.length - 1 }; draft = null; dirty = true;
  }
  async function createDevice() {
    const a = areas[pending], tpl = templates.find((x) => x.template === newTpl);
    if (!a || !tpl) return;
    await run(async () => {
      const ev = await lpost(labPath, "/lab/op", { op: { op: "add_node", template: tpl.template, name: newName.trim() || undefined,
        left: Math.round((a.x + a.w / 2) * 12), top: Math.round((a.y + a.h / 2) * 8) } });   // keeps the canvas close to the picture
      const id = (ev?.op?.ids || ev?.ids || [])[0];
      if (!id) throw new Error("The device was not created");
      areas[pending] = { ...a, node: Number(id), label: "" }; pending = null; dirty = true;
    });
  }
  function cancelPending() { areas = areas.filter((_, j) => j !== pending); pending = null; sel = null; }
  const inside = (p, a) => p[0] >= a.x && p[0] <= a.x + a.w && p[1] >= a.y && p[1] <= a.y + a.h;
  const centre = (a) => [a.x + a.w / 2, a.y + a.h / 2];
  async function freePort(id) {
    const ports = await lget(labPath, `/lab/ifaces?node=${id}`);
    const used = new Set(Object.entries(nodeOf(id)?.interfaces || {}).filter(([, i]) => i.network_id).map(([k]) => String(k)));
    const free = Object.keys(ports || {}).map(Number).sort((x, y) => x - y).find((k) => !used.has(String(k)) && !held(made, id, k));   // never a port an unconfirmed cable may hold
    if (free === undefined) throw new Error(`${nodeOf(id)?.name} has no free port`);
    return free;
  }
  // both ends on device areas: connect the devices in the lab (F73: confirmed by the answer, never a blind retry)
  async function realCable(pts) {
    const A = areas.find((a) => a.node && inside(pts[0], a)), B = areas.find((a) => a.node && inside(pts[pts.length - 1], a));
    if (!A || !B || A.node === B.node) throw new Error("Start and end the cable on two devices, or pick a cable or switch");
    const points = [centre(A), ...pts.slice(1, -1), centre(B)];
    const r = await cable({ a: A.node, b: B.node, lab, made, used: new Set(lines.map((l) => l.net).filter(Boolean)), freePort,
                            post: (op) => lpost(labPath, "/lab/op", { op }) });
    if (r.op) act("recorded", r.op);                                // in the lab's Undo history, like a cable made on the canvas
    if (r.net) return { points, net: r.net };
    msg = { text: "The server has not confirmed the cable yet. If it was made, its line attaches here by itself." };
    return { points, pend: pairKey(A.node, B.node) };
  }
  function openMenu(e, kind, i) {
    e.preventDefault(); e.stopPropagation(); hover = null;
    if (edit) sel = { kind, i };
    menu = { x: Math.min(e.clientX, innerWidth - 230), y: Math.min(e.clientY, innerHeight - 330), kind, i };
  }
  function menuRun(fn) { fn(); menu = null; }          // closed after: what the action reads (n, a) is worked out from the menu
  function reorder(i, front) {
    const a = areas[i], rest = areas.filter((_, j) => j !== i);
    areas = front ? [...rest, a] : [a, ...rest]; sel = { kind: "area", i: front ? areas.length - 1 : 0 }; dirty = true;
  }
  async function showOnCanvas(n) { if (await leave()) { onClose(); act("info", n); } }   // selects it on the canvas and opens its inspector
  function removeSelected() {
    if (!sel) return;
    if (sel.kind === "area") areas = areas.filter((_, j) => j !== sel.i);
    else { if (lines[sel.i]?.pend) forget(made, lines[sel.i].pend); lines = lines.filter((_, j) => j !== sel.i); }
    sel = null; dirty = true;
  }
  const pos = (r) => `left:${r.x}%;top:${r.y}%;width:${r.w}%;height:${r.h}%`;
  const path = (pts) => pts.map((p) => p.join(",")).join(" ");

  // ---- viewing
  function showCard(i) { clearTimeout(hideTimer); if (!edit) hover = i; }
  function hideCard() { clearTimeout(hideTimer); hideTimer = setTimeout(() => (hover = null), 180); }
  async function openConsole(n) { if (await leave()) { act("console", n); onClose(); } }   // never past unsaved changes (F72)
  const power = (n, op) => send({ op, node: n.id });
  function fullscreen() { if (document.fullscreenElement) document.exitFullscreen(); else stage?.requestFullscreen?.(); }
</script>

<div class="tm" class:none={!maps.length} ondragover={(e) => { if (canEdit) { e.preventDefault(); dropping = true; } }} ondragleave={() => (dropping = false)} ondrop={onDrop} role="presentation">
  <aside hidden={!maps.length}>
    <div class="maps">
      {#each maps as m (m.id)}
        <button class="map" class:on={m.id === selected} onclick={() => select(m.id)}>
          <img src={lurl(labPath, `/topomaps/image?id=${encodeURIComponent(m.id)}`)} alt="" loading="lazy" />
          <span><b>{m.name}</b><small>{plural((m.areas || []).length, "device")} · {plural((m.links || []).length, "cable")}</small></span>
        </button>
      {/each}
    </div>
    {#if canEdit}<button class="ds-btn" disabled={busy || edit} onclick={() => fileInput.click()}>Upload a diagram</button>{/if}
  </aside>
  {#if canEdit}<input bind:this={fileInput} type="file" accept="image/png,image/jpeg" hidden onchange={(e) => { upload(e.currentTarget.files?.[0]); e.currentTarget.value = ""; }} />{/if}

  <section bind:this={stage}>
    {#if msg}<Message tone={msg.bad ? "bad" : "info"}>{msg.text}</Message>{/if}
    {#if kept && !edit}
      <Message tone="warn" data-kept>Unsaved changes to “{maps.find((m) => m.id === kept.id)?.name || kept.name}” from {new Date(kept.at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })} were kept.
        <span class="keptbtn"><button class="ds-btn s" onclick={dropKept}>Discard</button> <button class="ds-btn s primary" onclick={takeKept}>Restore</button></span></Message>
    {/if}
    {#if current}
      <header>
        {#if edit}
          <input class="title ds-input" maxlength="120" aria-label="Diagram name" readonly={saving} bind:value={name} oninput={() => (dirty = true)} />
          <div class="ds-seg tools" role="radiogroup" aria-label="Drawing tool" inert={saving}>
            <button role="radio" aria-checked={tool === "select"} title="Select, move, resize" onclick={() => { tool = "select"; draft = null; }}><PointerIcon size={16} /></button>
            <button role="radio" aria-checked={tool === "rect"} title="Box" onclick={() => { tool = "rect"; draft = null; }}><BoxIcon size={16} /></button>
            <button role="radio" aria-checked={tool === "ellipse"} title="Ellipse" onclick={() => { tool = "ellipse"; draft = null; }}><CircleIcon size={16} /></button>
            <button role="radio" aria-checked={tool === "link"} title="Cable" onclick={() => { tool = "link"; sel = null; }}><LineIcon size={16} /></button>
          </div>
          <span class="grow"></span>
          <button class="ds-btn" onclick={stopEdit}>Cancel</button>
          <button class="ds-btn primary" disabled={busy || saving || !name.trim() || pending != null || waiting} title={waiting ? "A cable is still waiting for the server" : undefined} onclick={save} data-saving={saving || undefined}>{saving ? "Saving" : "Save"}</button>
        {:else}
          <h3>{current.name}</h3>
          <span class="cover">{areas.length} of {plural(nodes.length, "device")} · {plural(lines.length, "cable")}</span>
          <span class="grow"></span>
          <button class="icon" class:on={showLabels} title="Names" aria-pressed={showLabels} onclick={() => (showLabels = !showLabels)}><LabelIcon size={16} /></button>
          <button class="icon" class:on={zoom === "full"} title={zoom === "fit" ? "Actual size" : "Fit"} onclick={() => (zoom = zoom === "fit" ? "full" : "fit")}>{#if zoom === "fit"}<ZoomInIcon size={16} />{:else}<ZoomOutIcon size={16} />{/if}</button>
          <button class="icon" title="Full screen" onclick={fullscreen}><FullIcon size={16} /></button>
          {#if canEdit}<button class="ds-btn" onclick={startEdit}><EditIcon size={16} />Edit</button><button class="icon bad" title="Delete diagram" onclick={removeMap}><TrashIcon size={16} /></button>{/if}
        {/if}
      </header>

      {#if edit}
        <div class="bar" inert={saving}>
          {#if pending != null && areas[pending]}
            <span class="lbl">New device</span>
            <div class="tpls">
              {#each templates as d (d.template)}
                <button class="tpl" class:on={newTpl === d.template} title={d.name} onclick={() => (newTpl = d.template)}><DeviceIcon name={d.icon || d.template} size={28} /><span>{d.name}</span></button>
              {/each}
            </div>
            <input class="label ds-input" maxlength="40" placeholder="Name" aria-label="Device name" bind:value={newName} />
            <button class="ds-btn primary" disabled={busy || !newTpl} onclick={createDevice}>Create</button>
            <button class="ds-btn" onclick={cancelPending}>Cancel</button>
          {:else if tool === "rect" || tool === "ellipse"}
            <span class="lbl">Device</span>
            <div class="chips">
              {#each unmapped as n (n.id)}<button class="chip" class:on={device === String(n.id)} onclick={() => (device = String(n.id))}>{n.name}</button>{/each}
              <button class="chip new" class:on={device === "new"} onclick={() => (device = "new")}>New device</button>
            </div>
          {:else if tool === "link"}
            <span class="lbl">Cable or switch</span>
            <select class="ds-select" bind:value={net} aria-label="Cable or switch"><option value="">New cable between two devices</option>{#each nets as n}<option value={String(n.id)}>{n.name}</option>{/each}</select>
            <span class="lbl">{draft ? plural(draft.points.length, "point") : "Click to add points"}</span>
            <button class="ds-btn" disabled={!draft || draft.points.length < 2} onclick={finishLine}>Finish cable</button>
            {#if draft}<button class="ds-btn" onclick={() => (draft = null)}>Discard</button>{/if}
          {:else if sel?.kind === "area" && areas[sel.i]}
            {@const a = areas[sel.i]}
            <span class="lbl">Device</span>
            <select class="ds-select" aria-label="Device" value={String(a.node)} onchange={(e) => { areas[sel.i] = { ...a, node: Number(e.currentTarget.value) }; dirty = true; }}>{#each nodes as n}<option value={String(n.id)}>{n.name}</option>{/each}</select>
            <div class="ds-seg" role="radiogroup" aria-label="Shape"><button role="radio" aria-checked={a.shape === "rect"} title="Box" onclick={() => { areas[sel.i] = { ...a, shape: "rect" }; dirty = true; }}><BoxIcon size={16} /></button>
              <button role="radio" aria-checked={a.shape === "ellipse"} title="Ellipse" onclick={() => { areas[sel.i] = { ...a, shape: "ellipse" }; dirty = true; }}><CircleIcon size={16} /></button></div>
            <input class="label ds-input" maxlength="40" placeholder="Label" aria-label="Label" value={a.label} oninput={(e) => { areas[sel.i] = { ...a, label: e.currentTarget.value }; dirty = true; }} />
            <button class="icon bad" title="Remove area" onclick={askRemove}><TrashIcon size={16} /></button>
          {:else if sel?.kind === "line" && lines[sel.i]}
            {@const l = lines[sel.i]}
            <span class="lbl">Cable or switch</span>
            {#if l.net}<select class="ds-select" aria-label="Cable or switch" value={String(l.net)} onchange={(e) => { lines[sel.i] = { ...l, net: Number(e.currentTarget.value) }; dirty = true; }}>{#each nets as n}<option value={String(n.id)}>{n.name}</option>{/each}</select>
            {:else}<span class="lbl">Waiting for the server to confirm this cable</span>{/if}
            <button class="icon bad" title="Remove cable" onclick={askRemove}><TrashIcon size={16} /></button>
          {:else}
            <span class="lbl">{plural(areas.length, "area")} · {plural(lines.length, "cable")} · {unmapped.length} not placed</span>
          {/if}
        </div>
      {/if}

      <div class="scroll" class:full={zoom === "full"} inert={saving}>
        <div class="pic" class:editing={edit} class:linking={edit && tool === "link"} class:drawing={edit && (tool === "rect" || tool === "ellipse")}
             bind:this={imageBox} role="presentation" onpointerdown={down} onpointermove={move} onpointerup={up}
             onpointercancel={() => (drag = null)} ondblclick={() => tool === "link" && finishLine()} onpointerleave={hideCard}>
          <img src={lurl(labPath, `/topomaps/image?id=${encodeURIComponent(current.id)}`)} alt={current.name} draggable="false" />
          <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
            {#each lines as l, i}
              {@const p = l.net ? pps(l.net) : 0}
              <polyline role="none" data-line={i} class="cable" class:up={l.net && netUp(l.net)} class:busy={p > 0} class:wait={!l.net} class:sel={sel?.kind === "line" && sel.i === i}
                        points={path(l.points)} style={p > 0 ? `animation-duration:${flow(p)}s` : ""}
                        onpointerdown={(e) => { if (edit && tool === "select") { e.stopPropagation(); sel = { kind: "line", i }; } }}
                        oncontextmenu={(e) => edit && openMenu(e, "line", i)}>
                <title>{!l.net ? "waiting for the server" : `${netName(l.net)} · ${netUp(l.net) ? `${Math.round(p)} packets/s` : "down"}`}</title>
              </polyline>
            {/each}
            {#if draft}<polyline class="draftline" points={path([...draft.points, [draft.at.x, draft.at.y]])} />{/if}
          </svg>
          {#each areas as a, i}
            {@const n = nodeOf(a.node)}
            {@const st = nodeState(a.node)}
            <button class="area {a.shape} {st}" class:sel={edit && sel?.kind === "area" && sel.i === i} class:missing={!n} style={pos(a)} data-area={i}
                    aria-label={`${n?.name || "missing device"}, ${st}`}
                    onpointerenter={() => showCard(i)} onpointerleave={hideCard} oncontextmenu={(e) => openMenu(e, "area", i)}
                    onclick={(e) => { e.stopPropagation(); if (!edit && n) openConsole(n); }}>
              {#if showLabels || edit}<span class="tag"><i></i>{a.label || n?.name || "missing device"}</span>{/if}
              {#if edit && sel?.kind === "area" && sel.i === i}<span class="handle" data-handle></span>{/if}
            </button>
          {/each}
          {#if drag?.mode === "draw"}<div class="ghostbox {tool}" style={pos(box(drag.from, drag.to))}></div>{/if}
          {#if hover != null && !edit && areas[hover] && nodeOf(areas[hover].node)}
            {@const a = areas[hover]}
            {@const n = nodeOf(a.node)}
            {@const r = runtime[a.node]}
            <div class="card" style={`left:${Math.min(a.x + a.w, 78)}%;top:${a.y}%`} role="presentation" onpointerenter={() => showCard(hover)} onpointerleave={hideCard}>
              <div class="ch"><b>{n.name}</b><span class="ds-chip" class:ok={nodeState(a.node) === "running"}>{nodeState(a.node) === "running" ? "Running" : nodeState(a.node) === "stopped" ? "Stopped" : "Unknown"}</span></div>
              <div class="stats"><span>CPU<b>{r?.cpu_pct != null ? `${Math.round(r.cpu_pct)} %` : "–"}</b></span><span>RAM<b>{r?.mem_mb != null ? `${Math.round(r.mem_mb)} MB` : "–"}</b></span><span>Up<b>{fmt(r?.uptime_s)}</b></span></div>
              <div class="acts">
                <button class="ds-btn s primary" onclick={() => openConsole(n)}><ConsoleIcon size={16} />Console</button>
                {#if nodeState(a.node) === "running"}<button class="ds-btn s" onclick={() => power(n, "stop")}><StopIcon size={16} />Stop</button>
                {:else}<button class="ds-btn s" onclick={() => power(n, "start")}><PlayIcon size={16} />Start</button>{/if}
              </div>
            </div>
          {/if}
        </div>
      </div>
    {:else if !asked || !role}{#if !msg}<Wait rows={3} />{/if}<!-- "none yet" is said once it is known -->
    {:else}
      <!-- D10 stage 1: the first screen says what the tool does, in one line, with one action -->
      <div class="first" class:hot={dropping} data-topo-empty>
        {#if canEdit}
          <p>Upload the diagram of your network, mark its devices, and it becomes a live view of this lab.</p>
          <button class="ds-btn primary" data-focus onclick={() => fileInput?.click()}>Upload a diagram</button>
          <small>PNG or JPEG. You can drop or paste it here too.</small>
        {:else}
          <p>No diagram of this lab yet. Someone who may edit the lab can upload one.</p>
        {/if}
      </div>
    {/if}
    {#if dropping && current}<div class="dropcover">Drop to add a diagram</div>{/if}
    {#if menu}
      {@const a = menu.kind === "area" ? areas[menu.i] : null}
      {@const n = a ? nodeOf(a.node) : null}
      {@const st = a ? nodeState(a.node) : null}
      <div class="ctx" style={`left:${menu.x}px;top:${menu.y}px`} use:outside={() => (menu = null)} role="menu">
        {#if n}
          <div class="ctxh"><b>{n.name}</b><span class="ds-chip" class:ok={st === "running"}>{st === "running" ? "Running" : st === "stopped" ? "Stopped" : "Unknown"}</span></div>
          <button onclick={() => menuRun(() => openConsole(n))}><ConsoleIcon size={16} />Console</button>
          {#if st === "running"}
            <button onclick={() => menuRun(() => power(n, "stop"))}><StopIcon size={16} />Stop</button>
            <button onclick={() => menuRun(() => send({ op: "reload", node: n.id }))}><ReloadIcon size={16} />Reload</button>
          {:else}<button onclick={() => menuRun(() => power(n, "start"))}><PlayIcon size={16} />Start</button>{/if}
          <button onclick={() => menuRun(() => askWipe(n))}><WipeIcon size={16} />Wipe</button>
          <button onclick={() => menuRun(() => showOnCanvas(n))}><FindIcon size={16} />Show on canvas</button>
        {/if}
        {#if edit && a}
          <hr />
          <button onclick={() => menuRun(() => { areas[menu.i] = { ...a, shape: a.shape === "ellipse" ? "rect" : "ellipse" }; dirty = true; })}>
            {#if a.shape === "ellipse"}<BoxIcon size={16} />Make it a box{:else}<CircleIcon size={16} />Make it an ellipse{/if}</button>
          <button onclick={() => { const i = menu.i; menuRun(() => reorder(i, true)); }}><FrontIcon size={16} />Bring to front</button>
          <button onclick={() => { const i = menu.i; menuRun(() => reorder(i, false)); }}><BackIcon size={16} />Send to back</button>
          <button class="bad" onclick={() => menuRun(askRemove)}><TrashIcon size={16} />Remove area</button>
        {:else if edit && menu.kind === "line"}
          <div class="ctxh"><b>{lines[menu.i]?.net ? netName(lines[menu.i].net) : "Cable"}</b></div>
          <button class="bad" onclick={() => menuRun(askRemove)}><TrashIcon size={16} />Remove cable</button>
        {/if}
      </div>
    {/if}
    {#if ask}
      <!-- the question about unsaved work or a removal, inside the popup; Escape and a click beside it keep editing -->
      <div class="askwrap" role="presentation" onpointerdown={(e) => { if (e.target === e.currentTarget) ask.done(ask.choices.at(-1).id); }}>
        <div class="ask" role="alertdialog" aria-modal="true" aria-labelledby="topo-ask" data-ask>
          <p id="topo-ask">{ask.text}</p>
          <div class="ab">
            {#each [...ask.choices].reverse() as c, i (c.id)}
              <button class="ds-btn {c.primary ? 'primary' : c.danger ? 'danger' : ''}" data-choice={c.id} data-first={c.primary || (i === 0 && !ask.choices.some((x) => x.primary)) ? true : undefined} onclick={() => ask.done(c.id)}>{c.label}</button>
            {/each}
          </div>
        </div>
      </div>
    {/if}
  </section>
</div>

<style>
  .tm { display: grid; grid-template-columns: 232px minmax(0, 1fr); height: 100%; min-height: 0; color: var(--text); position: relative; }
  aside { background: var(--panel-2); border-right: 1px solid var(--border); padding: var(--sp-3); overflow: auto; display: flex; flex-direction: column; gap: var(--sp-2); }
  .maps { display: flex; flex-direction: column; gap: var(--sp-2); }
  .map { display: flex; flex-direction: column; gap: var(--sp-1); padding: var(--sp-1); border: 1px solid var(--border); border-radius: var(--r-box); background: var(--panel); color: var(--text); cursor: pointer; text-align: left; font: inherit; }
  .map img { width: 100%; height: 92px; object-fit: cover; border-radius: var(--r-ctl); background: var(--panel-2); }
  .map span { padding: 0 var(--sp-1) var(--sp-1); }
  .map b { display: block; font-size: var(--fs-sm); overflow-wrap: anywhere; } .map small { color: var(--muted); font-size: var(--fs-xs); }
  .map:hover { border-color: var(--border-strong); } .map.on { border-color: var(--accent); box-shadow: 0 0 0 1px var(--accent); }
  section { min-width: 0; overflow: auto; padding: var(--sp-3) var(--sp-4); display: flex; flex-direction: column; gap: var(--sp-2); background: var(--panel); position: relative; }
  section:fullscreen { padding: var(--sp-4); }
  header, .bar { display: flex; align-items: center; gap: var(--sp-2); flex-wrap: wrap; }
  header h3 { margin: 0; font: var(--fw-display) var(--fs-lg) var(--font-display); } .cover { color: var(--muted); font-size: var(--fs-sm); } .grow { flex: 1; }
  .bar { padding: var(--sp-2) var(--sp-3); border-radius: var(--r-box); background: var(--panel-2); border: 1px solid var(--border); min-height: 44px; }
  .lbl { color: var(--muted); font-size: var(--fs-sm); }
  button { font: inherit; cursor: pointer; } button:disabled { opacity: .5; cursor: not-allowed; }
  .icon { display: grid; place-items: center; width: var(--ctl-h); height: var(--ctl-h); border-radius: var(--r-ctl); border: 1px solid var(--border); background: var(--panel); color: var(--muted); }
  .icon:hover { border-color: var(--border-strong); color: var(--text); } .icon.on { color: var(--text); background: var(--accent-soft); border-color: var(--accent); }
  .icon.bad { color: var(--bad-text); }
  .ds-seg button { display: grid; place-items: center; width: 32px; padding: 0; }
  .title { font-weight: var(--fw-strong); min-width: 200px; } .label { width: 140px; }
  .chips { display: flex; gap: var(--sp-1); flex-wrap: wrap; }
  .chip { height: var(--ctl-h-s); padding: 0 var(--sp-3); border-radius: var(--r-pill); border: 1px solid var(--border); background: var(--panel); color: var(--text); font-size: var(--fs-sm); }
  .chip:hover { border-color: var(--border-strong); }
  .chip.on { background: var(--accent); color: var(--on-accent); border-color: var(--accent); }
  .chip.new { border-style: dashed; }
  .tpls { display: flex; gap: var(--sp-1); flex-wrap: wrap; max-width: 100%; }
  .tpl { display: flex; align-items: center; gap: var(--sp-1); height: var(--ctl-h); padding: 0 var(--sp-2) 0 var(--sp-1); border-radius: var(--r-ctl); border: 1px solid var(--border); background: var(--panel); color: var(--text); font-size: var(--fs-xs); }
  .tpl.on { border-color: var(--accent); box-shadow: 0 0 0 1px var(--accent); }
  .keptbtn { display: inline-flex; gap: var(--sp-1); margin-inline-start: var(--sp-2); vertical-align: middle; }
  .scroll { flex: 1; min-height: 0; overflow: auto; display: grid; place-items: start center; border-radius: var(--r-box); background: var(--canvas); border: 1px solid var(--border); padding: var(--sp-3); }
  .pic { position: relative; display: inline-block; touch-action: none; user-select: none; border-radius: var(--r-ctl); box-shadow: var(--shadow-1); }
  .pic img { display: block; max-width: 100%; max-height: 62vh; border-radius: var(--r-ctl); }
  section:fullscreen .pic img { max-height: calc(100vh - 140px); }
  .scroll.full .pic img { max-width: none; max-height: none; }
  .pic.drawing, .pic.linking { cursor: crosshair; }
  svg { position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; overflow: visible; }
  .cable { fill: none; stroke: var(--muted); stroke-width: 3; vector-effect: non-scaling-stroke; stroke-dasharray: 6 6; opacity: .75; stroke-linecap: round; stroke-linejoin: round; pointer-events: stroke; }
  .cable.up { stroke: var(--link); stroke-dasharray: none; opacity: 1; }
  .cable.up.busy { stroke-dasharray: 10 8; animation: flow linear infinite; }
  .cable.wait { stroke: var(--warn); stroke-dasharray: 2 6; }
  .cable.sel { stroke: var(--accent); stroke-width: 5; }
  .editing .cable { cursor: pointer; }
  @keyframes flow { to { stroke-dashoffset: -36; } }
  @media (prefers-reduced-motion: reduce) { .cable.up.busy { animation: none; stroke-dasharray: none; } }
  .draftline { fill: none; stroke: var(--accent); stroke-width: 3; vector-effect: non-scaling-stroke; stroke-dasharray: 4 4; }
  /* state reads from the border (solid green running, dashed stopped, red missing), not from a glow (F58) */
  .area { position: absolute; box-sizing: border-box; padding: 0; border: 2px solid var(--muted); background: color-mix(in srgb, var(--muted) 8%, transparent);
          border-radius: var(--r-ctl); cursor: pointer; transition: background var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease); }
  .area.ellipse { border-radius: 50%; }
  .area.running { border-color: var(--ok); background: color-mix(in srgb, var(--ok) 10%, transparent); }
  .area.stopped { border-style: dashed; }
  .area.missing { border-color: var(--bad); }
  .area:hover { background: color-mix(in srgb, var(--accent) 12%, transparent); border-color: var(--accent); }
  .editing .area { cursor: move; } .area.sel { border-color: var(--accent); box-shadow: 0 0 0 2px var(--accent-soft); }
  .tag { position: absolute; left: 50%; top: 100%; transform: translate(-50%, var(--sp-1)); white-space: nowrap; display: inline-flex; align-items: center; gap: var(--sp-1);
         padding: 2px var(--sp-2); border-radius: var(--r-pill); background: var(--panel); border: 1px solid var(--border); color: var(--text); font: var(--fw-strong) var(--fs-xs) var(--font-ui); pointer-events: none; box-shadow: var(--shadow-1); }
  .tag i { width: 7px; height: 7px; border-radius: 50%; background: var(--faint); } .running .tag i { background: var(--ok); }
  .handle { position: absolute; right: -6px; bottom: -6px; width: 12px; height: 12px; border-radius: calc(var(--r-ctl) / 2); background: var(--accent); border: 2px solid var(--panel); cursor: nwse-resize; }
  .ghostbox { position: absolute; border: 2px dashed var(--accent); background: var(--accent-soft); border-radius: var(--r-ctl); pointer-events: none; } .ghostbox.ellipse { border-radius: 50%; }
  .card { animation: twinax-fade var(--t-fast) var(--ease-out); position: absolute; z-index: 3; transform: translateX(var(--sp-2)); min-width: 220px; padding: var(--sp-3); border-radius: var(--r-box); background: var(--panel); border: 1px solid var(--border);
          box-shadow: var(--shadow-2); display: flex; flex-direction: column; gap: var(--sp-2); text-align: left; }
  .ch { display: flex; align-items: center; gap: var(--sp-2); } .ch b { flex: 1; font-size: var(--fs-md); }
  .stats { display: grid; grid-template-columns: repeat(3, 1fr); gap: var(--sp-1); } .stats span { display: flex; flex-direction: column; font-size: var(--fs-xs); color: var(--muted); }
  .stats b { font-size: var(--fs-sm); color: var(--text); font-variant-numeric: tabular-nums; }
  .acts { display: flex; gap: var(--sp-1); }
  .first { display: flex; flex-direction: column; align-items: flex-start; gap: var(--sp-3); }
  .first p { margin: 0; max-width: 60ch; line-height: 1.5; }
  .first small { color: var(--muted); font-size: var(--fs-sm); }
  .first.hot { outline: 2px dashed var(--accent); outline-offset: var(--sp-3); }
  .tm.none { display: block; height: auto; } aside[hidden] { display: none; } .none section { padding: var(--sp-5); }
  .ctx { animation: twinax-fade var(--t-fast) var(--ease-out); position: fixed; z-index: 50; min-width: 210px; padding: var(--sp-1); border-radius: var(--r-box); background: var(--panel); border: 1px solid var(--border);
         box-shadow: var(--shadow-1); display: flex; flex-direction: column; }
  .ctx button { display: flex; align-items: center; gap: var(--sp-2); padding: var(--sp-2) var(--sp-3); border: 0; border-radius: var(--r-ctl); background: none; color: var(--text); text-align: left; font-size: var(--fs-sm); }
  .ctx button:hover { background: var(--panel-2); } .ctx button.bad { color: var(--bad-text); }
  .ctx hr { border: 0; border-top: 1px solid var(--border); margin: var(--sp-1) 2px; }
  .ctxh { display: flex; align-items: center; gap: var(--sp-2); padding: var(--sp-1) var(--sp-3) var(--sp-2); } .ctxh b { flex: 1; }
  .dropcover { position: absolute; inset: 0; display: grid; place-items: center; background: color-mix(in srgb, var(--accent) 12%, transparent); border: 2px dashed var(--accent);
               border-radius: var(--r-box); font-weight: var(--fw-strong); color: var(--text); pointer-events: none; }
  .askwrap { position: absolute; inset: 0; z-index: 60; display: grid; place-items: start center; padding-top: 12vh; background: color-mix(in srgb, var(--bg) 55%, transparent); }
  .ask { width: min(420px, calc(100% - 2 * var(--sp-4))); padding: var(--sp-5); border-radius: var(--r-box); background: var(--panel); border: 1px solid var(--border); box-shadow: var(--shadow-2); }
  .ask p { margin: 0 0 var(--sp-4); font-size: var(--fs-md); line-height: 1.45; }
  .ab { display: flex; justify-content: flex-end; gap: var(--sp-2); }
  @media (max-width: 700px) { .tm { grid-template-columns: 1fr; } aside { border-right: 0; border-bottom: 1px solid var(--border); } .maps { flex-direction: row; overflow: auto; } .map { min-width: 160px; } }
</style>
