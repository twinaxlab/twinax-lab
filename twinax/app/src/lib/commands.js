import { stepLabel } from "./history.js";
import { isSwitch } from "./l6f.js";
import { screenKind } from "./consoles.js";
import { ask, ownWindow } from "./desktop.js";
// Every action twinax lab offers, in one list. The header, the tool row, its four menus, the search, the account's menu and the
// right-click menus are all built from it, so a feature cannot exist in one place and be missing from another.
//
// ctx: { role, lab, selection, running, layout, send(op), open(dialog, args), act(kind, arg), setLayout(patch), canvas }
// Device and cable commands receive their target as the second argument of run/enabled.
// A command has ONE main place (`menu`; a test holds it to that): one of the tool row's four menus, or one of PLACES. The search
// finds all of them; a device's and a cable's own commands (`scope`) are in the menu of the thing itself.
export const MENUS = ["Lab", "Configs", "View", "Tools"];
export const ACCOUNT = "Account";
// the other places, each with the words the search says beside a command that lives there
export const PLACES = { Header: "Header", Drawing: "Tool row", Side: "Side panel", Status: "Status line", Labs: "Labs page", Rail: "Rail", Schedule: "Groups, schedule and timer", [ACCOUNT]: "Account" };
// the tool row: "more" is what the small arrow beside a tool offers
export const TOOLS = [{ id: "insert.cable", word: "Cable" }, { id: "insert.network", word: "Switch", more: ["insert.network", "insert.ovs"] }, { id: "insert.cloud", word: "Cloud" }, { id: "insert.text", word: "Text" }, { id: "insert.shape", word: "Shape", more: ["insert.shape", "insert.picture"] }];
// the empty spot's right-click menu: only what is put on that spot
export const HERE = ["insert.device", "insert.network", "insert.cloud", "insert.text", "insert.shape", "insert.picture"];
// The only shortcuts of commands twinax lab has (product rule); beside them Delete, Escape and Ctrl+K, the search (owner, 2026-12-19).
export const KEYS = { "edit.undo": "Ctrl+Z", "edit.redo": "Ctrl+Y" };

// The design's feature map (§6.1) and every command added since: each id must exist, and every command must be listed
// here (both checked by a test), so dropping one fails the build (audit C1-14).
export const REQUIRED = [
  "file.new", "file.open", "file.savepoint", "file.restore", "file.export", "file.import",
  "file.picture.png", "file.picture.svg", "file.close", "file.signout", "file.movein", "file.password", "file.missing",
  "edit.undo", "edit.redo",
  "view.zoomin", "view.zoomout", "view.fit", "view.grid", "view.snap", "view.labels", "view.badges", "view.theme",
  "view.topology", "view.devices", "view.cables", "view.inspector", "view.drawer", "view.status", "view.consoles", "view.capture", "view.log", "view.reload", "view.topomaps",
  "insert.device", "insert.network", "insert.cloud", "insert.text", "insert.shape", "insert.picture", "insert.ovs", "insert.cable",
  "lab.startall", "lab.stopall", "lab.wipeall", "lab.reset", "lab.configs", "lab.history", "lab.groups", "lab.timer",
  "lab.checks", "lab.exportconfigs", "lab.importconfigs", "lab.lock", "lab.consoles", "lab.bootsaved", "lab.bootscratch",
  "lab.deleteconfigs", "lab.details", "lab.curved",
  "tools.images", "tools.browser", "tools.natcloud", "tools.automation", "tools.status", "tools.settings",
  "help.about",
  "node.start", "node.stop", "node.reload", "node.wipe", "node.console", "node.terminal", "node.web", "node.config",
  "node.push", "node.snapshot", "node.rename", "node.icon", "node.duplicate", "node.mac",
  "node.lock", "node.front", "node.delete", "node.saveimage", "node.diskfiles",
  "link.quality", "link.suspend", "link.resume", "link.disconnect", "link.connect", "link.move", "link.capture", "link.capturewith", "link.capstop", "link.live", "link.style", "link.delete",
];

const EDIT = "your role can run labs but not change them";
const LOCKED = "the lab is locked: unlock it in Lab, Lock lab";
const roleEdits = (ctx) => (ctx.role === "user" ? EDIT : true);
const digits = (v) => String(v).replace(/[:.\-\s]/g, "");
export const macFault = (v) => (!v || /^[0-9a-f]{12}$/i.test(digits(v)) ? "" : "Use six pairs like 50:00:00:01:00:00.");
export const sixPairs = (v) => (v ? digits(v).toLowerCase().match(/../g).join(":") : "");      // the one form the machines read, however it was typed (Duet C-206)
const TAKES_MAC = new Set(["qemu", "docker", "dynamips"]);                                    // the others make their own
const edits = (ctx) => (ctx.role === "user" ? EDIT : ctx.locked ? LOCKED : true);     // a locked lab: its devices run, nothing in it changes
// roleEdits for what changes no lab file (save point, snapshot, wipe, reset, push, import as a new lab): a lock lets them
// through, as the server does (second pass 12-08, P-35; the lead's answer to question 19)
const always = () => true;
const running = (ctx, n) => ctx.running?.has(Number(n?.id));
const starting = (ctx, n) => ctx.busy?.has(Number(n?.id));        // asked to start or stop and not there yet (row 61)
// Start/Stop on a device that is part of a multi-selection act on the whole selection: pick a segment on the map, start it.
const picked = (ctx, n) => {
  const sel = (ctx.selection || []).filter((k) => k.startsWith("n:")).map((k) => Number(k.slice(2)));
  return sel.length > 1 && sel.includes(Number(n.id)) ? { nodes: sel } : { node: n.id };
};

export function build() {
  const C = [];
  const add = (id, label, menu, group, run, extra = {}) => C.push({ id, label, menu, group, run, enabled: always, ...extra });
  // Opens the toolbar popup that holds this view (every panel is native).
  const PANEL_OF = { configsets: "configs", day0: "configs", push: "configs", reset: "reset", history: "history", timer: "schedule",
                     groups: "schedule", schedule: "schedule", workbook: "checks", checks: "checks", experiments: "checks", labfile: "automation", inventory: "automation", cli: "automation",
                     tokens: "automation", webpages: "web", browser: "web", host: "status", nodes: "status" };
  const frame = (id, label, menu, group, view, title, extra) => add(id, label, menu, group, (ctx) => {
    const tab = view.split(",")[0];
    if (tab === "natcloud") ctx.open("natcloud");
    else ctx.open("panel", { group: PANEL_OF[tab], tab });
  }, extra);

  // ---------------------------------------------------------------- the Labs page, the header, the status line
  add("file.new", "New lab", "Labs", 1, (ctx) => ctx.open("newlab"), { enabled: roleEdits });
  add("file.open", "Open lab", "Labs", 1, (ctx) => ctx.open("openlab"));
  add("file.import", "Import lab file", "Labs", 1, (ctx) => ctx.act("import"), { enabled: roleEdits });
  add("file.movein", "Move labs here", "Labs", 1, (ctx) => ctx.open("settings", { tab: "movein" }),
    { enabled: (ctx) => (ctx.role === "admin" ? true : "an administrator moves labs here"), visible: (ctx) => ctx.role === "admin" });
  add("file.savepoint", "Save point", "Header", 1, (ctx) => ctx.act("savepoint"), { enabled: roleEdits });
  add("lab.stopall", "Stop all", "Header", 1, (ctx) => ctx.open("confirm", { text: "Stop every device in this lab?", op: { op: "stop", all: true }, ok: "Stop all" }));
  add("lab.startall", "Start all", "Header", 1, (ctx) => ctx.send({ op: "start", all: true }));
  add("file.missing", "Missing images", "Status", 1, (ctx) => ctx.open("missingimages"), { enabled: (ctx) => (ctx.lab ? true : "open a lab first") });

  // ---------------------------------------------------------------- the tool row (D2: Undo and Redo name their step)
  add("insert.device", "Add device", "Drawing", 1, (ctx) => ctx.open("adddevice"), { enabled: edits });
  add("insert.cable", "Cable", "Drawing", 1, (ctx) => ctx.act("cable"), { enabled: edits, checked: (ctx) => !!ctx.linkMode });
  add("insert.network", "Add unmanaged switch", "Drawing", 1, (ctx) => ctx.act("insert", { op: "add_network", type: "bridge", name: "Switch" }), { enabled: edits });
  add("insert.cloud", "Add cloud", "Drawing", 1, (ctx) => ctx.open("cloud"), { enabled: edits });
  // offered only where a machine has Open vSwitch (its caps): an OpenFlow bridge for SDN labs (brief L6f)
  add("insert.ovs", "Add Open vSwitch", "Drawing", 1, (ctx) => ctx.act("insert", { op: "add_network", type: "ovs", name: "OVS" }),
    { enabled: edits, visible: (ctx) => !!ctx.ovs });
  add("insert.text", "Text", "Drawing", 1, (ctx) => ctx.act("text"), { enabled: edits });
  add("insert.shape", "Shape", "Drawing", 1, (ctx) => ctx.open("shape"), { enabled: edits });
  add("insert.picture", "Picture", "Drawing", 1, (ctx) => ctx.act("picture-upload"), { enabled: edits });
  add("edit.undo", "Undo", "Drawing", 2, (ctx) => ctx.act("undo"), { enabled: (ctx) => (edits(ctx) !== true ? edits(ctx) : ctx.canUndo ? true : "nothing to undo"),
    title: (ctx) => stepLabel("Undo", ctx.undoKind) });
  add("edit.redo", "Redo", "Drawing", 2, (ctx) => ctx.act("redo"), { enabled: (ctx) => (edits(ctx) !== true ? edits(ctx) : ctx.canRedo ? true : "nothing to redo"),
    title: (ctx) => stepLabel("Redo", ctx.redoKind) });
  for (const [id, label] of [["topology", "Topology"], ["devices", "Devices"], ["cables", "Cables"]]) add(`view.${id}`, label, "Drawing", 3, (ctx) => ctx.open("labview", { view: id }));
  add("view.zoomin", "Zoom in", "Drawing", 4, (ctx) => ctx.canvas?.zoomTo((Math.floor(ctx.canvas.zoomNow() * 10 + 0.05) + 1) / 10));
  add("view.zoomout", "Zoom out", "Drawing", 4, (ctx) => ctx.canvas?.zoomTo((Math.ceil(ctx.canvas.zoomNow() * 10 - 0.05) - 1) / 10));
  add("view.fit", "Fit to window", "Drawing", 4, (ctx) => ctx.canvas?.fitAll());

  // ---------------------------------------------------------------- the side panel and the rail
  add("view.drawer", "Consoles and details", "Side", 1, (ctx) => ctx.setLayout({ side: !ctx.layout.side }), { checked: (ctx) => !!ctx.layout.side });
  for (const [id, t, label] of [["consoles", "console", "Consoles"], ["inspector", "details", "Details"], ["capture", "captures", "Captures"], ["log", "log", "Activity"]])   // no chat (product rule)
    add(`view.${id}`, label, "Side", 1, (ctx) => ctx.setLayout({ side: true, sideTab: t }), { checked: (ctx) => !!ctx.layout.side && ctx.layout.sideTab === t });
  add("tools.images", "Images and device types", "Rail", 1, (ctx) => ctx.open("images"));
  add("view.theme", "Dark mode", "Rail", 1, (ctx) => ctx.act("theme"), { checked: () => typeof document !== "undefined" && document.documentElement.dataset.theme === "dark" });
  add("tools.settings", "Settings", "Rail", 1, (ctx) => ctx.open("settings"));
  add("file.password", "Change password", ACCOUNT, 1, (ctx) => ctx.act("password"));
  add("help.about", "About twinax lab", ACCOUNT, 1, (ctx) => ctx.open("about"));
  if (ownWindow()) add("file.server", "Change server", ACCOUNT, 1, () => ask("servers"));
  add("file.signout", "Sign out", ACCOUNT, 2, (ctx) => ctx.act("signout"));

  // ---------------------------------------------------------------- the Lab menu
  add("lab.consoles", "Open all consoles", "Lab", 1, (ctx) => ctx.act("consoles"), { enabled: (ctx) => (ctx.running?.size ? true : "no device is running") });
  add("file.restore", "Restore save point", "Lab", 2, (ctx) => ctx.open("savepoints"), { enabled: edits });
  frame("lab.history", "History", "Lab", 2, "history", "History");
  add("lab.wipeall", "Wipe all", "Lab", 3, (ctx) => ctx.open("confirm", { text: "Wipe every device? Their disks go back to the image; configs not saved and the snapshots of virtual machines are lost.", op: { op: "wipe", all: true }, ok: "Wipe all", danger: true }), { enabled: roleEdits });
  frame("lab.reset", "Reset lab", "Lab", 3, "reset", "Reset lab", { enabled: roleEdits });
  frame("lab.groups", "Groups, schedule and timer", "Lab", 4, "groups,schedule", "Groups, schedule and timer");
  frame("lab.timer", "Lab timer", "Schedule", 1, "timer", "Lab timer");            // a tab of that popup: found by the search
  frame("lab.checks", "Workbook", "Lab", 4, "workbook", "Workbook");   // F45: the popup is not named after one of its tabs
  add("file.export", "Export lab file", "Lab", 5, (ctx) => ctx.act("export"));
  add("file.picture.png", "Export picture (PNG)", "Lab", 5, (ctx) => ctx.act("picture", "png"));
  add("file.picture.svg", "Export picture (SVG)", "Lab", 5, (ctx) => ctx.act("picture", "svg"));
  add("lab.lock", "Lock lab", "Lab", 6, (ctx) => ctx.act("locklab"), { enabled: roleEdits, checked: (ctx) => ctx.locked });
  add("lab.details", "Lab details", "Lab", 6, (ctx) => ctx.open("labdetails"));
  add("file.close", "Close lab", "Lab", 6, (ctx) => ctx.act("close"));

  // ---------------------------------------------------------------- the Configs menu
  frame("lab.configs", "Config sets", "Configs", 1, "configsets,push", "Configs");
  add("lab.exportconfigs", "Export device configs", "Configs", 1, (ctx) => ctx.act("exportconfigs"), { enabled: edits });   // it rewrites the saved configs (audit 12-13, D2-08)
  add("lab.importconfigs", "Apply a saved config set", "Configs", 1, (ctx) => ctx.act("importconfigs"), { enabled: edits });
  // Saved configs, for the selected devices or (none selected) every device: which one a device boots with, and deleting them.
  add("lab.bootsaved", "Boot from saved configs", "Configs", 2, (ctx) => ctx.act("bootfrom", "saved"), { enabled: edits });
  add("lab.bootscratch", "Boot from scratch", "Configs", 2, (ctx) => ctx.act("bootfrom", "scratch"), { enabled: edits });
  add("lab.deleteconfigs", "Delete saved configs", "Configs", 3, (ctx) => ctx.act("deleteconfigs"), { enabled: edits });

  // ---------------------------------------------------------------- the View menu: how this lab is drawn
  const toggle = (id, label, key, group, extra = {}) => add(id, label, "View", group, (ctx) => ctx.setLayout({ [key]: !ctx.layout[key] }),
    { checked: (ctx) => !!ctx.layout[key], ...extra });
  toggle("view.grid", "Grid", "grid", 1);
  toggle("view.snap", "Snap to grid", "snap", 1);
  toggle("view.labels", "Port names", "labels", 1);
  toggle("view.badges", "Cable quality badges", "badges", 1);
  // the lab's default path for its cables (owner 12-02): curved like PNETLab and CML, or straight; a cable's own path wins
  add("lab.curved", "Curved cables", "View", 1, (ctx) => ctx.act("labshape", ctx.labShape === "curved" ? "auto" : "curved"),
    { enabled: edits, checked: (ctx) => ctx.labShape === "curved" });
  add("view.topomaps", "Logical topology", "View", 2, (ctx) => ctx.open("panel", { group: "topomaps", tab: "topomaps" }));
  toggle("view.status", "Status line", "status", 2);
  add("view.reload", "Reload topology", "View", 3, (ctx) => ctx.act("reload"));

  // ---------------------------------------------------------------- the Tools menu
  frame("tools.browser", "Web access", "Tools", 1, "webpages,browser", "Web access");   // D9: device web interfaces + browser inside a lab
  frame("tools.natcloud", "NAT cloud", "Tools", 1, "natcloud", "NAT cloud");
  frame("tools.automation", "Automation", "Tools", 1, "labfile,inventory,cli,tokens", "Automation");
  frame("tools.status", "Server status", "Tools", 1, "host,nodes", "Server status");

  // ---------------------------------------------------------------- Node (right-click and inspector)
  const N = (id, label, group, run, extra = {}) => C.push({ id, label, menu: null, scope: "node", group, run, enabled: always, ...extra });
  N("node.console", "Console", 1, (ctx, n) => ctx.act("console", n));
  // F22: each entry does what its name says. A shell exists only inside a container; a web page only on a device whose
  // type declares one (type data, never a list of today's devices; the engine object's `web`), or one given an address
  // by hand in the Web panel (ctx.webOk knows both).
  N("node.terminal", "Container shell", 1, (ctx, n) => ctx.act("terminal", n), { visible: (ctx, n) => n?.type === "docker", hiddenWhy: "only a container has a shell", enabled: (ctx, n) => (running(ctx, n) ? true : "start the device first") });
  N("node.web", "Open web page", 1, (ctx, n) => ctx.act("web", n), { visible: (ctx, n) => (ctx.webOk ? ctx.webOk(n) : true), hiddenWhy: "this device has no web page" });
  N("node.start", "Start", 2, (ctx, n) => ctx.send({ op: "start", ...picked(ctx, n) }), { visible: (ctx, n) => !running(ctx, n) && !starting(ctx, n) });
  N("node.stop", "Stop", 2, (ctx, n) => ctx.send({ op: "stop", ...picked(ctx, n) }), { visible: (ctx, n) => running(ctx, n) || starting(ctx, n) });
  N("node.reload", "Reload", 2, (ctx, n) => ctx.act("reloadnode", n), { visible: (ctx, n) => running(ctx, n) });
  N("node.config", "Startup config", 3,   // the startup config, or the day-0 files its type names (step 7)
    (ctx, n) => ctx.open("config", { node: n }), { enabled: edits, visible: (ctx, n) => !isSwitch(n), hiddenWhy: "a built-in switch has no startup config" });
  N("node.push", "Push config", 3, (ctx, n) => ctx.open("panel", { group: "configs", tab: "push" }), { enabled: roleEdits, visible: (ctx, n) => !isSwitch(n), hiddenWhy: "a built-in switch takes no commands" });
  N("node.snapshot", "Snapshots", 3, (ctx, n) => ctx.open("snapshots", { node: n }), { enabled: roleEdits, visible: (ctx, n) => !isSwitch(n), hiddenWhy: "a built-in switch has no disk" });
  // L6e: a stopped QEMU device's disk saved as a new image in the store (an administrator adds images), or its files opened
  N("node.saveimage", "Save as image", 3, (ctx, n) => ctx.open("saveimage", { node: n }), { visible: (ctx, n) => n?.type === "qemu",
    hiddenWhy: "only a QEMU device is saved as an image", enabled: (ctx, n) => (ctx.role !== "admin" ? "an administrator adds images" : running(ctx, n) ? "stop the device first" : true) });
  N("node.diskfiles", "Disk files", 3, (ctx, n) => ctx.open("diskfiles", { node: n }), { visible: (ctx, n) => n?.type === "qemu",
    hiddenWhy: "only a QEMU device has a disk to open", enabled: (ctx, n) => (ctx.role === "user" ? EDIT : running(ctx, n) ? "stop the device first" : true) });
  N("node.rename", "Rename", 4, (ctx, n) => ctx.open("prompt", { title: `Rename ${n.name}`, ok: "Rename", about: n, value: n.name, op: (v) => ({ op: "set_node", id: n.id, attrs: { name: v } }) }), { enabled: edits });
  N("node.icon", "Change symbol", 4, (ctx, n) => ctx.open("icon", { node: n }), { enabled: edits });
  N("node.duplicate", "Duplicate", 4, (ctx, n) => ctx.act("duplicate", n), { enabled: edits });
  N("node.mac", "Custom MAC", 4, (ctx, n) => ctx.open("prompt", { title: `MAC address of ${n.name}`, label: "First MAC address", ok: "Set MAC", allowEmpty: true, about: n, check: macFault, hint: "Like 50:00:00:01:00:00, or empty: twinax chooses. Used from its next start.", value: n.firstmac || "", op: (v) => ({ op: "set_node", id: n.id, attrs: { firstmac: sixPairs(v) } }) }), { enabled: edits, visible: (ctx, n) => TAKES_MAC.has(n?.type), hiddenWhy: "this device makes its own address" });
  N("node.lock", "Lock position", 5, (ctx, n) => ctx.act("locknode", n), { enabled: edits, checked: (ctx, n) => n?.locked === "1" });
  N("node.front", "Bring to front", 5, (ctx, n) => ctx.act("front", n), { enabled: edits });
  N("node.wipe", "Wipe", 6, (ctx, n) => ctx.open("confirm", { text: `Wipe ${n.name}? Its disk goes back to the image${n.type === "qemu" ? ", and its snapshots are deleted" : ""}.`, op: { op: "wipe", node: n.id }, ok: "Wipe", danger: true }), { enabled: roleEdits });
  N("node.delete", "Delete", 6, (ctx, n) => ctx.act("delete", n), { enabled: edits });

  // ---------------------------------------------------------------- Link
  // a serial cable (brief L6f) has no network and no packet path of twinax's to measure, style or capture: Delete only
  const L = (id, label, group, run, extra = {}) => C.push({ id, label, menu: null, scope: "link", group, run, enabled: always, ...extra,
    ...(id === "link.delete" ? {} : { visible: (ctx, l) => !l?.serial && (!extra.visible || extra.visible(ctx, l)) }) });
  L("link.quality", "Quality", 1, (ctx, l) => ctx.open("quality", { link: l }));
  // Stop drops the cable's traffic, the devices still see their ports up; Pull makes them see the cable pulled (step 6)
  L("link.suspend", "Stop traffic", 1, (ctx, l) => ctx.act("linkstate", { link: l, up: false }), { visible: (ctx, l) => ctx.linkUp?.(l) !== false });
  L("link.resume", "Resume traffic", 1, (ctx, l) => ctx.act("linkstate", { link: l, up: true }), { visible: (ctx, l) => ctx.linkUp?.(l) === false });
  L("link.disconnect", "Pull cable", 1, (ctx, l) => ctx.act("linkpull", { link: l, down: true }), { visible: (ctx, l) => ctx.linkPulled?.(l) !== true });
  L("link.connect", "Plug cable back", 1, (ctx, l) => ctx.act("linkpull", { link: l, down: false }), { visible: (ctx, l) => ctx.linkPulled?.(l) === true });
  L("link.move", "Move to another switch", 1, (ctx, l) => ctx.open("movelink", { link: l }), { enabled: edits });
  L("link.capture", "Start capture", 2, (ctx, l) => ctx.act("capture", l), { visible: (ctx, l) => !ctx.capturing?.(l) });
  L("link.capturewith", "Capture with a filter", 2, (ctx, l) => ctx.open("capture", { links: [l] }), { visible: (ctx, l) => !ctx.capturing?.(l) });
  L("link.capstop", "Stop capture", 2, (ctx, l) => ctx.act("capstop", l), { visible: (ctx, l) => !!ctx.capturing?.(l) });
  L("link.live", "Live view (Wireshark)", 2, (ctx, l) => ctx.act("liveview", l));
  L("link.style", "Style", 3, (ctx, l) => ctx.open("linkstyle", { link: l }), { enabled: edits });
  L("link.delete", "Delete", 4, (ctx, l) => ctx.open("confirm", { text: "Delete this cable? The two ends are disconnected (live, if the devices are running).", ok: "Delete", danger: true, fn: () => ctx.act("unlink", l) }), { enabled: edits });
  const ICON = {"link.capstop": "square", "file.new": "folder-plus", "file.server": "server", "file.open": "folder-open", "file.savepoint": "save", "file.restore": "undo-2", "edit.undo": "undo-2", "edit.redo": "redo-2", "file.export": "download", "file.import": "upload", "file.movein": "arrow-down-to-line", "file.missing": "package", "file.picture.png": "image", "file.picture.svg": "image", "file.close": "log-out", "lab.lock": "lock", "lab.details": "book-open", "insert.ovs": "network", "lab.exportconfigs": "file-output", "lab.importconfigs": "file-input", "lab.bootsaved": "file-cog", "lab.bootscratch": "rotate-ccw", "lab.deleteconfigs": "trash", "tools.images": "package", "view.zoomin": "zoom-in", "view.zoomout": "zoom-out", "view.fit": "maximize", "view.grid": "grid-3x3", "view.snap": "magnet", "view.labels": "tag", "view.badges": "gauge", "view.theme": "moon", "view.inspector": "panel-right", "view.drawer": "panel-bottom", "view.consoles": "terminal", "view.capture": "radio", "view.log": "scroll-text", "view.reload": "refresh-cw", "view.topomaps": "map", "insert.device": "monitor", "insert.network": "ethernet-port", "insert.cloud": "cloud", "insert.text": "type", "insert.shape": "square-dashed", "insert.picture": "image-plus", "lab.startall": "play", "lab.stopall": "square", "lab.wipeall": "refresh-cw", "insert.cable": "cable", "tools.browser": "globe", "tools.natcloud": "cloud", "tools.automation": "bot", "tools.status": "gauge", "tools.settings": "settings", "file.signout": "log-out", "file.password": "lock", "lab.configs": "file-cog", "lab.history": "history", "lab.groups": "clock", "lab.timer": "timer", "lab.checks": "clipboard-check", "lab.reset": "rotate-ccw", "help.about": "info", "node.start": "play", "node.stop": "square", "node.reload": "rotate-ccw", "node.wipe": "refresh-cw", "node.console": "terminal", "node.terminal": "square-terminal", "node.web": "globe", "node.config": "file-pen", "node.push": "send", "node.snapshot": "camera", "node.saveimage": "package", "node.diskfiles": "folder-open", "node.rename": "pencil", "node.icon": "image", "node.duplicate": "copy", "node.mac": "hash", "node.lock": "lock", "node.front": "arrow-up-to-line", "node.delete": "trash", "link.quality": "sliders-horizontal", "link.suspend": "pause", "link.resume": "circle-play", "link.disconnect": "unplug", "link.connect": "plug", "link.move": "git-merge", "link.capture": "radio", "link.live": "scan-eye", "link.style": "palette", "link.delete": "trash"};
  const TONE = {"node.start": "go", "lab.startall": "go", "link.resume": "go", "node.stop": "stop", "lab.stopall": "stop", "node.delete": "bad", "link.delete": "bad", "node.wipe": "warn", "lab.wipeall": "warn", "link.suspend": "warn"};
  const ANYTIME = new Set(["file.new", "file.open", "file.import", "file.movein", "file.signout", "file.server", "file.password", "help.about", "tools.settings", "tools.images"]);
  for (const c of C) { c.icon = ICON[c.id] || null; c.tone = TONE[c.id] || null; c.needsLab = !ANYTIME.has(c.id); c.keys = KEYS[c.id] || null; }

  C.find((c) => c.id === "node.console").iconFor = (n) => (screenKind(n) ? "monitor" : "");      // a screen, not a terminal (row 23)
  C.find((c) => c.id === "lab.consoles").icon = "square-terminal";  // its icon, off the one long line above
  return C;
}

// A device's or a cable's own command asked for away from its menu (the search): what it works on, or why it cannot run.
const MULTI = new Set(["node.start", "node.stop"]);              // these act on the whole selection (picked)
export function aimed(c, ctx) {
  if (!c.scope) { const r = c.enabled(ctx); return { why: r === true ? "" : r || "" }; }
  const word = c.scope === "node" ? "device" : "cable", keys = (ctx.selection || []).filter((k) => k.startsWith(c.scope === "node" ? "n:" : "l:")).map((k) => k.slice(2));
  const s = keys.map((k) => (c.scope === "node" ? ctx.lab?.nodes?.[k] : (ctx.links || []).find((l) => String(l.id) === k))).filter(Boolean);
  if (!s.length) return { why: `select a ${word} first` };
  if (s.length > 1 && !MULTI.has(c.id)) return { why: `select one ${word}` };
  if (c.visible && !s.every((t) => c.visible(ctx, t))) return { target: s[0], why: c.hiddenWhy || (c.id === "node.start" ? (s.some((n) => starting(ctx, n)) ? "already starting" : "already running") : c.scope === "node" ? "not running" : "not for this cable now") };
  const r = c.enabled(ctx, s[0]);
  return { target: s[0], why: r === true ? "" : r || "" };
}
