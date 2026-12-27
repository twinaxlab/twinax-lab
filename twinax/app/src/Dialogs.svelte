<script>
  // Every twinax dialog. One open at a time: { kind, args }. Small screens are native; large existing panel views are
  // framed from the panel (frame=twinax) so no feature is lost.
  import { CABLE } from "./lib/sizes.js";
  import Message from "./ds/Message.svelte";
  import { get, post, put, del, TRASH, request, NO_CONFIG } from "./lib/api.js";
  import { linkPath, directions, profilePorts, roundTripMs, formFor, changedFields, FIELDS } from "./lib/linkverbs.js";
  import { iconSets, iconLabel, GET_WORDS } from "./lib/catalog.js";
  import { installed } from "./lib/palette.js";
  import { day0Path, day0Badge, day0How, canReset, resetWords, bytes, overLimit, limitWords } from "./lib/day0.js";
  import { iconName } from "./lib/devicons.js";
  import DeviceIcon from "./DeviceIcon.svelte";
  import Field from "./ds/Field.svelte";
  import { writeItem, storedType, shapeGeom, ABOVE, FONTS, DASHES } from "./lib/texts.js";
  import { confirmParts, count, titled, sentence } from "./lib/format.js";
  import { LICENCES_URL, VENDOR_NOTE } from "./lib/about.js";
  import Segmented from "./ds/Segmented.svelte";
  import Switch from "./ds/Switch.svelte";
  import OpenLab from "./OpenLab.svelte";
  import { ALL, folderName } from "./lib/homedata.js";
  import { lget, peek, when } from "./panels/kit.js";
  import Dialog from "./ds/Dialog.svelte";
  import Confirm from "./ds/Confirm.svelte";
  import { untrack, setContext } from "svelte";
  import Empty from "./ds/Empty.svelte";
  import Wait from "./ds/Wait.svelte";
  import { i_search as Search } from "./lib/lucide.js";
  import Tabs from "./ds/Tabs.svelte";
  import Chip from "./ds/Chip.svelte";
  import Meter from "./ds/Meter.svelte";
  import PConfigs from "./panels/Configs.svelte";
  import PGit from "./panels/Git.svelte";
  import PTiming from "./panels/Timing.svelte";
  import PWorkbook from "./panels/Workbook.svelte";
  import PAutomation from "./panels/Automation.svelte";
  import PWeb from "./panels/Web.svelte";
  import PStatus from "./panels/Status.svelte";
  import { bendable } from "./lib/geometry.js";
  import MissingImages from "./MissingImages.svelte";
  import L6eSaveImage from "./L6eSaveImage.svelte";
  import L6eDiskFiles from "./L6eDiskFiles.svelte";
  import L6fPictures from "./L6fPictures.svelte";
  import L6fLabDetails from "./L6fLabDetails.svelte";
  import NatCloud from "./admin/NatCloud.svelte";
  import PTopoMaps from "./panels/TopoMaps.svelte";

  // the toolbar's lab buttons: one popup each, related panel views as icon tabs inside
  const PANELS = {
    configs: { title: "Configs", tabs: [["Config sets", "configsets"], ["Day-0 files", "day0"], ["Push to a device", "push"]] },
    reset: { title: "Reset lab", tabs: [["Reset lab", "reset"]] },
    history: { title: "History", tabs: [["Save points", "@savepoints"], ["Git history", "history"]] },
    schedule: { title: "Groups, schedule and timer", tabs: [["Groups", "groups"], ["Schedule", "schedule"], ["Timer", "timer"]] },
    checks: { title: "Workbook", tabs: [["Tasks", "workbook"], ["Checks", "checks"], ["Experiments", "experiments"]] },
    automation: { title: "Automation", tabs: [["Lab file", "labfile"], ["Inventory", "inventory"], ["Command line", "cli"], ["API tokens", "tokens"]] },
    web: { title: "Web access", tabs: [["Device web pages", "webpages"], ["Browser inside the lab", "browser"]] },   // D9: ids unchanged
    status: { title: "Server status", tabs: [["Server", "host"], ["Running devices", "nodes"]] },
    topomaps: { title: "Logical topology", tabs: [["Logical topology", "topomaps"]] },
  };
  // One popup (decision D-F48): a title and a close button, one of three widths anchored at the top; working popups keep
  // one height while they load (tall) and lay out their own padding (flush).
  const SIZE = { confirm: "s", prompt: "s", cloud: "s", shape: "s", savepoint: "s", linkstyle: "s", movelink: "s", about: "s", natcloud: "s", guide: "s",
                 openlab: "m", newlab: "s", quality: "m", capture: "s", snapshots: "m", savepoints: "m", missingimages: "m", saveimage: "m", diskfiles: "l",
                 config: "l", icon: "l", pictures: "xl", labdetails: "l" };
  const TALL = new Set(["icon", "config", "pictures", "diskfiles", "openlab"]);
  const FLUSH = new Set(["icon", "config", "pictures", "panel"] );
  const FOOTED = ["confirm", "prompt", "newlab", "quality", "capture", "config", "linkstyle", "cloud", "shape", "savepoint", "getimage"];
  let version = $state(peek(null, "/status")?.twinax || "");      // the running version, said in About
  let noMaps = $state(false);                // the Logical topology popup is small until there is a diagram to show (row 40)
  // a panel popup is as wide as the tab it shows holds (row 19): a short form small, a list medium, a wide table large
  const VIEW_SIZE = { configsets: "m", day0: "m", push: "l", reset: "s", "@savepoints": "m", history: "l", groups: "m", schedule: "m", timer: "s", workbook: "m", checks: "m", experiments: "m",
                      labfile: "m", inventory: "l", cli: "l", tokens: "m", webpages: "m", browser: "s", host: "l", nodes: "l" };
  // while the tab holds only an empty-state line (ds/Empty tells), the popup is small; the list that fills it brings the width
  let empties = $state(0);
  setContext("popup-empty", (d) => (empties += d));
  const SHRINKS = new Set(["push", "history", "@savepoints", "groups", "schedule", "workbook", "checks", "experiments", "inventory", "tokens", "webpages", "nodes"]);
  const sizeOf = (k, x) => {
    if (k === "savepoints") return empties > 0 ? "xs" : "m";
    if (k !== "panel") return SIZE[k] || "m";
    if (x.group === "topomaps") return noMaps ? "m" : "xl";
    const view = PANELS[x.group]?.tabs[ptab]?.[1];
    return empties > 0 && SHRINKS.has(view) ? "xs" : VIEW_SIZE[view] || "m";
  };
  const titleOf = (k, x) => x.title || { confirm: confirmParts(x.text, x.ok).title, openlab: x.recent ? "Recent labs" : "Open lab", newlab: "New lab",
    quality: x.many ? `Cable quality: ${count(x.many.length, "cable")}` : `Cable quality: ${x.label}`, capture: x.links?.length > 1 ? `Capture ${count(x.links.length, "cable")}` : "Start a capture", icon: x.node?.name ? `Symbol of ${x.node.name}` : "Symbol", config: titled("Startup config", x.node),
    missingimages: "Missing images", movelink: "Move to another switch", linkstyle: "Cable style", cloud: "Cloud",
    shape: x.item ? { text: x.id == null ? "New text" : "Text", rect: "Box", ellipse: "Ellipse", line: "Line" }[x.item.kind] : "Draw a shape", getimage: `Get ${x.tile?.label || "its image"}`, about: "About twinax lab", natcloud: "NAT cloud", guide: "Quick guide", pictures: "Pictures", labdetails: "Lab details", snapshots: titled("Snapshots", x.node),
    saveimage: titled("Save as image", x.node), diskfiles: titled("Disk files", x.node),
    savepoint: "Take a save point", savepoints: "Save points", panel: PANELS[x.group]?.title }[k] || "";
  // a popup's content may hold unsaved work: it registers a guard (the logical-topology editor, F72), asked before closing
  let guard = $state(null);
  const setGuard = (fn) => (guard = fn);
  // a part that has its own buttons (Lab details, Missing images, Save as image) hands them to the popup's foot (row 41)
  let partFoot = $state.raw(null);
  const setFoot = (snippet) => (partFoot = snippet);
  // a question's answer may wait for the line to come back: its popup can be closed meanwhile, a refusal is then a notice (V-34)
  const answers = $derived(kind === "confirm" || kind === "prompt");
  // an embedded confirmation (askBox) is the innermost layer: Escape, an outside click or the close button cancel it only
  const mayLeave = () => { if (pask) { const n = pask.no; pask = null; n?.(); return false; } return busy && !answers ? false : guard ? guard() : kind === "config" ? configTyped() : newLabTyped(); };
  // a typed startup config asks before it goes too (final audit C-11: fifty lines went with a stray click)
  const configTyped = () => (!configReady || !(d0 ? d0.files.some((f) => f.editable && d0text[f.name] !== f.text) : v !== configWas) ? true
    : new Promise((done) => pconfirm("Discard the changes to this startup config?", () => done(true), () => done(false), { ok: "Discard", danger: true })));
  // a New lab with something typed asks before it goes, as Lab details does (Duet C:24)
  const newLabTyped = () => (kind !== "newlab" || !(form.name || form.description) ? true
    : new Promise((done) => pconfirm("Discard the new lab?", () => done(true), () => done(false), { ok: "Discard", danger: true })));
  let ptab = $state(0);
  let pask = $state(null);
  const pconfirm = (text, fn, no, opts = {}) => (pask = { text, fn, no, ...opts });   // opts: { ok, danger } (review 2)
  let iq = $state("");
  let iset = $state("twinax-affinity-square-blue");

  let { dialog, lab, live = {}, labPath, me, role = "admin", canEdit = true, models = null, loadModels = () => {}, theme = "light", devices = [], layout, presets = [],
        send = () => {}, sendWait = () => Promise.resolve(), act = () => {}, setLayout = () => {}, onClose = () => {} } = $props();

  const kind = $derived(dialog?.kind);
  const a = $derived(dialog?.args || {});
  // a device's popup watches the lab: deleted meanwhile (by another person, another window), it says so and can save nothing (row 33)
  const about = $derived(a.about || a.node || null);
  const gone = $derived(!!(about && lab?.nodes && !lab.nodes[String(about.id)]));
  let busy = $state(false);
  let err = $state("");
  let v = $state("");                        // the prompt's value
  let form = $state({});
  let data = $state(null);

  // one-time loading per dialog
  $effect(() => {
    const k = kind;
    clearInterval(jobTimer); jobTimer = null;
    if (k === "getimage") { job = null; jobFor(a.tile.id).then((j) => (job = j), (e) => (err = e.message)); }
    pask = null;                              // a question raised for the last popup (Escape while it saved) is not the next one's
    err = ""; data = null; busy = false;      // no guard reset here: a child registers its guard before this runs
    if (k === "about") lget(null, "/status").then((s) => (version = s.twinax || "")).catch(() => {});
    if (k === "prompt") { v = a.value ?? ""; if (a.folders) loadFolders(); }
    if (k === "newlab") { form = { name: "", folder: a.folder || "/", description: "" }; loadFolders(); }
    if (k === "quality") { qualityFill("both", "link"); profName = ""; start = ""; more = false; loadProfiles(); if (a.many) { form = { scope: "link", dir: "both" }; opened = {}; differ = false; } }
    if (k === "capture") form = { filter: "", seconds: 300 };
    if (k === "icon") { iq = ""; const fill = (d) => { data = iconSets(d); iset = data.find((x) => x.files.includes(curIcon()))?.id || data[0]?.id; }, had = peek(null, "/icons");
      if (had) untrack(() => fill(had)); else lget(null, "/icons").then(fill).catch((e) => (err = e.message)); }
    if (k === "config") loadConfig();
    // opens filled with the cable's own style; no colour = the theme's cable colour (a colour chosen here wins in every theme)
    if (k === "linkstyle") form = { color: a.style?.color || "", width: a.style?.width || 0, dash: a.style?.dash || "", shape: a.style?.shape || "", bend: a.style?.bend || 0, label: a.style?.label || "" };
    if (k === "cloud") { form = { type: "", name: "Cloud" }; hostNets = null;
      const had = peek(null, "/host/networks"), fill = (d) => { hostNets = d; form = { ...form, type: (d.find((n) => n.usable && n.id === form.type) || d.find((n) => n.usable))?.id || "" }; };
      if (had) untrack(() => fill(had));
      lget(null, "/host/networks").then(fill).catch((e) => (err = e.message)); }
    if (k === "shape" && a.item) form = { ...a.item };
    if (k === "savepoint") { v = ""; data = peek(labPath, "/snap/points/size") || null; lget(labPath, "/snap/points/size").then((d) => (data = d)).catch(() => (data = null)); }
    if (k === "savepoints") loadPoints();
    // the opening tab comes from a local value: reading ptab here would reset it on every tab click
    if (k === "panel") { const i = Math.max(0, PANELS[a.group]?.tabs.findIndex((t) => t[1] === a.tab) ?? 0); ptab = i; pask = null; if (PANELS[a.group]?.tabs[i]?.[1] === "@savepoints") loadPoints(); }
    if (k === "snapshots") { v = ""; snaps = peek(labPath, snapsOf(a.node)) || null; loadSnaps(); loadPoints(); }
  });

  const fetchJson = request;                                   // the one request layer (F25)

  // ---------------------------------------------------------------- open / new lab
  let tree = $state.raw(null);                                  // every folder, for the New lab's and Move's choice
  function recent() { try { return JSON.parse(localStorage.getItem(`twinax.recent.${me}`) || "[]"); } catch (e) { return []; } }
  const loadFolders = () => { tree = peek(null, ALL)?.tree || null; lget(null, ALL).then((d) => (tree = d.tree || [])).catch((e) => (err = e.message)); };
  const foldersOf = (now) => [...new Set(["/", now || "/", ...(tree || [])])].sort();
  async function createLab() {
    busy = true;
    try {
      const name = form.name.trim();
      if (!/^[A-Za-z0-9_ .+-]+$/.test(name)) throw new Error("A lab name takes letters, digits, spaces and - _ . + only.");
      await fetchJson("/api/labs", { method: "POST", body: JSON.stringify({ path: form.folder, name, version: "1", author: me, description: form.description, body: "" }) });
      const failed = await act("openlab", `${form.folder === "/" ? "" : form.folder}/${name}.yaml`);   // the reason, when it did not open
      if (failed) { err = `Could not open the lab: ${failed}`; busy = false; }
    } catch (e) { err = e.message; busy = false; }
  }


  // ---------------------------------------------------------------- per-dialog actions
  // a refused name stays in its popup, with the server's words (Duet C-205)
  async function answer(val) {
    const mine = dialog;
    busy = true; err = "";
    try { await (a.fn ? a.fn(val) : sendWait(a.op(val))); if (dialog === mine) onClose(); }
    catch (e) { if (dialog === mine) err = e.message; else act("say", e.message, true); }
    finally { if (dialog === mine) busy = false; }
  }
  async function startCapture() {
    busy = true; err = "";
    const bad = await act("capturewith", { links: a.links, filter: form.filter.trim(), seconds: +form.seconds || 0 });
    busy = false;
    if (bad) err = bad; else onClose();
  }
  function ok() {
    if (kind === "confirm") { if (a.op) send(a.op); if (a.fn) a.fn(); onClose(); }
    else if (kind === "prompt") { const val = v.trim(); if (busy || (!val && !a.allowEmpty) || a.check?.(val)) return; answer(val); }
  }
  // The link verb (engine step 6) when the link has its object: values per direction, both by default or toward one end;
  // "every device on this network" and a link without an object go through the old route, as before.
  const viaVerb = () => a.linkObj && a.labId && form.scope !== "network";
  // filled from what the link holds toward the chosen direction (or its wire value); `opened` = what it opened with, so
  // Apply sends only the fields the user changed and never a value nobody touched (review 1 of part 6, item 11)
  let opened = $state({}), differ = $state(false);
  function qualityFill(dir, scope = form.scope) {
    const f = formFor(a.linkObj, a.current, dir);
    opened = f.values; differ = f.differ;
    form = { ...f.values, scope, dir };
  }
  async function applyQuality(on = true) {
    if (a.many) return applyMany(on);
    busy = true; err = "";
    try {
      if (viaVerb()) {
        const body = { ...changedFields(opened, form), on };
        if (form.dir === "a" || form.dir === "b") body.end = form.dir;
        await put(linkPath(a.labId, a.linkObj.id, "conditioning"), body);
      }
      else await post("/link/quality", { node: a.link.a.node, iface: a.link.a.iface, ...form });
      act("say", on ? "Cable quality applied" : "Cable quality off: its values are kept"); onClose();
    }
    catch (e) { err = e.message; } finally { busy = false; }
  }
  // several cables (the Cables list): only what is typed changes, on each in both directions; one that refuses stops no other
  async function applyMany(on = true) {
    const typed = Object.fromEntries(FIELDS.filter((k) => form[k] !== undefined && form[k] !== "" && form[k] !== null).map((k) => [k, Math.max(0, Number(form[k]) || 0)]));
    if (on && !Object.keys(typed).length) { err = "Change a value first"; return; }
    busy = true; err = "";
    const bad = [];
    for (const { link: l, linkObj: lo, quality } of a.many) {
      try {
        if (lo && a.labId) await put(linkPath(a.labId, lo.id, "conditioning"), { ...typed, on });
        else await post("/link/quality", { node: l.a.node, iface: l.a.iface, ...(on ? { ...quality, ...typed } : {}) });
      } catch (e) { bad.push(e.message); }
    }
    busy = false;
    const n = a.many.length - bad.length;
    if (bad.length) { err = `${n ? `Applied to ${count(n, "cable")}. ` : ""}${count(bad.length, "cable")} refused it: ${bad[0]}`; return; }
    act("say", on ? `Quality applied to ${count(n, "cable")}` : `Quality off on ${count(n, "cable")}: the values are kept`); onClose();
  }
  let profiles = $state([]), profName = $state("");
  async function loadProfiles() {
    try { const d = await get("/impairments"); profiles = [...d.presets.filter((x) => x.delay_ms || x.jitter_ms || x.loss_pct || x.rate_kbit), ...d.profiles]; } catch (e) { profiles = []; }
  }
  // One list to start from (row 36): the built-in ones, then the saved ones; a saved one of the same name counts, once. A choice
  // fills the fields; nothing reaches the cable before Apply.
  let start = $state(""), more = $state(false);
  const starts = $derived([...presets.filter((x) => !profiles.some((y) => y.name.toLowerCase() === x.label.toLowerCase())).map((x) => ({ id: x.id, name: x.label, values: x.values })),
                           ...profiles.map((x) => ({ id: `p:${x.name}`, name: x.name, saved: true, values: Object.fromEntries(FIELDS.map((k) => [k, x[k] ?? 0])) }))]);
  function startFrom(id) {
    start = id;
    const from = starts.find((x) => x.id === id)?.values;
    if (from) form = { ...form, ...(Object.values(from).some(Number) || !(a.many || viaVerb()) ? {} : Object.fromEntries(FIELDS.map((k) => [k, 0]))), ...from };
  }
  async function saveProfile() {
    const name = profName.trim();
    if (!name) { err = "Give the profile a name"; return; }
    busy = true; err = "";
    try { await post("/impairments/save", { name, ...Object.fromEntries(FIELDS.map((k) => [k, +form[k] || 0])) }); profName = ""; await loadProfiles(); act("say", `Profile "${name}" saved`); }
    catch (e) { err = e.message; } finally { busy = false; }
  }
  // No editing and no Save until the config has been read (review 2026-12-02: a Save during the read wrote an empty config
  // over the real one). Only the answer of the latest read counts; an earlier, late one is ignored.
  let configWas = "", configBad = $state(""), configReady = $state(false), configSeq = 0;
  // Engine step 7: when the device's type names day-0 files, the popup shows those (the lab's startup config is one of
  // them when the type takes it); else the startup config, as before. Both are read at once and the popup is filled
  // when both answered: never an empty box that fills a moment later, never an edit before the read.
  function loadConfig() {
    const seq = ++configSeq, node = a.node.id;
    configBad = ""; configReady = false; err = ""; v = ""; d0 = null; d0sel = 0; d0text = {}; pask = null;
    const day0 = a.labId ? get(day0Path(a.labId, node)).then((d) => (d?.files?.length ? d : null), () => null) : Promise.resolve(null);
    const old = fetchJson(`/api/labs${labPath}/configs/${node}`).then((d) => ({ text: d?.data || "" }), (e) => ({ err: e.message }));
    Promise.all([old, day0]).then(([o, d]) => {
      if (seq !== configSeq) return;
      if (d) { d0 = d; d0text = Object.fromEntries(d.files.map((f) => [f.name, f.text])); configReady = true; return; }
      if (o.err === undefined) { v = configWas = o.text; configReady = true; } else { configBad = o.err || "The server did not answer."; }
    });
  }
  let d0 = $state(null), d0sel = $state(0), d0text = $state({});
  const d0file = $derived(d0?.files?.[d0sel]);
  const d0over = $derived(!!d0?.files?.some((f) => overLimit(d0text[f.name], f)));   // refused at save, with the limit named
  async function saveDay0() {
    busy = true; err = "";
    try {
      for (const f of d0.files) if (f.editable && d0text[f.name] !== f.text) d0 = await put(day0Path(a.labId, a.node.id, f.name), { text: d0text[f.name] });
      act("say", d0.booted ? "Day-0 files saved: they reach the device at its next first boot (after a wipe)" : "Day-0 files saved");
      onClose();
    } catch (e) { err = e.message; busy = false; }
  }
  function resetDay0(f) {
    pconfirm(resetWords(f), async () => {
      busy = true; err = "";
      try {
        const r = await del(day0Path(a.labId, a.node.id, f.name));
        d0 = r; d0text = { ...d0text, [f.name]: r.files.find((x) => x.name === f.name)?.text ?? "" };
      } catch (e) { err = e.message; } finally { busy = false; }
    }, null, { ok: "Back to its type's" });
  }
  async function saveConfig() {
    if (!configReady || configBad) return;
    if (d0) return saveDay0();                                   // a type that names day-0 files: each file is its own save
    busy = true;
    try { await fetchJson(`/api/labs${labPath}/configs/${a.node.id}`, { method: "PUT", body: JSON.stringify({ data: v, boot: true }) }); act("say", "Startup config saved"); onClose(); }
    catch (e) { err = e.message; busy = false; }
  }
  const drawnCurved = () => bendable(form.shape, a.labShape);
  function saveStyle(clear) {
    // a lab operation (review 2026-12-02): one Ctrl+Z step, and every viewer sees it; `was` is what the cable showed
    // the bend is kept for a cable that can carry one: its own "curved", or the lab's default unless that is straight (0 = automatic)
    const style = clear ? {} : { ...form, bend: drawnCurved() ? Math.round(+form.bend || 0) : 0, width: +form.width || 0 };
    send({ op: "link_style", key: a.key, style, was: a.style || {} });
    onClose();
  }
  // the current symbol, as the canvas draws it (an old lab's Desktop.png is shown as twinax's symbol for that kind, F55)
  const curIcon = () => iconName(a.node?.icon || a.node?.template);

  // ---------------------------------------------------------------- a drawing's Style dialog (F8: GNS3's Text and Shape items)
  const HEX = /^#[0-9a-f]{6}$/i;
  // a colour picker starts from the theme's own value of a token (tokens.css), so no colour is written into this file
  const tok = (name) => { try { const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim(); return HEX.test(v) ? v : ""; } catch (e) { return ""; } };
  const hexOr = (c, name) => (HEX.test(c || "") ? c : tok(name));
  const setForm = (patch) => (form = { ...form, ...patch });
  function saveDrawing() {
    const it = { ...form, size: Math.max(6, Math.min(200, Math.round(+form.size || 14))), rotation: ((+form.rotation || 0) % 360 + 360) % 360 > 180 ? ((+form.rotation || 0) % 360 + 360) % 360 - 360 : ((+form.rotation || 0) % 360 + 360) % 360,
      strokeWidth: Math.max(0, Math.min(40, +form.strokeWidth || 0)), radius: Math.max(0, Math.round(+form.radius || 0)), fillOpacity: Math.max(0, Math.min(1, +form.fillOpacity || 0)) };
    if (it.kind === "text" && !String(it.text || "").trim()) { err = "Type the text first"; return; }
    if (a.id == null) {                                       // a new text: added once its words are typed
      const id = Math.max(0, ...Object.keys(lab?.texts || {}).map(Number)) + 1;
      send({ op: "add_text", name: `${it.kind} ${id}`, type: storedType(it.kind), data: writeItem(id, it) });
    } else {
      const data = writeItem(a.id, it);
      if (data !== lab?.texts?.[String(a.id)]?.data) send({ op: "set_text", id: a.id, data });   // one step for Ctrl+Z
    }
    onClose();
  }
  let hostNets = $state(null);                 // what the host reports (F42), never a fixed list

  // ---------------------------------------------------------------- save points and snapshots
  let pts = $state([]), pointsRead = $state(false);
  // a snapshot that is a save point's part is named by it, and goes with it (row 84)
  const pointOf = (x) => (x.name.startsWith("sp-") ? pts.find((q) => `sp-${q.id}` === x.name) || (pointsRead ? null : { label: "" }) : null);   // its point is gone (or was never finished): a snapshot like any other, to delete here
  let snaps = $state(null);                                     // null: not read yet, which is not "none"
  const snapsOf = (n) => `/snap/node?node=${n.id}`;
  // what this lab said last stands until the answer comes; another lab's list never does
  async function loadPoints() {
    const had = peek(labPath, "/snap/points");
    pts = had || []; pointsRead = !!had;
    try { pts = await lget(labPath, "/snap/points"); pointsRead = true; } catch (e) { err = e.message; }
  }
  async function loadSnaps() {
    const n = a.node;
    try { const d = await lget(labPath, snapsOf(n)); if (a.node?.id === n.id) snaps = d; } catch (e) { err = e.message; }
  }
  async function takePoint() {
    if (busy) return;                          // Enter is not stopped by the button's `disabled`
    busy = true;
    try { await post("/snap/points/take", { label: v.trim() }); act("jobwatch", "Save point"); onClose(); }
    catch (e) { err = e.message; busy = false; }
  }
  function restorePoint(p) {
    act("confirm", { text: `Restore "${p.label}"? Every device goes back to that moment; the current state is saved first as a "before-restore" save point.`, ok: "Restore", danger: true,
      fn: async () => { try { await post("/snap/points/restore", { id: p.id }); act("jobwatch", "Restore"); } catch (e) { act("say", e.message, true); } } });
  }
  function deletePoint(p) {
    act("confirm", { text: `Delete save point "${p.label}"? Its device snapshots are removed too.`, ok: "Delete", danger: true,
      fn: async () => { try { await post("/snap/points/delete", { id: p.id }); act("say", "Save point deleted"); } catch (e) { act("say", e.message, true); } } });
  }
  let taking = $state(false);
  async function takeSnap() {
    const name = v.trim() || `snap-${new Date().toISOString().slice(5, 16).replace(/[-:T]/g, "")}`;
    if (busy || taking) return;
    const id = a.node.id;
    busy = true; err = "";
    try { await post("/snap/node/take", { node: id, name }); } catch (e) { err = e.message; return; } finally { busy = false; }
    // the page's own watcher says how it goes and how it ended: a VM's memory takes minutes to write, and this popup may close
    act("jobwatch", "Snapshot"); taking = true; v = "";
    while (kind === "snapshots" && a.node?.id === id) {
      await new Promise((r) => setTimeout(r, 1000));
      try { if (!(await get("/snap/jobs")).running) break; } catch (e) { /* asked again */ }
    }
    taking = false;
    if (kind === "snapshots" && a.node?.id === id) loadSnaps();
  }
  // the confirm dialog replaces this one: keep the device before asking
  function restoreSnap(x) {
    const node = { ...a.node };
    act("confirm", { text: `Restore ${node.name} to "${x.name}"?${x.ram ? " It resumes exactly where it was, memory included." : " Its disk goes back to that moment."}`, ok: "Restore", danger: true,
      fn: async () => { try { await post("/snap/node/restore", { node: node.id, name: x.name }); act("jobwatch", "Restore"); } catch (e) { act("say", e.message, true); } } });
  }
  function deleteSnap(x) {
    const node = { ...a.node };
    act("confirm", { text: `Delete snapshot "${x.name}" of ${node.name}?`, ok: "Delete", danger: true,
      fn: async () => { try { await post("/snap/node/delete", { node: node.id, name: x.name }); act("say", "Snapshot deleted"); } catch (e) { act("say", e.message, true); } } });
  }

  // Get its image (step 7): the server pulls, builds from twinax's recipe, or downloads and checks it; one job per type,
  // its progress read once a second while this popup is open; a failure is one sentence and can be pressed again.
  let job = $state(null), jobTimer = null;
  const jobFor = (id) => get(`/v1/types/${encodeURIComponent(id)}/image`);
  const jobPct = (j) => (j?.total ? Math.round((100 * (j.done || 0)) / j.total) : null);
  async function startGet() {
    const t = a.tile;
    err = "";
    try { job = await post(`/v1/types/${encodeURIComponent(t.id)}/image`); act("imagewatch", t.id); } catch (e) { err = e.message; return; }
    clearInterval(jobTimer);
    jobTimer = setInterval(async () => {
      if (kind !== "getimage") { clearInterval(jobTimer); jobTimer = null; return; }
      try { job = await jobFor(t.id); } catch (e) { err = e.message; }
      if (job?.state !== "running") {
        clearInterval(jobTimer); jobTimer = null;
        if (job?.installed) { installed(t.id); act("imagecame"); }      // only its tile changes now; the order waits for the next opening
      }
    }, 1000);
  }
  $effect(() => () => clearInterval(jobTimer));
</script>

{#snippet askBox()}<Confirm ask={pask} onclose={() => (pask = null)} />{/snippet}   <!-- a modal above the active one (F48 review) -->

{#snippet pointsList()}
  {#if pts.length}
    <div class="newpoint"><button class="ds-btn" data-newpoint disabled={role === "user"} onclick={() => act("savepoint")}>Take a save point</button></div>
    <table class="ds-table"><thead><tr><th>Save point</th><th>Taken</th><th>By</th><th class="num">Devices</th><th class="num">Size</th><td></td></tr></thead><tbody>
      {#each pts as p (p.id)}<tr data-point={p.id}><td><b>{p.label}</b></td><td class="muted">{when(p.created)}</td><td class="muted">{p.by}</td><td class="num">{Object.keys(p.nodes).length}</td><td class="num">{p.size_mb ? `${p.size_mb} MB` : "–"}</td>
        <td class="acts">{#if role !== "user"}<button class="ds-btn s" data-restore onclick={() => restorePoint(p)}>Restore</button><button class="ds-btn s danger" onclick={() => deletePoint(p)}>Delete</button>{/if}</td></tr>{/each}
    </tbody></table>
  {:else if pointsRead}<Empty text="No save points yet." action={role === "user" ? "" : "Take a save point"} onaction={() => act("savepoint")} />{:else if !err}<Wait rows={3} />{/if}
{/snippet}

{#snippet foot()}
  {#if gone}<span class="sp"></span><button class="ds-btn" onclick={onClose}>Close</button>{:else}
  {#if kind === "linkstyle"}<button class="ds-btn" onclick={() => saveStyle(true)} disabled={busy}>Reset</button>{/if}
  <span class="sp"></span>
  <button class="ds-btn" onclick={onClose} disabled={busy && !answers}>{busy && answers ? "Close" : "Cancel"}</button>
  {#if kind === "confirm"}<button class="ds-btn {a.danger ? 'danger' : 'primary'}" data-ok data-focus={a.danger ? undefined : true} onclick={ok}>{a.ok || "OK"}</button>
  {:else if kind === "prompt"}<button class="ds-btn primary" data-ok disabled={busy || (!v.trim() && !a.allowEmpty) || !!a.check?.(v.trim())} onclick={ok}>{a.ok || "OK"}</button>
  {:else if kind === "newlab"}<button class="ds-btn primary" data-ok disabled={busy || !form.name} onclick={createLab}>Create and open</button>
  {:else if kind === "quality"}{#if a.many || viaVerb()}<button class="ds-btn" data-off disabled={busy} title="Takes the values off the cable and keeps them for later" onclick={() => applyQuality(false)}>Turn off</button>{/if}<button class="ds-btn primary" data-ok disabled={busy} onclick={() => applyQuality()}>Apply</button>
  {:else if kind === "capture"}<button class="ds-btn primary" data-ok disabled={busy} onclick={startCapture}>Start capture</button>
  {:else if kind === "config"}<button class="ds-btn primary" data-ok disabled={busy || !!configBad || !configReady || d0over} onclick={saveConfig}>Save</button>
  {:else if kind === "linkstyle"}<button class="ds-btn primary" data-ok disabled={busy} onclick={() => saveStyle(false)}>Apply</button>
  {:else if kind === "cloud"}<button class="ds-btn primary" data-ok disabled={!form.type || !hostNets?.find((n) => n.id === form.type)?.usable} onclick={() => { act("insert", { op: "add_network", type: form.type, name: form.name }); onClose(); }}>Add</button>
  {:else if kind === "shape" && a.item}<button class="ds-btn primary" data-ok onclick={saveDrawing}>{a.id == null ? "Add" : "Apply"}</button>
  {:else if kind === "savepoint"}<button class="ds-btn primary" data-ok disabled={busy} onclick={takePoint}>Take save point</button>
  {:else if kind === "getimage"}
    {#if a.tile.get === "guide"}{#if job?.guide?.url}<a class="ds-btn primary" data-ok href={job.guide.url} target="_blank" rel="noopener">Open {new URL(job.guide.url).host}</a>{/if}
    {:else if role !== "admin"}<span data-ask-admin>Ask an administrator to add it.</span>
    {:else if !(job?.state === "done" || job?.installed)}<button class="ds-btn primary" data-ok disabled={job?.state === "running" || !job} onclick={startGet}>{job?.state === "failed" ? "Try again" : (GET_WORDS[a.tile.get] || GET_WORDS.pull).title}</button>{/if}{/if}{/if}
{/snippet}

<!-- One native modal <dialog> (F46-F48): focus goes in and stays, the page behind is inert, Escape and an outside click close
     it through one guard (busy, unsaved work). The logical-topology editor takes the Escapes it uses itself (capture). -->
<Dialog open={!!dialog} title={titleOf(kind, a)} size={sizeOf(kind, a)} tall={TALL.has(kind) || (kind === "panel" && a.group === "topomaps" && !noMaps)}
        flush={FLUSH.has(kind) || (kind === "confirm" && !confirmParts(a.text, a.ok, a.title).body)} canClose={mayLeave} onclose={onClose} data-dialog={kind} footer={gone || FOOTED.includes(kind) ? foot : partFoot || undefined}>
  {#if dialog}
  <div class="content" role="presentation" onkeydown={(e) => { if (e.key !== "Enter" || e.target.tagName === "TEXTAREA") return;
      if (gone) return;
      if (kind === "confirm" || kind === "prompt") { e.preventDefault(); ok(); } else if (kind === "savepoint") { e.preventDefault(); takePoint(); } }}>
      {#if err}<Message tone="bad">{err}</Message>{/if}

      {#if gone}<div class="gone"><Empty text="{about.name || 'This device'} is no longer in the lab." /></div>
      {:else if kind === "confirm"}
        {#if confirmParts(a.text, a.ok, a.title).body}<p>{confirmParts(a.text, a.ok, a.title).body}</p>{/if}
      {:else if kind === "prompt"}
        <Field label={a.label || "Name"} id="pr-value" hint={a.hint || ""} error={v.trim() && a.check?.(v.trim()) || ""}>{#if a.folders}<select id="pr-value" class="ds-select" bind:value={v}>{#each foldersOf(a.value) as f (f)}<option value={f}>{folderName(f)}</option>{/each}</select>{:else}<input id="pr-value" class="ds-input" bind:value={v} onfocus={(e) => e.currentTarget.select()} />{/if}</Field>
      {:else if kind === "missingimages"}
        <MissingImages {act} {devices} {role} {setFoot} {onClose} />
      {:else if kind === "openlab"}
        <OpenLab recent={a.recent ? recent() : null} {canEdit} onopen={(path) => act("openlab", path)} />
      {:else if kind === "newlab"}
        <Field label="Name" id="nl-name" hint="Letters, digits, space and - _ . +"><input id="nl-name" class="ds-input" bind:value={form.name} /></Field>
        <Field label="Folder" id="nl-folder"><select id="nl-folder" class="ds-select" bind:value={form.folder}>{#each foldersOf(form.folder) as f (f)}<option value={f}>{folderName(f)}</option>{/each}</select></Field>
        <Field label="Description (optional)" id="nl-desc"><input id="nl-desc" class="ds-input" bind:value={form.description} /></Field>{@render askBox()}
      {:else if kind === "quality"}
        {#if a.many}<p class="muted">A field left empty stays as it is on each cable.</p>{/if}
        <div class="grid2">
          <Field label="Starting point" id="q-start"><select id="q-start" class="ds-select" data-starting value={start} onchange={(e) => startFrom(e.currentTarget.value)}>
            <option value="" disabled>Choose</option>{#each starts.filter((x) => !x.saved) as x (x.id)}<option value={x.id}>{x.name}</option>{/each}
            {#if starts.some((x) => x.saved)}<hr />{#each starts.filter((x) => x.saved) as x (x.id)}<option value={x.id}>{x.name}</option>{/each}{/if}</select></Field>
          {#if form.scope !== "network" && !a.many}<Field label="Direction" id="q-dir" hint={form.dir === "both" && +form.delay_ms ? `${form.delay_ms} ms${a.link.b.node !== undefined ? " each way" : ""} adds ${roundTripMs(form, form.dir, a.link)} ms to a round trip.` : differ ? "The two directions differ: only what you change is set on both." : ""}><select id="q-dir" class="ds-select" data-direction value={form.dir} onchange={(e) => { start = ""; qualityFill(e.currentTarget.value); }}>{#each directions(a.link, a.names) as d (d.id)}<option value={d.id}>{d.label}</option>{/each}</select></Field>{/if}
        </div>
        <div class="grid2">
          <Field label="Delay (ms)" id="q-delay"><input id="q-delay" class="ds-input" type="number" min="0" bind:value={form.delay_ms} /></Field>
          <Field label="Jitter (ms)" id="q-jitter"><input id="q-jitter" class="ds-input" type="number" min="0" bind:value={form.jitter_ms} /></Field>
          <Field label="Loss (%)" id="q-loss"><input id="q-loss" class="ds-input" type="number" min="0" max="100" step="0.1" bind:value={form.loss_pct} /></Field>
          <Field label="Bandwidth (kbit/s)" id="q-rate" hint="0 is no limit."><input id="q-rate" class="ds-input" type="number" min="0" bind:value={form.rate_kbit} /></Field>
        </div>
        <details class="ds-details" bind:open={more}><summary>More</summary><div class="inside">
          {#if a.many || viaVerb()}<div class="grid2">
            <Field label="Duplicate (%)" id="q-dup"><input id="q-dup" class="ds-input" type="number" min="0" max="100" step="0.1" bind:value={form.duplicate_pct} /></Field>
            <Field label="Reorder (%)" id="q-reo"><input id="q-reo" class="ds-input" type="number" min="0" max="100" step="0.1" bind:value={form.reorder_pct} /></Field>
            <Field label="Corrupt (%)" id="q-cor"><input id="q-cor" class="ds-input" type="number" min="0" max="100" step="0.1" bind:value={form.corrupt_pct} /></Field>
          </div>{/if}
          {#if !a.many}<Switch label={a.link?.b.network === undefined ? "Both ends of this cable" : "Every device on this switch or cloud"} checked={form.scope === "network"} onchange={(on) => (form = { ...form, scope: on ? "network" : "link" })} />{/if}
          <div class="take"><Field label="Keep these values as a starting point" id="q-name"><input id="q-name" class="ds-input" maxlength="40" placeholder="Its name" bind:value={profName} onkeydown={(e) => { if (e.key === "Enter") { e.stopPropagation(); saveProfile(); } }} /></Field><button class="ds-btn" disabled={busy || !profName.trim()} onclick={saveProfile}>Save as profile</button></div>
        </div></details>
      {:else if kind === "capture"}
        <Field label="Filter" id="cap-filter" hint="As in Wireshark: icmp, or tcp port 443."><input class="ds-input" id="cap-filter" data-cap-filter bind:value={form.filter} /></Field>
        <Field label="Stop after, in seconds" id="cap-sec" hint="It stops by itself then, an hour at most."><input class="ds-input" id="cap-sec" type="number" min="5" max="3600" bind:value={form.seconds} /></Field>
      {:else if kind === "icon"}
        {#if data}
          {@const sets = data}
          {@const all = iq ? sets.flatMap((x) => x.files) : sets.find((x) => x.id === iset)?.files || []}
          {@const hits = all.filter((f) => !iq || iconLabel(f).toLowerCase().includes(iq.toLowerCase()))}
          <div class="symhead">
            <label class="ds-find"><Search size={16} /><input type="search" placeholder="Find a symbol" aria-label="Find a symbol in every set" bind:value={iq} /></label>
            {#if !iq}<Segmented label="Set" attr="data-set" bind:value={iset} options={sets.map((x) => ({ value: x.id, label: x.name }))} />{:else if hits.length > 400}<span class="muted">Showing 400 of {hits.length}. Refine the search.</span>{/if}
          </div>
          <div class="symgrid">
            {#each hits.slice(0, 400) as ic (ic)}
              <button class:cur={ic === curIcon()} aria-current={ic === curIcon() ? "true" : undefined} title={iconLabel(ic)} data-icon={ic} onclick={() => { if (ic !== a.node.icon) send({ op: "set_node", id: a.node.id, attrs: { icon: ic } }); onClose(); }}>
                <DeviceIcon name={ic} size={48} /><span>{iconLabel(ic)}{iq ? `, ${(sets.find((x) => x.files.includes(ic))?.name || "").toLowerCase()}` : ""}</span>
              </button>
            {:else}<p class="muted">No symbol matches.</p>{/each}
          </div>
        {:else if !err}<Wait rows={8} />{/if}
      {:else if kind === "config"}
        {#if configBad === NO_CONFIG}<Empty text="This device takes no startup config." />
        {:else if configBad}<div class="gone"><Message tone="bad" details={configBad}>The startup config could not be read, so it is not shown: saving now would replace it with nothing. <button class="ds-btn s" onclick={loadConfig}>Try again</button></Message></div>
        {:else if !configReady}<Wait rows={10} />
        {:else if d0 && d0file}
          <!-- engine step 7: the files its type gives it at first boot, one tab each; where each text comes from, how it
               reaches the device, its size against the limit of that way, and back to the type's (asks first) -->
          <div class="d0head"><Tabs label="Day-0 files" attr="data-day0" tabs={d0.files.map((f) => ({ id: f.name, label: f.name }))}
                                    active={d0file.name} onchange={(id) => (d0sel = Math.max(0, d0.files.findIndex((f) => f.name === id)))} /></div>
          <div class="d0meta" data-day0-meta>
            <Chip tone={d0text[d0file.name] !== d0file.text ? "warn" : d0file.altered ? "info" : "neutral"}>{d0text[d0file.name] !== d0file.text ? "Not saved yet" : day0Badge(d0file)}</Chip>
            <span class="muted">{day0How(d0file)}</span>
            {#if canReset(d0file)}<button class="ds-btn s" data-day0-reset disabled={busy} onclick={() => resetDay0(d0file)}>Back to its type's</button>{/if}
          </div>
          <textarea class="code d0code" bind:value={d0text[d0file.name]} spellcheck="false" aria-label={d0file.name} readonly={!d0file.editable} data-day0-text></textarea>
          <p class="muted d0lim" class:over={overLimit(d0text[d0file.name], d0file)} data-day0-limit>{limitWords(d0text[d0file.name], d0file)}{d0.booted ? ". It booted before: a change reaches it at its next first boot (after a wipe)" : ""}{d0file.lab_config && !d0.config_on ? ". This device starts without its startup config (its config setting is off)" : ""}</p>
          {@render askBox()}
        {:else}<textarea class="code" bind:value={v} spellcheck="false" aria-label="Startup config" data-config-ready={configReady}></textarea>
        {@render askBox()}
        <p class="muted d0lim">The device reads it at its next first boot (after a wipe). Nothing is sent to a running device.</p>{/if}
      {:else if kind === "movelink"}
        {@const nets = Object.values(lab.networks).filter((w) => Number(w.visibility) !== 0)}
        {#if nets.length}<ul class="nets">{#each nets as w (w.id)}<li><button class="ds-btn quiet" onclick={() => { send({ op: "attach", node: a.link.a.node, iface: a.link.a.iface, iface_name: lab.nodes[String(a.link.a.node)]?.interfaces?.[String(a.link.a.iface)]?.name, network: w.id }); onClose(); }}>{w.name}</button></li>{/each}</ul>
        {:else}<Empty text="This lab has no switch or cloud yet. Add one to the drawing first." />{/if}
      {:else if kind === "linkstyle"}
        {@const own = form.shape || (a.labShape ?? "auto")}
        {@const drawn = own === "auto" ? (+form.bend ? "curved" : "") : own === "straight" ? "" : own}
        {@const pv = drawn === "curved" ? `M16,40 Q130,${40 + Math.max(-36, Math.min(36, (+form.bend || 0) / 3 || 14))} 244,40` : drawn === "orthogonal" ? "M16,22 H130 V58 H244" : "M16,40 L244,40"}
        <svg class="preview" viewBox="0 0 260 80" aria-hidden="true"><path d={pv} fill="none" stroke-linecap={form.dash === "dotted" ? "round" : "butt"}
          style="stroke:{form.color || 'var(--link)'};stroke-width:{+form.width || CABLE};stroke-dasharray:{{ dashed: '8 5', dotted: '2 5', dashdot: '10 4 2 4' }[form.dash] || 'none'}"></path>
          {#if form.label}<text x="130" y="16" text-anchor="middle" style="fill:{form.color || 'var(--text)'}">{form.label}</text>{/if}</svg>
        <div class="sgrid">
          <span class="lbl">Path</span><Segmented label="Path" bind:value={form.shape} options={[{ value: "", label: "Lab default" }, { value: "straight", label: "Straight" }, { value: "curved", label: "Curved" }, { value: "orthogonal", label: "Right angles" }]} />
          {#if drawnCurved()}<span class="lbl">Bend</span><span class="inline"><input type="range" min="-300" max="300" step="10" bind:value={form.bend} aria-label="Bend" data-bend /><span class="val">{+form.bend ? `${form.bend} px` : "Automatic"}</span></span>{/if}
          <span class="lbl">Line</span><Segmented label="Line" bind:value={form.dash} options={[{ value: "", label: "Solid" }, { value: "dashed", label: "Dashed" }, { value: "dotted", label: "Dotted" }, { value: "dashdot", label: "Dash-dot" }]} />
          <span class="lbl">Width</span><span class="inline"><input class="in num" type="number" min="0" max="8" bind:value={form.width} aria-label="Width" data-width /><span class="val">{+form.width ? "px" : "Lab default"}</span></span>
          <span class="lbl">Colour</span><span class="inline"><Switch label="Theme colour" checked={!form.color} onchange={(on) => (form = { ...form, color: on ? "" : tok("--link") })} />
            {#if form.color}<input type="color" bind:value={form.color} aria-label="Cable colour" data-color />{/if}</span>
          <span class="lbl">Label</span><input class="in" maxlength="64" placeholder="Shown at the middle of the cable" bind:value={form.label} data-label-input />
        </div>
      {:else if kind === "cloud"}
        {#if hostNets && !hostNets.length}<p class="muted">This machine has no network a cloud could lead to.</p>
        {:else if !hostNets}{#if !err}<Wait rows={3} />{/if}
        {:else if !hostNets.some((n) => n.usable)}<p class="muted">None of this machine's networks is connected to anything, so a cloud would lead nowhere.</p>
        {:else}<label class="ds-field">Leads to<select class="ds-select" bind:value={form.type}>
          {#each hostNets as n}<option value={n.id} disabled={!n.usable} title={sentence(n.detail)}>{n.label}</option>{/each}</select></label>
          {@const cur = hostNets.find((n) => n.id === form.type)}{#if cur?.detail}<p class="muted small">{sentence(cur.detail)}</p>{/if}
          <label class="ds-field">Name<input class="ds-input" bind:value={form.name} /></label>{/if}
      {:else if kind === "shape" && !a.item}
        <!-- pick the tool, then draw it on the canvas (GNS3's logic: the item is drawn where and as large as wanted) -->
        <div class="tools">
          {#each [["rect", "Box"], ["ellipse", "Ellipse"], ["line", "Line"]] as [k, label]}
            <button class="tool" data-tool={k} onclick={() => { act("draw", k); onClose(); }}>
              <svg viewBox="0 0 64 40" aria-hidden="true">{#if k === "rect"}<rect x="6" y="6" width="52" height="28" rx="3"></rect>{:else if k === "ellipse"}<ellipse cx="32" cy="20" rx="26" ry="14"></ellipse>{:else}<line x1="6" y1="32" x2="58" y2="8"></line>{/if}</svg>
              <span>{label}</span></button>
          {/each}
        </div>
      {:else if kind === "shape"}
        {@const f = form}
        {@const W = Math.max(f.width + 20, 420)}
        {@const H = Math.max(f.height + 20, 90)}
        <div class="dpreview" aria-hidden="true">
          <svg viewBox="{-(W - f.width) / 2} {-(H - f.height) / 2} {W} {H}" preserveAspectRatio="xMidYMid meet">
            <g transform="rotate({+f.rotation || 0} {f.width / 2} {f.height / 2})" style="color:var(--muted)">
              {#if f.kind === "text"}<foreignObject width={f.width} height={f.height}><div class="tprev" style="color:{f.color || 'var(--text)'};font-size:{f.size}px;font-weight:{f.bold ? 700 : 400};font-style:{f.italic ? 'italic' : 'normal'};font-family:{FONTS[f.font] || FONTS['']};text-align:{f.align}">{f.text || "Text"}</div></foreignObject>
              {:else if f.kind === "line"}<line x1={f.ax} y1={f.ay} x2={f.bx} y2={f.by} stroke={f.dash === "none" ? "none" : f.stroke || "currentColor"} stroke-width={f.strokeWidth} stroke-dasharray={DASHES[f.dash] || null} stroke-linecap="round"></line>
              {:else if f.kind === "ellipse"}{@const g = shapeGeom(f)}<ellipse cx={g.cx} cy={g.cy} rx={g.rx} ry={g.ry} fill={f.fill || "none"} fill-opacity={f.fillOpacity} stroke={f.dash === "none" ? "none" : f.stroke || "currentColor"} stroke-width={f.strokeWidth} stroke-dasharray={DASHES[f.dash] || null}></ellipse>
              {:else}{@const g = shapeGeom(f)}<rect x={g.x} y={g.y} width={g.w} height={g.h} rx={f.radius} fill={f.fill || "none"} fill-opacity={f.fillOpacity} stroke={f.dash === "none" ? "none" : f.stroke || "currentColor"} stroke-width={f.strokeWidth} stroke-dasharray={DASHES[f.dash] || null}></rect>{/if}
            </g>
          </svg>
        </div>
        <div class="sgrid" data-drawing={f.kind}>
          {#if f.kind === "text"}
            <span class="lbl">Text</span><textarea class="in ta" rows="3" bind:value={form.text} data-text-input aria-label="Text"></textarea>
            <span class="lbl">Font</span><Segmented label="Font" bind:value={form.font} options={[{ value: "", label: "Sans" }, { value: "serif", label: "Serif" }, { value: "mono", label: "Mono" }]} />
            <span class="lbl">Size</span><span class="inline"><input class="in num" type="number" min="6" max="200" bind:value={form.size} aria-label="Size" data-size />
              <button class="ds-btn s" class:on={f.bold} aria-pressed={f.bold} onclick={() => setForm({ bold: !f.bold })}><b>B</b><span class="sr">Bold</span></button>
              <button class="ds-btn s" class:on={f.italic} aria-pressed={f.italic} onclick={() => setForm({ italic: !f.italic })}><i>I</i><span class="sr">Italic</span></button></span>
            <span class="lbl">Align</span><Segmented label="Alignment" bind:value={form.align} options={[{ value: "left", label: "Left" }, { value: "center", label: "Centre" }, { value: "right", label: "Right" }]} />
            <span class="lbl">Colour</span><span class="inline"><Switch label="Theme colour" checked={!f.color} onchange={(on) => setForm({ color: on ? "" : tok("--text") })} />
              {#if f.color}<input type="color" value={hexOr(f.color, "--text")} oninput={(e) => setForm({ color: e.currentTarget.value })} aria-label="Text colour" />{/if}</span>
          {:else}
            {#if f.kind !== "line"}
              <span class="lbl">Fill</span><span class="inline"><Switch label="Fill" checked={!!f.fill} onchange={(on) => setForm({ fill: on ? tok("--link") : "", fillOpacity: on && !f.fillOpacity ? 0.15 : f.fillOpacity })} />
                {#if f.fill}<input type="color" value={hexOr(f.fill, "--link")} oninput={(e) => setForm({ fill: e.currentTarget.value })} aria-label="Fill colour" data-fill />
                  <input type="range" min="0" max="1" step="0.05" bind:value={form.fillOpacity} aria-label="Fill opacity" /><span class="val">{Math.round(f.fillOpacity * 100)} %</span>{/if}</span>
            {/if}
            <span class="lbl">Border</span><Segmented label="Border style" bind:value={form.dash} options={[{ value: "", label: "Solid" }, { value: "dashed", label: "Dashed" }, { value: "dotted", label: "Dotted" }, ...(f.kind === "line" ? [] : [{ value: "none", label: "None" }])]} />
            {#if f.dash !== "none"}
              <span class="lbl">Width</span><input class="in num" type="number" min="0" max="40" step="0.5" bind:value={form.strokeWidth} aria-label="Border width" data-stroke-width />
              <span class="lbl">Colour</span><span class="inline"><Switch label="Theme colour" checked={!f.stroke} onchange={(on) => setForm({ stroke: on ? "" : tok("--muted") })} />
                {#if f.stroke}<input type="color" value={hexOr(f.stroke, "--muted")} oninput={(e) => setForm({ stroke: e.currentTarget.value })} aria-label="Border colour" data-stroke />{/if}</span>
            {/if}
            {#if f.kind === "rect"}<span class="lbl">Corners</span><input class="in num" type="number" min="0" max="200" bind:value={form.radius} aria-label="Corner radius" />{/if}
          {/if}
          <span class="lbl">Rotation</span><span class="inline"><input class="in num" type="number" min="-180" max="180" step="5" bind:value={form.rotation} aria-label="Rotation in degrees" data-rotation /><span class="val">degrees</span></span>
          <span class="lbl">Layer</span><Segmented label="Layer" value={f.z >= ABOVE ? "above" : "below"} onchange={(v) => setForm({ z: v === "above" ? Math.max(ABOVE, f.z) : Math.min(ABOVE - 1, f.z) })}
            options={[{ value: "below", label: "Behind devices" }, { value: "above", label: "In front of devices" }]} />
        </div>
      {:else if kind === "getimage"}
        {@const t = a.tile}
        <div class="getimg" data-getimage={t.id}>
          <DeviceIcon name={t.icon || t.id} size={40} />
          <p>{t.get === "guide" ? job?.guide?.text || "This image comes from its own project: get one you may use there, then add it in Images." : (GET_WORDS[t.get] || GET_WORDS.pull).text}</p>
        </div>
        {#if job?.state === "running"}<Meter label="Progress" value={jobPct(job)} detail={job.step || "Starting"} />
        {:else if job?.state === "done" || job?.installed}<p class="getok"><Chip tone="ok">Ready</Chip> Add it from the device list, or drag it onto the canvas.</p>
        {:else if job?.state === "failed"}<Message tone="bad" data-get-failed>{job.reason}</Message>{/if}
      {:else if kind === "pictures"}
        <L6fPictures {lab} editable={role !== "user"} {act} {onClose} {setGuard} confirm={pconfirm} />{@render askBox()}
      {:else if kind === "labdetails"}
        <L6fLabDetails {lab} {me} {setFoot} editable={role !== "user"} send={sendWait} {onClose} {setGuard} confirm={pconfirm} />{@render askBox()}
      {:else if kind === "savepoint"}
        <Field label="Name" id="sv-name" hint={data ? `${data.estimate_mb ? `Takes about ${data.estimate_mb} MB for the memory of running devices. ` : ""}${Math.round(data.free_mb / 1024)} GB free.` : "\u00a0"}><input id="sv-name" class="ds-input" bind:value={v} maxlength="60" /></Field>
      {:else if kind === "panel"}
        {@const P = PANELS[a.group]}
        {#if P}
          {#if P.tabs.length > 1}
            <!-- one tab pattern for every popup (F48): text tabs, arrow keys move -->
            <div class="ptabs"><Tabs label={P.title} attr="data-panel-tab" tabs={P.tabs.map(([label, view]) => ({ id: view, label }))}
              active={(P.tabs[ptab] || P.tabs[0])[1]} onchange={async (id) => { if (a.group !== "checks" && guard && !(await guard())) return; ptab = P.tabs.findIndex((t) => t[1] === id); if (id === "@savepoints") loadPoints(); }} /></div>
          {/if}
          {#if (P.tabs[ptab] || P.tabs[0])[1] === "@savepoints"}
            <div class="ppad">{@render pointsList()}</div>
          {:else}
            {@const view = (P.tabs[ptab] || P.tabs[0])[1]}
            <div class="pnative" data-panel-view={view} tabindex="0" role="region" aria-label={P.tabs[ptab]?.[0] || P.title}>   <!-- scrolls when the list is long: a key must reach it -->
              {#key a.group === "checks" ? "book" : view}   <!-- the workbook keeps what is typed while one looks at its other tabs -->
                {#if ["configsets", "day0", "push", "reset"].includes(view)}<PConfigs {view} {labPath} {devices} {setGuard} confirm={pconfirm} onReset={(o) => { onClose(); act("reset", o); }} />
                {:else if view === "history"}<PGit {labPath} {role} confirm={pconfirm} />
                {:else if ["timer", "groups", "schedule"].includes(view)}<PTiming {view} {labPath} go={(id) => (ptab = P.tabs.findIndex((t) => t[1] === id))} confirm={pconfirm} />
                {:else if a.group === "checks"}<PWorkbook {view} {labPath} {setGuard} confirm={pconfirm} />
                {:else if ["labfile", "inventory", "cli", "tokens"].includes(view)}<PAutomation {view} {live} {labPath} {devices} confirm={pconfirm} />
                {:else if view === "webpages" || view === "browser"}<PWeb {view} {labPath} />
                {:else if view === "topomaps"}<PTopoMaps onempty={(v) => (noMaps = v)} {labPath} {lab} {act} {send} {onClose} {setGuard} confirm={pconfirm} />
                {:else}<PStatus {view} {devices} confirm={pconfirm} />{/if}
              {/key}
              {@render askBox()}
            </div>
          {/if}
        {/if}
      {:else if kind === "savepoints"}
        {@render pointsList()}
      {:else if kind === "saveimage"}
        <L6eSaveImage node={a.node} labPath={a.labPath} {setFoot} {onClose} />
      {:else if kind === "diskfiles"}
        <L6eDiskFiles target={{ node: a.node.id }} {labPath} confirm={pconfirm} {setGuard} />{@render askBox()}
      {/if}
      
      {#if !gone && kind === "snapshots"}
        <div class="take"><Field label="Name of a new snapshot (optional)" id="sn-name"><input id="sn-name" class="ds-input" bind:value={v} disabled={busy || taking} /></Field><button class="ds-btn primary" data-take disabled={busy || taking} onclick={takeSnap}>{busy || taking ? "Taking the snapshot" : "Take snapshot"}</button></div>
        {#if snaps?.length}
          <table class="ds-table"><thead><tr><th>Snapshot</th><th>Taken</th><th>Holds</th><th class="num">Size</th><td></td></tr></thead><tbody>
            {#each snaps as x (x.name)}{@const of = pointOf(x)}
              <tr data-snap={x.name}><td>{#if of}Part of save point{of.label ? ` ${of.label}` : ""}{:else}<b>{x.name}</b>{/if}</td><td class="muted">{when(x.created)}</td><td class="muted">{x.incomplete ? "Not finished" : x.kind === "empty" ? "Never started" : x.ram ? "Disk and memory" : "Disk"}</td><td class="num">{x.size_mb ? `${x.size_mb} MB` : "–"}</td>
                <td class="acts">{#if !x.incomplete}<button class="ds-btn s" onclick={() => restoreSnap(x)}>Restore</button>{/if}{#if !of}<button class="ds-btn s danger" data-delete onclick={() => deleteSnap(x)}>Delete</button>{/if}</td></tr>{/each}
          </tbody></table>
        {:else if snaps}<Empty text="No snapshots of this device yet." />{:else if !err}<Wait rows={3} />{/if}
      {:else if kind === "about"}
        <div class="word"><img class="lockup l" src="/brand/lockup-light.png" alt="twinax lab" width="280" height="130" /><img class="lockup d" src="/brand/lockup-dark.png" alt="twinax lab" width="280" height="130" /></div>
        <p><b>twinax lab{version ? ` ${version}` : ""}</b>, a network emulation platform.</p>
        <p class="muted">Apache License 2.0. <a href={LICENCES_URL} target="_blank" rel="noopener" data-licences>Third-party licences</a></p>
        <p class="muted" data-vendor-note>{VENDOR_NOTE[0]} {VENDOR_NOTE[1]}</p>
      {:else if kind === "natcloud"}<NatCloud {role} {lab} />
      {/if}
  </div>
  {/if}
</Dialog>

<style>
  .word ~ p { margin: 0; } .word { align-self: flex-start; }      /* the owner's whole logo, never the arch alone (12-24) */
  .lockup { width: 160px; height: auto; } .lockup.d { display: none; }
  :global(:root[data-theme="dark"]) .lockup.l { display: none; } :global(:root[data-theme="dark"]) .lockup.d { display: block; } a[data-licences] { color: var(--accent-text); text-decoration: underline; text-underline-offset: 2px; }
  /* the frame is ds/Dialog.svelte; this file styles only what goes inside it */
  .content { display: flex; flex-direction: column; gap: var(--sp-3); flex: 1; min-height: 0; } .content > :where(p) { margin: 0; }
  .sp { flex: 1; }
  .muted { color: var(--muted); }
  .in { width: 100%; height: var(--ctl-h); padding: 0 var(--sp-3); border: 1px solid var(--border-control); border-radius: var(--r-ctl); background: var(--panel); color: var(--text); font: var(--fs-md) var(--font-ui); }
  textarea.in { height: auto; padding: 10px 12px; }
  .grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: var(--sp-3) var(--sp-4); }
  .inside { display: flex; flex-direction: column; gap: var(--sp-4); padding-top: var(--sp-3); }
  .nets { list-style: none; margin: 0; padding: 0; } .nets .ds-btn { width: 100%; justify-content: flex-start; color: var(--text); }
  .gone { padding: var(--sp-5); } .newpoint { margin-bottom: var(--sp-3); }
  .small { font-size: var(--fs-xs); margin: 0; }
  .code { flex: 1; min-height: 420px; font: var(--fs-sm)/1.5 var(--font-mono); padding: var(--sp-3) var(--sp-5); border: 0; background: var(--panel-2); color: var(--text); resize: none; margin: 0; }
  .code:focus-visible { outline-offset: -2px; }       /* inside: the popup clips what is past its edge */
  .d0head { padding: var(--sp-2) var(--sp-5) 0; }
  .d0meta { display: flex; align-items: center; flex-wrap: wrap; gap: var(--sp-3); padding: var(--sp-2) var(--sp-5); }
  .d0meta .ds-btn { margin-left: auto; }
  .d0code { min-height: 320px; }                     /* the tabs and the source line take the rest: the limit line stays in view */
  .d0lim { margin: var(--sp-2) var(--sp-5) var(--sp-3); }
  p.over { color: var(--bad-text); font-weight: var(--fw-strong); }
  .getimg { display: flex; align-items: flex-start; gap: var(--sp-3); }
  .getimg p { margin: 0; line-height: 1.45; }
  .getok { display: flex; align-items: center; gap: var(--sp-2); }
  .ptabs { padding: var(--sp-1) var(--sp-5) 0; flex: none; }
  .ppad { padding: var(--sp-4) var(--sp-5); overflow: auto; }
  .symhead { padding: var(--sp-3) var(--sp-4); border-bottom: 1px solid var(--border); display: flex; align-items: center; gap: var(--sp-3); flex-wrap: wrap; flex: none; }
  .symgrid { flex: 1; overflow: auto; display: grid; grid-template-columns: repeat(auto-fill, minmax(104px, 1fr)); grid-auto-rows: max-content; gap: var(--sp-2); padding: var(--sp-3) var(--sp-4); align-content: start; }
  .symgrid button { position: relative; display: flex; flex-direction: column; align-items: center; gap: var(--sp-1); padding: var(--sp-3) var(--sp-1) var(--sp-2); border: 1px solid var(--border); border-radius: var(--r-box); background: var(--panel); cursor: pointer; }
  .symgrid button:hover { border-color: var(--accent); background: var(--panel-2); }
  .symgrid button.cur { border-color: var(--accent); background: var(--accent-soft); box-shadow: inset 0 0 0 1px var(--accent); }
  .symgrid span { font-size: var(--fs-xs); color: var(--muted); text-align: center; line-height: 1.2; word-break: break-word; }
  /* a drawing's Style dialog and the cable style (F8, F10): labels above, as every popup; a live preview on top */
  .sgrid { display: flex; flex-direction: column; align-items: flex-start; gap: var(--sp-3); } .sgrid > :global(.in:not(.num)) { align-self: stretch; }
  .sgrid .lbl { font: var(--fw-medium) var(--fs-sm) var(--font-ui); color: var(--muted); margin-bottom: calc(-1 * var(--sp-2)); }
  .sgrid .inline { display: flex; align-items: center; gap: var(--sp-2); flex-wrap: wrap; }
  .sgrid .num { width: 88px; }
  .sgrid .ta { height: auto; min-height: 64px; padding: var(--sp-2) var(--sp-3); resize: vertical; font-family: var(--font-ui); }
  .sgrid input[type="range"] { accent-color: var(--accent); }
  .sgrid .val { font-size: var(--fs-xs); color: var(--muted); font-variant-numeric: tabular-nums; }
  .sgrid input[type="color"] { width: 40px; height: var(--ctl-h-s); padding: 0; border: 1px solid var(--border-control); border-radius: var(--r-ctl); background: var(--panel); }
  .sgrid .ds-btn.on { background: var(--accent-soft); border-color: var(--accent); }
  .sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
  .preview, .dpreview { width: 100%; height: 96px; border: 1px solid var(--border); border-radius: var(--r-box); background: var(--canvas); }
  .preview text { font: var(--fw-strong) var(--fs-sm) var(--font-ui); }
  .dpreview svg { width: 100%; height: 100%; }
  .tprev { width: 100%; height: 100%; white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.3; }
  .tools { display: grid; grid-template-columns: repeat(3, 1fr); gap: var(--sp-2); }
  .tool { display: flex; flex-direction: column; align-items: center; gap: var(--sp-1); padding: var(--sp-3) var(--sp-2) var(--sp-2); border: 1px solid var(--border); border-radius: var(--r-box); background: var(--panel); color: var(--text); cursor: pointer; font: var(--fw-medium) var(--fs-sm) var(--font-ui); }
  .tool:hover, .tool:focus-visible { border-color: var(--accent); background: var(--panel-2); }
  .tool svg { width: 64px; height: 40px; fill: none; stroke: var(--muted); stroke-width: 2.5; }
  .take { display: flex; align-items: flex-start; gap: var(--sp-3); } .take > :global(.ds-field) { flex: 1; } .take .ds-btn { margin-top: var(--sp-5); }
  .acts { white-space: nowrap; text-align: right; } .acts .ds-btn + .ds-btn { margin-left: var(--sp-2); }
  .pnative { position: relative; flex: 1 1 auto; min-height: 220px; overflow: auto; }
</style>
