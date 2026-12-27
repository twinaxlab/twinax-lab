<script>
  // Images (look work 2026-12-19): every device image twinax can install, one row per product, filtered here so typing is
  // instant (the catalogue is fetched once, remembered, and prefetched on hover). Beside the list: the picked product, its
  // versions, and what can be done with each.
  import { onMount } from "svelte";
  import { get, post, request } from "../lib/api.js";
  import { again } from "../lib/again.js";
  import { lget, peek, escapeLayer, dur, jobReason } from "./kit.js";
  import { count, kindLabel } from "../lib/format.js";
  import { productName } from "../lib/catalog.js";
  import { fmtBytes } from "../lib/l6e.js";
  import { oneEach } from "../lib/admin.js";
  import { KIND_GLYPH, glyphIcon } from "../lib/glyphs.js";
  import Button from "../ds/Button.svelte";
  import Dialog from "../ds/Dialog.svelte";
  import Empty from "../ds/Empty.svelte";
  import Field from "../ds/Field.svelte";
  import Message from "../ds/Message.svelte";
  import Meter from "../ds/Meter.svelte";
  import Segmented from "../ds/Segmented.svelte";
  import Switch from "../ds/Switch.svelte";
  import Wait from "../ds/Wait.svelte";
  import Menu from "../Menu.svelte";
  import DeviceIcon from "../DeviceIcon.svelte";
  import L6eImageTools from "../L6eImageTools.svelte";
  import TypePick from "../TypePick.svelte";
  import { i_search as Search, i_download as Download, i_trash as Trash, i_upload as Upload, i_x as X, i_ellipsis as More, i_refresh_cw as Retry, i_container as Container, i_external_link as External } from "../lib/lucide.js";

  // installing, removing, adding and the image tools are the administrator's (store.py, l6e): others see what is here
  let { confirm: ask = (t, f) => f(), admin = true, say: tell = () => {}, onstart = () => {} } = $props();
  // while the popup's own confirmation is shown, Escape is the popup's (it cancels that question only, audit 12-02)
  let asking = false;
  const confirm = (text, fn) => { asking = true; ask(text, () => { asking = false; fn(); }, () => { asking = false; }); };
  const CAT = "/store/catalogue?q=&vendor=";
  let data = $state(peek(null, CAT) || null), jobs = $state(peek(null, "/store/jobs") || []), inst = $state(peek(null, "/images") || []);
  let q = $state(""), vendor = $state(""), only = $state("all"), cat = $state(""), open = $state(null);
  let hubQ = $state(""), hub = $state(null), hubBusy = $state(false);
  let uploadOpen = $state(false), uploadFiles = $state([]), uploadKind = $state("qemu"), uploadName = $state(""), uploadTemplate = $state(""), uploadTemplates = $state([]);
  let uploadReplace = $state(false), uploadBusy = $state(false), uploadId = $state(""), uploadBytes = $state(0), uploadRate = $state(0), uploadError = $state("");
  let uploadCancelRequested = false;
  let uploadExpect = $state(null);           // filled from an image source's entry: {files: [{file, md5, size, dest}], vendor}
  let l6eOpen = $state("");                  // Shrink or Disk files of an installed image (lane L6e): its own popup is open
  let addOpen = $state(null), dragging = $state(false), uploadDrop = $state(false), toolDrop = $state(false);
  let uploadInput = $state(null), toolInput = $state(null);
  // a drop zone is also a button: a click, Enter or Space opens the file picker (Tab reaches it)
  const picker = (input, busy) => ({ onclick: () => !busy && input?.click(),
    onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); if (!busy) input?.click(); } } });
  const KIND = [{ value: "qemu", label: "Disk" }, { value: "iol", label: "IOL" }, { value: "dynamips", label: "Dynamips" }, { value: "docker", label: "Container" }];
  const catCount = $derived(Object.fromEntries((data?.categories || []).map((c) => [c, (data?.products || []).filter((p) => p.category === c).length])));
  const current = $derived(open ? shown.find((p) => p.key + "|" + p.type === open) || null : null);
  function onDropStore(e) {
    e.preventDefault(); dragging = false;
    const files = [...(e.dataTransfer?.files || [])];
    if (files.length && admin) { openUpload(); takeFiles(files); }
  }
  // row 22: what the store says goes to the app's one message queue (a fault stays until it is closed), not a timer of its own
  const say = (m) => tell(m.text, !!m.bad);

  // F75: the server says whether its index of downloadable images was read. When it was not, or when the store could
  // not be read at all (no answer kept), the store says so, keeps the last good list (marked with its age) and asks
  // again by itself, waiting longer after each failure (10 s to 5 min).
  let catErr = $state("");
  async function loadCat() {
    try { data = await lget(null, CAT); catErr = ""; }
    catch (e) { catErr = e.message || "no answer"; if (data) say({ bad: true, text: e.message }); }
  }
  const sourceOf = (d, err) => d?.source || (err && !d ? { state: "unavailable", message: `The image store could not be read. ${err}` } : { state: "complete" });
  const source = $derived(sourceOf(data, catErr));
  const down = (s) => s.state === "stale" || s.state === "unavailable";
  const indexDown = $derived(down(source));
  let backoff = 10000, retryTimer = null, retrying = $state(false);
  async function retryIndex(manual = false) {
    clearTimeout(retryTimer); retryTimer = null; retrying = true;
    await loadCat(); retrying = false;
    if (down(sourceOf(data, catErr))) {
      if (!manual) backoff = Math.min(backoff * 2, 300000);
      retryTimer = setTimeout(() => retryIndex(), backoff);
    } else backoff = 10000;
  }
  $effect(() => { if (indexDown && !retryTimer) retryTimer = setTimeout(() => retryIndex(), backoff); });
  const indexAge = (t) => new Date(t * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
  async function tick() {
    try {
      const was = jobs.some((j) => j.running);
      [jobs, inst] = await Promise.all([lget(null, "/store/jobs"), lget(null, "/images")]);
      if (was || jobs.some((j) => j.running)) loadCat();          // a download finished or is running: refresh install states
    } catch (e) { /* keep last */ }
  }
  onMount(() => {
    try { q = sessionStorage.getItem("twinax.findimage") || ""; sessionStorage.removeItem("twinax.findimage"); } catch (e) { /* unfiltered */ }
    loadCat(); tick(); const t = setInterval(tick, 3000);
    const key = (e) => {
      if (e.key !== "Escape") return;
      const layer = escapeLayer({ asking, toolOpen: toolOpen || l6eOpen, uploadOpen, addOpen: !!addOpen, open });
      if (layer === "add") addOpen = null; else if (layer === "product") open = null; else return;
      e.preventDefault(); e.stopImmediatePropagation();               // close the inner layer, not the whole store
    };
    window.addEventListener("keydown", key, true);
    return () => { clearInterval(t); clearTimeout(retryTimer); window.removeEventListener("keydown", key, true); };
  });

  async function openUpload(pre = null) {
    if (!Array.isArray(pre?.files)) pre = null;            // only a source's entry fills it (a click's event is not one)
    if (!pre && uploadExpect) { uploadFiles = []; uploadName = ""; uploadTemplate = ""; uploadKind = "qemu"; uploadReplace = false; }   // an entry's fill never carries over
    uploadOpen = true; uploadError = ""; uploadExpect = pre;
    if (pre) { uploadFiles = []; uploadKind = pre.type; uploadName = pre.version; uploadTemplate = pre.template; uploadReplace = false; }
    try {
      const r = await get("/manage/templates");
      uploadTemplates = r.templates || [];
      uploadTemplates = uploadTemplates.filter((t) => t.name && t.name !== "*");
    } catch (e) { uploadError = e.message; }
  }
  const lower = (f) => f.file.name.toLowerCase();
  const isIso = (f) => /\.iso$/.test(lower(f));
  const converts = (f) => /\.(img|vmdk|raw|vdi|vhd|vhdx|ova)$/.test(lower(f));   // the server converts them (second pass P-33)
  function chooseUploadFile(e) { takeFiles([...(e.currentTarget.files || [])]); }
  function takeFiles(picked) {
    uploadFiles = picked.map((file) => ({ file, dest: "", sha: "" }));
    if (!picked.length || uploadExpect) return;              // a source's entry: its name, kind and type stay
    const n = picked[0].name.toLowerCase();
    // Cisco names a Dynamips router's image .bin too (Duet F-206)
    uploadKind = /^c(1710|3725|7200)[-.].*\.bin$/.test(n) ? "dynamips" : /\.(qcow2|img|vmdk|raw|iso|vdi|vhd|vhdx|ova)$/.test(n) ? "qemu" : /\.bin$/.test(n) ? "iol" : /\.image$/.test(n) ? "dynamips" : /\.(tar|tar\.gz|tgz)$/.test(n) ? "docker" : uploadKind;
    uploadName = picked[0].name.replace(/\.(qcow2|img|vmdk|raw|iso|vdi|vhdx|vhd|ova|bin|image|tar\.gz|tar|tgz)$/i, "").replace(/[^A-Za-z0-9._+-]/g, "-").replace(/^[-.]+/, "");
  }
  const uploadRequest = (path, options = {}) => request("/api/twinax" + path, options);   // the one request layer (F25)
  const totalSize = $derived(uploadFiles.reduce((a, f) => a + f.file.size, 0));
  const shaBad = (f) => f.sha.trim() !== "" && !/^[0-9a-fA-F]{64}$/.test(f.sha.trim());
  // the entry's file for a chosen one: by its name, else the only one
  const expected = (f) => uploadExpect?.files.find((x) => x.file === f.file.name) || (uploadExpect?.files.length === 1 && uploadFiles.length === 1 ? uploadExpect.files[0] : null);
  const notSame = $derived(uploadExpect ? uploadFiles.map((f) => [f, expected(f)]).find(([f, x]) => !x || x.size !== f.file.size) : null);
  // a whole upload the server would not place yet (its name was taken meanwhile): kept, so it is never sent twice (Duet B-605)
  let uploadKept = null, uploadMore = $state(false);
  const uploadSame = () => JSON.stringify([uploadKind, uploadName, uploadTemplate, uploadFiles.map((f) => [f.file.name, f.file.size, f.dest, f.sha])]);
  async function dropKept() {
    const k = uploadKept; uploadKept = null;
    if (k) try { await post("/store/upload/cancel", { id: k.id }); } catch (_) {}
  }
  async function sendUpload() {
    if (!uploadFiles.length || uploadBusy) return;
    if (uploadKept && uploadKept.same !== uploadSame()) await dropKept();
    uploadBusy = true; uploadError = ""; uploadCancelRequested = false; uploadBytes = 0; uploadRate = 0;
    const startedAt = Date.now();
    let whole = false;
    try {
      if (uploadKept) { uploadId = uploadKept.id; uploadKept = null; whole = true; uploadBytes = totalSize; }
      const qemu = uploadKind === "qemu";
      // vios-15.9.3M8.qcow2 for the type vios: the server puts the type in front itself (final audit, agy F-30)
      const pre = `${uploadTemplate}-`, upName = qemu && uploadName.startsWith(pre) && uploadName.length > pre.length ? uploadName.slice(pre.length) : uploadName;
      const started = whole ? { id: uploadId } : await post("/store/upload/start", { kind: uploadKind, name: upName, template: qemu ? uploadTemplate : undefined, replace: uploadReplace,
        files: uploadFiles.map((f) => ({ filename: f.file.name, size: f.file.size, sha256: f.sha.trim() || undefined, md5: expected(f)?.md5,
                                         dest: qemu && !isIso(f) && (f.dest.trim() || expected(f)?.dest) ? f.dest.trim() || expected(f).dest : undefined })) });
      uploadId = started.id;
      let before = 0;
      for (let i = 0; !whole && i < uploadFiles.length; i++) {
        const file = uploadFiles[i].file;
        for (let offset = 0; offset < file.size; offset += 32 * 1024 * 1024) {
          if (uploadCancelRequested) throw new Error("Upload cancelled");
          const chunk = file.slice(offset, Math.min(offset + 32 * 1024 * 1024, file.size));
          await again(() => uploadRequest(`/store/upload/chunk?id=${encodeURIComponent(uploadId)}&file=${i}&offset=${offset}`, {
            method: "PUT", headers: { "Content-Type": "application/octet-stream" }, body: chunk
          }), { stop: () => uploadCancelRequested });
          uploadBytes = before + offset + chunk.size;
          uploadRate = uploadBytes / Math.max(0.001, (Date.now() - startedAt) / 1000);
        }
        before += file.size;
      }
      if (uploadCancelRequested) throw new Error("Upload cancelled");
      whole = true;
      const result = await post("/store/upload/finish", { id: uploadId, replace: uploadReplace });
      uploadId = "";
      uploadBusy = false;
      uploadOpen = false;
      say({ text: `Installing ${result.name}` });
      onstart(); tick();                              // the page may be left by now: the lab follows it (Duet C-207)
    } catch (e) {
      uploadError = e.message;
      if (e.code === 409) uploadMore = true;                       // Replace is under Advanced
      if (uploadId && whole && e.code === 409 && !uploadCancelRequested) {
        uploadKept = { id: uploadId, same: uploadSame() }; uploadId = "";
      } else if (uploadId) {
        try { await post("/store/upload/cancel", { id: uploadId }); } catch (_) {}
        uploadId = "";
      }
      uploadBusy = false;
    }
  }
  async function cancelUpload() {
    uploadOpen = false;
    dropKept();
    if (!uploadBusy) return;
    uploadCancelRequested = true;
    if (uploadId) {
      try { await post("/store/upload/cancel", { id: uploadId }); } catch (_) {}
      uploadId = "";
    }
  }
  const uploadPct = $derived(totalSize ? Math.min(100, Math.round(uploadBytes * 100 / totalSize)) : 0);
  const uploadSpeed = $derived(uploadRate ? `${fmtBytes(uploadRate)} a second` : "Starting");
  const uploadEta = $derived(uploadRate ? `, ${dur(Math.ceil((totalSize - uploadBytes) / uploadRate))} left` : "");

  // template YAML and icon import (admin)
  let toolVersions = $state(null);          // an appliance file's versions once its device type is made
  let toolOpen = $state(""), toolName = $state(""), toolText = $state(""), toolData = $state(""), toolReplace = $state(false), toolBusy = $state(false), toolError = $state(""), icons = $state([]);
  // registry sign-ins: a private registry's images are pulled with them (audit 12-13, BD3-05); the password never comes back
  let logins = $state([]), lHost = $state(""), lUser = $state(""), lPass = $state("");
  async function openTool(kind) {
    toolOpen = kind; toolName = ""; toolText = ""; toolData = ""; toolReplace = false; toolError = ""; toolVersions = null;
    if (kind === "icon") { try { icons = await get("/store/icons"); } catch (e) { toolError = e.message; } }
    if (kind === "login") { lHost = ""; lUser = ""; lPass = ""; try { logins = (await get("/store/registry/logins")).logins; } catch (e) { toolError = e.message; } }
  }
  async function saveLogin(body) {
    toolBusy = true; toolError = "";
    try { logins = (await post("/store/registry/login", body)).logins; if (!body.forget) { lHost = ""; lUser = ""; lPass = ""; } }
    catch (e) { toolError = e.message; } finally { toolBusy = false; }
  }
  async function toolFile(e) { await takeTool(e.currentTarget.files?.[0]); }
  async function takeTool(f) {
    if (!f) return;
    toolName = f.name.replace(/\.[^.]+$/, "").replace(/[^A-Za-z0-9_-]/g, toolOpen === "template" ? "" : "-");
    if (toolOpen === "template") { toolName = toolName.toLowerCase().replace(/^[^a-z]+/, "").slice(0, 31); toolText = await f.text(); toolData = f.name; toolVersions = null; }
    else {
      const bytes = new Uint8Array(await f.arrayBuffer());
      let bin = ""; for (let i = 0; i < bytes.length; i += 8192) bin += String.fromCharCode(...bytes.subarray(i, i + 8192));
      toolData = btoa(bin); toolText = /\.svg$/i.test(f.name) ? ".svg" : ".png";
    }
  }
  async function sendTool() {
    toolBusy = true; toolError = "";
    try {
      if (toolOpen === "template" && appliance) {        // its settings make the type; its images are got in the same dialog
        const r = await post("/store/sources/type", { text: toolText, replace: toolReplace });
        say({ text: r.added ? `Added the device type ${r.name}` : `The device type ${r.name} is already here` }); toolVersions = r.versions.map((v) => ({ ...v, template: r.name })); loadCat();
      } else if (toolOpen === "template") {
        const r = await post("/manage/templates/import", { name: toolName, yaml: toolText, replace: toolReplace });
        say({ text: `${r.replaced ? "Replaced" : "Imported"} the device type ${r.name}` }); toolOpen = "";
      } else {
        const r = await post("/store/icon", { name: toolName + toolText, data: toolData, replace: toolReplace });
        say({ text: `${r.name} saved` }); icons = await get("/store/icons"); toolData = ""; toolName = "";
      }
    } catch (e) { toolError = e.message; }
    toolBusy = false;
  }
  const appliance = $derived(toolOpen === "template" && /\.gns3a$/i.test(toolData));
  async function getVersion(v) {
    if (v.how === "vendor") { toolOpen = ""; openUpload({ type: v.type, template: v.template, version: v.version, files: v.files, vendor: v.vendor_url }); return; }
    try { const r = await post("/store/sources/get", { id: v.id }); say({ text: `Downloading ${r.name}` }); tick(); } catch (e) { toolError = e.message; }
  }
  async function dropIcon(name) {
    confirm(`Delete the symbol ${name}? Devices that show it fall back to the symbol of their type.`, async () => {
      try { await post("/store/icon/delete", { name }); icons = await get("/store/icons"); } catch (e) { toolError = e.message; }
    });
  }

  // same matching as the server: every word in vendor + product, else versions whose name has them all
  const shown = $derived.by(() => {
    if (!data) return [];
    const words = q.toLowerCase().split(/\s+/).filter(Boolean);
    const out = [];
    for (const p of data.products) {
      if (cat && p.category !== cat) continue;
      if (vendor && p.vendor !== vendor) continue;
      const text = `${p.vendor} ${p.product} ${productName(p.product)}`.toLowerCase();    // typed by the name shown or by the server's
      let vs = oneEach(p.versions);
      if (only === "installed") vs = vs.filter((v) => v.installed);
      if (words.length && !words.every((w) => text.includes(w))) vs = vs.filter((v) => words.every((w) => `${text} ${v.name.toLowerCase()}`.includes(w)));
      if (vs.length) out.push({ ...p, versions: vs, installed: vs.filter((v) => v.installed).length });
    }
    return out;
  });
  // draw what fits on screen first, the rest over the next frames (216 cards at once cost ~60 ms before anything shows)
  let limit = $state(36);
  $effect(() => {
    shown.length;
    limit = 36;
    let raf = requestAnimationFrame(function more() { if (limit < shown.length) { limit += 60; raf = requestAnimationFrame(more); } });
    return () => cancelAnimationFrame(raf);
  });
  const removable = (p, v) => !v.readonly && ["qemu", "docker", "iol", "dynamips"].includes(p.type);
  const memText = (mb) => (mb % 1024 ? `${mb} MB` : `${mb / 1024} GB`);   // a definition's memory, in MB
  const takes = (d) => [d.cpu && `${d.cpu} ${d.cpu > 1 ? "CPUs" : "CPU"}`, d.ram && `${memText(d.ram)} of memory`].filter(Boolean).join(" and ");
  const sizeOf = (v) => (v.bytes != null ? fmtBytes(v.bytes) : v.size || "");
  const status = (p) => { const j = p.versions.map(job).find(Boolean); return j ? `Downloading ${pct(j)} %` : p.installed ? (p.versions.length > 1 ? `${p.installed} installed` : "Installed") : ""; };
  const job = (v) => jobs.find((j) => j.running && j.name === v.name);
  const pct = (j) => j.percent ?? (j.total_mb && j.done_mb != null ? Math.min(99, Math.round((100 * j.done_mb) / j.total_mb)) : 5);
  const recent = $derived(jobs.filter((j) => j.running || !j.ok || j.seconds < 30).slice(0, 5));
  const gb = $derived(fmtBytes(inst.reduce((a, i) => a + (i.mb || 0), 0) * 1048576));

  const fromSource = (v, type) => ({ type, template: v.template, version: v.version_name, files: v.files, vendor: v.vendor_url });
  async function install(p, v) {
    if (v.source && v.how === "vendor") { openUpload(fromSource(v, p.type)); return; }
    try {
      const r = p.type === "docker" ? await post("/store/docker/pull", { image: v.id }) : v.source ? await post("/store/sources/get", { id: v.id }) : await post("/store/pull", { type: p.type, id: v.id });
      say({ text: `Installing ${r.name}` }); tick();
    } catch (e) { say({ bad: true, text: e.message }); }
  }
  const remove = (p, v) => confirm(`Remove ${v.name}? Devices using this image will not start until it is installed again.`, async () => {
    try {
      if (p.type === "docker") await post("/store/docker/remove", { image: v.name }); else await post("/images/delete", { type: p.type, name: v.name });
      say({ text: `Removed ${v.name}` }); loadCat(); tick();
    } catch (e) { say({ bad: true, text: e.message }); }
  });
  // a conversion that failed keeps the uploaded files: finished without sending them again, or their space given back
  async function finishKept(j, how) {
    try { await post(`/store/upload/${how}`, { id: j.again }); } catch (e) { say({ bad: true, text: e.message }); }
    tick();
  }
  async function addType(v) {
    try { const r = await post("/store/sources/type", { id: v.id }); say({ text: `Added the device type ${r.name}` }); loadCat(); }
    catch (e) { say({ bad: true, text: e.message }); }
  }
  async function hubSearch() {
    if (!hubQ.trim()) return;
    hubBusy = true;
    try { hub = await get(`/store/docker/search?q=${encodeURIComponent(hubQ.trim())}`); } catch (e) { say({ bad: true, text: e.message }); hub = []; }
    hubBusy = false;
  }
  const hubInstall = async (name) => { try { const r = await post("/store/docker/pull", { image: name.includes(":") ? name : `${name}:latest` }); say({ text: `Downloading ${r.name}` }); tick(); } catch (e) { say({ bad: true, text: e.message }); } };
  const mayUpload = $derived(uploadFiles.length && uploadName && !uploadFiles.some(shaBad) && (uploadKind !== "qemu" || uploadTemplate) && !notSame);
  const why = $derived(!uploadFiles.length ? "Choose a file first" : !uploadName ? "Give the image a name" : uploadKind === "qemu" && !uploadTemplate ? "Choose the device type" : uploadFiles.some(shaBad) ? "A checksum is 64 letters and digits" : notSame ? "This is not the file the list names" : "");
  const tool = (id, label, icon, group = 1) => ({ id, label, icon, group, enabled: () => true, run: () => openTool(id) });
  const TOOLS = [tool("template", "Import a device type", "file-pen"), tool("icon", "Your own device symbols", "image"), tool("login", "Private registries", "lock")];
  const moreTools = (e) => { e.stopPropagation(); const r = e.currentTarget.getBoundingClientRect(); addOpen = addOpen ? null : { x: r.right - 250, y: r.bottom + 4 }; };
  const TOOL_TITLE = { template: "Import a device type", icon: "Your own device symbols", login: "Private registries" };
</script>

<svelte:document onpointerdown={(e) => { if (addOpen && !e.target.closest?.("[data-menu], [data-store-more]")) addOpen = null; }} />

<div class="store" role="presentation" ondragover={(e) => { if (admin && e.dataTransfer?.types?.includes("Files")) { e.preventDefault(); dragging = true; } }}
     ondragleave={(e) => { if (!e.currentTarget.contains(e.relatedTarget)) dragging = false; }} ondrop={onDropStore}>
  <div class="list">
    <div class="bar">
      <label class="ds-find search"><Search size={16} /><input type="search" bind:value={q} placeholder="Find an image" aria-label="Find an image by product, vendor or version" /></label>
      <select class="ds-select" bind:value={vendor} aria-label="Vendor"><option value="">All vendors</option>{#each data?.vendors || [] as v}<option>{v}</option>{/each}</select>
      <Segmented label="Which images" bind:value={only} options={[{ value: "all", label: "All" }, { value: "installed", label: "Installed" }]} />
      <span class="sp"></span>
      <span class="muted">{inst.length} installed, {gb}</span>
      {#if admin}<Button variant="primary" data-store-upload onclick={() => openUpload()}><Upload size={16} />Add an image</Button>
      <button class="ds-btn icon" data-store-more aria-label="More" title="More" aria-haspopup="menu" aria-expanded={!!addOpen} onclick={moreTools}><More size={16} /></button>{/if}
    </div>
    <div class="kinds" role="group" aria-label="Kind">
      <button class="ds-btn quiet s" aria-pressed={!cat} onclick={() => (cat = "")}>Everything <i>{data?.products?.length ?? ""}</i></button>
      {#each data?.categories || [] as c}<button class="ds-btn quiet s" aria-pressed={c === cat} data-kind={c} onclick={() => (cat = c)}>{c} <i>{catCount[c]}</i></button>{/each}
    </div>
    {#if source.state === "none"}<div class="note"><Message data-store-nosource>{source.message || "No download source is set up. Upload images with Add an image."}</Message></div>{/if}
    {#if indexDown}<div class="note"><Message tone="warn" data-store-source={source.state}>{source.message}{source.state === "stale" && source.at ? ` The list is from ${indexAge(source.at)}.` : ""} <Button size="s" disabled={retrying} onclick={() => retryIndex(true)}><Retry size={16} />{retrying ? "Asking" : "Retry"}</Button></Message></div>{/if}
    {#if recent.length}
      <section class="note jobs" aria-label="Downloads">
        {#each recent as j (j.job)}
          {#if j.running}<Meter label={j.name} value={pct(j)} />
          {:else if j.ok}<Message tone="ok">{j.name} is installed.</Message>
          {:else}<Message tone="bad" details={j.last || ""}>{j.name} was not installed. {jobReason(j.last)}
            {#if j.again && admin}<Button size="s" data-again onclick={() => finishKept(j, "finish")}>Try again</Button><Button size="s" onclick={() => finishKept(j, "cancel")}>Delete the upload</Button>{/if}</Message>{/if}
        {/each}
      </section>
    {/if}
    {#if cat === "Containers" && admin}
      <form class="hub" onsubmit={(e) => { e.preventDefault(); hubSearch(); }}>
        <Container size={20} /><label class="ds-find"><Search size={16} /><input type="search" bind:value={hubQ} placeholder="Search Docker Hub, or ghcr.io/owner/image" aria-label="Search Docker Hub, or name an image of any registry" /></label>
        <Button type="submit" disabled={hubBusy || !hubQ.trim()}>{hubBusy ? "Searching" : "Search"}</Button>
        {#if hub}<Button variant="quiet" onclick={() => (hub = null)}>Close the results</Button>{/if}
      </form>
    {/if}
    <div class="rows">
      {#if cat === "Containers" && hub}
        <table class="ds-table" data-hub><thead><tr><th>{hub.some((i) => i.registry) ? "From its registry" : "On Docker Hub"}</th><th class="num">Stars</th><td></td></tr></thead>
          <tbody>{#each hub as i (i.name)}<tr><td><b>{i.name}</b>{#if i.official} <span class="muted">Official</span>{/if}<div class="muted">{i.description || ""}</div></td><td class="num">{i.registry ? "" : i.stars}</td><td class="num"><Button size="s" onclick={() => hubInstall(i.name)}><Download size={16} />Install</Button></td></tr>
            {:else}<tr><td colspan="3" class="muted">Nothing found on Docker Hub.</td></tr>{/each}</tbody></table>
      {/if}
      {#if shown.length}
        <table class="ds-table">
          <thead><tr><th>Image</th><th>Kind</th><th class="num">Versions</th><th>State</th><th><span class="sr">Install</span></th></tr></thead>
          <tbody>
            {#each shown.slice(0, limit) as p (p.key + "|" + p.type)}
              {@const id = p.key + "|" + p.type}{@const one = p.versions.length === 1 ? p.versions[0] : null}
              <tr data-image={p.key} class:on={open === id} onclick={() => (open = open === id ? null : id)}>
                <td><button class="ds-name" onclick={(e) => { e.stopPropagation(); open = open === id ? null : id; }}><DeviceIcon name={glyphIcon(KIND_GLYPH[p.category])} size={24} /><span class="pname">{productName(p.product)}{#if !p.product.startsWith(p.vendor) && p.vendor !== "Other"}<small>{p.vendor}</small>{/if}</span></button></td>
                <td class="muted">{p.category}</td><td class="num">{p.versions.length}</td><td class="state" class:muted={!p.installed}>{status(p)}</td>
                <td class="num">{#if admin && one && !one.installed && one.id != null && p.addable !== false && !job(one)}<Button size="s" onclick={(e) => { e.stopPropagation(); install(p, one); }}><Download size={16} />Install</Button>{/if}</td>
              </tr>
            {/each}
          </tbody>
        </table>
      {:else if data || catErr}<div class="none"><Empty text={!data ? "The image store could not be read." : only === "installed" && !q ? "No image of this kind is installed." : "Nothing matches."} action={q || cat || vendor ? "Show everything" : ""} onaction={() => { q = ""; cat = ""; vendor = ""; only = "all"; }} /></div>
      {:else}<Wait rows={10} />{/if}
    </div>
  </div>
  {#if current}
    <aside class="detail" data-store-detail aria-label={productName(current.product)}>
      <header><DeviceIcon name={glyphIcon(KIND_GLYPH[current.category])} size={40} /><div class="dt"><h2>{productName(current.product)}</h2><span class="muted">{current.vendor === "Other" ? "" : `${current.vendor}, `}{current.category}, {kindLabel(current.type)}</span></div>
        <button class="ds-btn quiet icon s" title="Close" aria-label="Close" onclick={() => (open = null)}><X size={16} /></button></header>
      {#if current.device && (current.device.cpu || current.device.ram)}<p class="muted" data-needs>This image is one part of a {current.device.name} device. With one of each part, the device takes {takes(current.device)}.</p>
      {:else if !current.device && (current.cpu || current.ram)}<p class="muted" data-needs>Each device takes {takes(current)}.</p>{/if}
      {#if current.addable === false}<Message tone="warn">{current.versions.some((v) => v.settings) ? "No device type for it yet: add one from its settings." : "twinax cannot run this image yet. No lab can use it."}</Message>{/if}
      {#if !admin}<p class="muted">Only an administrator installs or removes images.</p>{/if}
      <ul>
        {#each current.versions as v, vi (vi + "|" + v.name)}
          {@const j = job(v)}
          <li class="ver" data-version={v.name}>
            <div class="v"><b>{v.version}</b><span class="muted">{[v.installed && "Installed", v.tested && "Tested", sizeOf(v)].filter(Boolean).join(", ")}</span></div>
            {#if v.name !== v.version && current.type !== "docker"}<span class="muted full">{v.name}</span>{/if}
            {#if v.how === "vendor" && !v.installed}<span class="muted full" data-vendor-files>From its vendor: {v.files.map((f) => f.file).join(", ")}</span>{/if}
            {#if j}<Meter label="Downloading" value={pct(j)} />
            {:else if v.bad_name}<Message tone="warn" details={v.bad_name} data-bad-name>No device can use this image under its name: rename it on the server.</Message>
            {:else if !admin}
            {:else if v.installed ? current.type === "qemu" || removable(current, v) || v.readonly : v.id != null && (current.addable !== false || v.settings)}<div class="acts">
              {#if v.installed}
                {#if current.type === "qemu"}<L6eImageTools name={v.name} onopen={(o) => (l6eOpen = o)} {confirm} />{/if}
                {#if removable(current, v)}<button class="ds-btn s danger" data-remove onclick={() => remove(current, v)}><Trash size={16} />Remove</button>
                {:else if v.readonly}<span class="muted" data-readonly>Kept: not installed through twinax</span>{/if}
              {:else if current.addable === false}<Button size="s" data-add-type onclick={() => addType(v)}>Add as a device type</Button>
              {:else if v.how === "vendor"}{#if v.vendor_url}<a class="ds-btn s" data-vendor href={v.vendor_url} target="_blank" rel="noopener noreferrer"><External size={16} />Get it from the vendor</a>{/if}
                <Button size="s" data-upload onclick={() => openUpload(fromSource(v, current.type))}><Upload size={16} />Upload</Button>
              {:else}<Button size="s" data-install onclick={() => install(current, v)}><Download size={16} />Install</Button>{/if}
            </div>{/if}
          </li>
        {/each}
      </ul>
    </aside>
  {/if}
  {#if dragging}<div class="dropall"><Upload size={32} /><b>Drop the files to add an image</b></div>{/if}
</div>
{#if addOpen}<Menu items={TOOLS} x={addOpen.x} y={addOpen.y} fixed onDone={() => (addOpen = null)} />{/if}

{#snippet zone(title, sub, hot, setHot, busy, input, filled, take)}
  <div class="drop" class:hot class:filled role="button" tabindex="0" aria-disabled={busy} {...picker(input, busy)} ondragover={(e) => { e.preventDefault(); setHot(true); }} ondragleave={() => setHot(false)}
       ondrop={(e) => { e.preventDefault(); e.stopPropagation(); setHot(false); if (!busy) take([...(e.dataTransfer?.files || [])]); }}><Upload size={20} /><b>{title}</b><small>{sub}</small></div>
{/snippet}

{#if uploadOpen}
  <!-- the one popup (F48). While an upload runs, Escape and an outside click do nothing: only "Cancel upload" stops it -->
  <Dialog open title="Add an image" size="m" data-dialog="upload" canClose={() => !uploadBusy} onclose={cancelUpload}>
    <div class="sheet">
      {#if uploadError}<Message tone="bad">{uploadError}</Message>{/if}
      {#if uploadExpect}<Message data-expect>Upload {uploadExpect.files.map((f) => `${f.file} (${fmtBytes(f.size)})`).join(", ")}{#if uploadExpect.vendor}, from <a href={uploadExpect.vendor} target="_blank" rel="noopener noreferrer">its vendor</a>{/if}. twinax checks it against the list's checksum.</Message>
        {#if notSame}<Message tone="warn">{notSame[0].file.name} is not the file the list names{notSame[1] ? `: it is ${fmtBytes(notSame[0].file.size)}, the list says ${fmtBytes(notSame[1].size)}` : ""}.</Message>{/if}{/if}
      <input bind:this={uploadInput} type="file" multiple hidden accept=".qcow2,.img,.iso,.vmdk,.raw,.vdi,.vhd,.vhdx,.ova,.bin,.image,.tar,.gz,.tgz" onchange={chooseUploadFile} />
      {@render zone(uploadFiles.length ? uploadFiles.map((f) => f.file.name).join(", ") : "Choose the image file", uploadFiles.length ? `${fmtBytes(totalSize)}. Click to choose another.` : "Drop it here, or click. Several disks of one image go together.", uploadDrop, (v) => (uploadDrop = v), uploadBusy, uploadInput, uploadFiles.length > 0, takeFiles)}
      <Field label="Image name" id="up-name"><input id="up-name" class="ds-input" bind:value={uploadName} disabled={uploadBusy} maxlength="121" /></Field>
      {#if uploadKind === "qemu"}<TypePick label="Device type" types={uploadTemplates.filter((t) => t.type === "qemu")} bind:value={uploadTemplate} disabled={uploadBusy} />{/if}
      <details class="ds-details more" bind:open={uploadMore}><summary>Advanced</summary>
        <div class="ds-field"><span>File kind</span><Segmented label="File kind" bind:value={uploadKind} options={KIND} /></div>
        {#each uploadFiles as f, i}
          {@const other = uploadKind === "qemu" && isIso(f) ? "Kept as a CD." : converts(f) ? "Converted to twinax's own disk format on the server." : ""}
          <div class="frow"><b class="full" title={f.file.name}>{f.file.name}</b>{#if other}<span class="muted full">{other}</span>{/if}
            {#if uploadKind === "qemu" && !isIso(f)}<Field label="Disk name" id="up-d{i}" hint="Left empty: its own name when that is a disk's, else the device type's."><input id="up-d{i}" class="ds-input" bind:value={f.dest} disabled={uploadBusy} placeholder="hda.qcow2" /></Field>{/if}
            <Field label="Checksum (SHA-256)" id="up-s{i}" error={shaBad(f) ? "64 letters and digits" : ""}><input id="up-s{i}" class="ds-input" bind:value={f.sha} disabled={uploadBusy} /></Field></div>
        {/each}
        <Switch bind:checked={uploadReplace} disabled={uploadBusy} label="Replace an image that has the same name" />
      </details>
      {#if uploadBusy}<Meter label="Uploading" value={uploadPct} detail="{fmtBytes(uploadBytes)} of {fmtBytes(totalSize)}, {uploadSpeed}{uploadEta}" />{/if}
    </div>
    {#snippet footer()}
      <button class="ds-btn" onclick={cancelUpload}>{uploadBusy ? "Cancel upload" : "Cancel"}</button>
      <button class="ds-btn primary" data-ok disabled={uploadBusy || !mayUpload} title={uploadBusy ? "" : why} onclick={sendUpload}>{uploadBusy ? "Uploading" : "Upload"}</button>
    {/snippet}
  </Dialog>
{/if}
{#if toolOpen}
  <Dialog open title={TOOL_TITLE[toolOpen]} size="m" data-dialog={toolOpen === "login" ? "store-logins" : "store-tool"} canClose={() => !toolBusy} onclose={() => (toolOpen = "")}>
    <div class="sheet">
      {#if toolError}<Message tone="bad">{toolError}</Message>{/if}
      {#if toolOpen === "login"}
        {#if logins.length}
          <table class="ds-table"><thead><tr><th>Registry</th><th>User</th><td></td></tr></thead><tbody>
            {#each logins as l (l.host)}<tr><td><b>{l.host}</b></td><td>{l.user}</td><td class="num"><button class="ds-btn s danger" disabled={toolBusy} onclick={() => saveLogin({ host: l.host, forget: true })}><Trash size={16} />Remove</button></td></tr>{/each}
          </tbody></table>
        {:else}<Empty text="No private registry yet." />{/if}
        <Field label="Registry" id="lg-host"><input id="lg-host" class="ds-input" bind:value={lHost} placeholder="ghcr.io" disabled={toolBusy} maxlength="200" /></Field>
        <Field label="User" id="lg-user"><input id="lg-user" class="ds-input" bind:value={lUser} autocomplete="off" disabled={toolBusy} maxlength="200" /></Field>
        <Field label="Password or token" id="lg-pass"><input id="lg-pass" class="ds-input" type="password" bind:value={lPass} autocomplete="new-password" disabled={toolBusy} maxlength="4096" /></Field>
      {:else}
        <input bind:this={toolInput} type="file" hidden accept={toolOpen === "template" ? ".yml,.yaml,.gns3a" : ".png,.svg"} onchange={toolFile} />
        {@render zone(toolData ? (toolOpen === "template" ? toolData : "Choose another file") : toolOpen === "template" ? "Choose a device type file" : "Choose a picture", toolOpen === "template" ? "Drop it here, or click: a device type file (.yml) or an appliance file." : "PNG or SVG, up to 512 KB.", toolDrop, (v) => (toolDrop = v), toolBusy, toolInput, !!toolData, (fs) => takeTool(fs[0]))}
        {#if toolOpen === "template" && toolText}<pre class="yaml">{toolText.split("\n").slice(0, 14).join("\n")}</pre>{/if}
        {#if toolOpen === "icon" && toolData}<img class="preview" src={`data:image/${toolText === ".svg" ? "svg+xml" : "png"};base64,${toolData}`} alt="The symbol" width="72" height="72" />{/if}
        {#if toolVersions}
          <ul data-appliance-versions>{#each toolVersions as v (v.id)}<li class="ver"><div class="v"><b>{v.version}</b><span class="muted">{fmtBytes(v.files.reduce((a, f) => a + f.size, 0))}</span></div>
            {#if v.how === "vendor"}<span class="muted full">From its vendor: {v.files.map((f) => f.file).join(", ")}</span>{/if}
            <div class="acts">{#if v.how === "vendor"}{#if v.vendor_url}<a class="ds-btn s" href={v.vendor_url} target="_blank" rel="noopener noreferrer"><External size={16} />Get it from the vendor</a>{/if}<Button size="s" onclick={() => getVersion(v)}><Upload size={16} />Upload</Button>
              {:else}<Button size="s" data-install onclick={() => getVersion(v)}><Download size={16} />Install</Button>{/if}</div></li>
          {:else}<li class="muted">It offers no image this server can run.</li>{/each}</ul>
        {:else if toolData && appliance}<Switch bind:checked={toolReplace} disabled={toolBusy} label="Replace a device type of the same name" />
        {:else if toolData}
          <Field label="Name" id="tl-name"><input id="tl-name" class="ds-input" bind:value={toolName} disabled={toolBusy} maxlength="61" /></Field>
          <Switch bind:checked={toolReplace} disabled={toolBusy} label="Replace one that has the same name" />
        {/if}
        {#if toolOpen === "icon"}
          <ul class="gallery">{#each icons as i (i.name)}<li><img src={i.url} alt="" width="32" height="32" /><span class="cut">{i.name}</span><button class="ds-btn quiet icon s" title="Delete {i.name}" aria-label="Delete {i.name}" onclick={() => dropIcon(i.name)}><Trash size={16} /></button></li>
            {:else}<li class="muted">No symbols of your own yet.</li>{/each}</ul>
        {/if}
      {/if}
    </div>
    {#snippet footer()}
      <button class="ds-btn" disabled={toolBusy} onclick={() => (toolOpen = "")}>Close</button>
      {#if toolOpen === "login"}<button class="ds-btn primary" data-ok disabled={toolBusy || !lHost || !lUser || !lPass} onclick={() => saveLogin({ host: lHost, user: lUser, password: lPass })}>Save</button>
      {:else if !toolVersions}<button class="ds-btn primary" data-ok disabled={toolBusy || !toolData || !toolName && !appliance} onclick={sendTool}>{toolOpen === "template" ? "Import" : "Save the symbol"}</button>{/if}
    {/snippet}
  </Dialog>
{/if}

<style>
  .store { position: relative; display: flex; height: 100%; min-height: 0; color: var(--text); background: var(--panel); }
  .list { flex: 1; min-width: 0; display: flex; flex-direction: column; } .sp { flex: 1; } .muted { color: var(--muted); } .sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); }
  .bar { display: flex; align-items: center; gap: var(--sp-2); padding: var(--sp-3) var(--sp-5) var(--sp-2); } .bar .ds-select { flex: 0 1 180px; width: auto; min-width: 110px; } .bar .ds-find { flex: 0 1 240px; width: auto; min-width: 130px; } .bar .muted { margin-right: var(--sp-2); white-space: nowrap; } .bar > :global(:not(.ds-find, .ds-select, .sp)) { flex: none; }
  .kinds { display: flex; flex-wrap: wrap; gap: var(--sp-1); padding: 0 var(--sp-5) var(--sp-3); margin-left: calc(-1 * var(--sp-2)); } .kinds i { font-style: normal; font-weight: var(--fw-regular); font-variant-numeric: tabular-nums; }
  .note { padding: 0 var(--sp-5) var(--sp-3); } .jobs { display: flex; flex-direction: column; gap: var(--sp-2); }
  .hub { display: flex; align-items: center; gap: var(--sp-2); padding: 0 var(--sp-5) var(--sp-3); color: var(--muted); }
  .rows { flex: 1; min-height: 0; overflow: auto; border-top: 1px solid var(--border); } .rows th:first-child, .rows td:first-child { padding-left: var(--sp-5); } .rows td:last-child { padding-right: var(--sp-5); } .rows tr { cursor: default; }
  .ds-name { text-align: left; } .pname { min-width: 0; white-space: normal; overflow-wrap: anywhere; } .pname small { margin-left: var(--sp-2); color: var(--muted); font-size: var(--fs-sm); font-weight: var(--fw-regular); }
  .state { white-space: nowrap; } .none { padding: var(--sp-5); }
  .detail { flex: none; width: 400px; overflow: auto; padding: var(--sp-4) var(--sp-5); border-left: 1px solid var(--border-strong); display: flex; flex-direction: column; gap: var(--sp-3); } .detail > :global(*) { flex: none; }
  .detail header { display: flex; align-items: flex-start; gap: var(--sp-3); } .dt { flex: 1; min-width: 0; } h2 { margin: 0; font: var(--fw-strong) var(--fs-lg)/1.3 var(--font-display); }
  ul { list-style: none; margin: 0; padding: 0; } .ver { display: flex; flex-direction: column; gap: var(--sp-2); padding: var(--sp-3) 0; border-top: 1px solid var(--border); }
  .v { display: flex; justify-content: space-between; gap: var(--sp-3); } .v b { min-width: 0; overflow-wrap: anywhere; } .v span { flex: none; } .full { overflow-wrap: anywhere; font-size: var(--fs-sm); }
  .acts { display: flex; flex-wrap: wrap; align-items: center; gap: var(--sp-2); }
  .dropall { position: absolute; inset: var(--sp-2); z-index: 30; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: var(--sp-2); border: 2px dashed var(--accent); border-radius: var(--r-box); background: var(--accent-soft); color: var(--accent-text); pointer-events: none; }
  .sheet { display: flex; flex-direction: column; gap: var(--sp-4); }
  .drop { display: flex; flex-direction: column; align-items: center; gap: var(--sp-1); padding: var(--sp-5); border: 1px dashed var(--border-control); border-radius: var(--r-box); color: var(--muted); cursor: pointer; text-align: center; overflow-wrap: anywhere; }
  .drop b { color: var(--text); } .drop:hover, .drop.hot { border-color: var(--accent); background: var(--accent-soft); } .drop.filled { padding: var(--sp-3); } .drop:focus-visible { outline: 2px solid var(--focus); outline-offset: 2px; }
  .more[open] { display: flex; flex-direction: column; gap: var(--sp-3); } .more > :global(*) { margin-bottom: var(--sp-3); } .frow { display: grid; grid-template-columns: 1fr 1fr; gap: var(--sp-2) var(--sp-3); } .frow .full { grid-column: 1 / -1; }
  .yaml { margin: 0; padding: var(--sp-3); border-radius: var(--r-ctl); background: var(--panel-2); font: var(--fs-xs)/1.5 var(--font-mono); max-height: 220px; overflow: auto; } .preview { object-fit: contain; }
  .gallery li { display: flex; align-items: center; gap: var(--sp-3); padding: var(--sp-1) 0; border-top: 1px solid var(--border); } .gallery img { object-fit: contain; } .cut { flex: 1; min-width: 0; overflow-wrap: anywhere; }
  @media (max-width: 1120px) { .detail { position: absolute; top: 0; right: 0; bottom: 0; z-index: 3; background: var(--panel); box-shadow: var(--shadow-2); } }
</style>
