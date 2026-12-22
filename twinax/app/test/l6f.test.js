// Brief L6f: serial cables (drawn, made, removed, undone and redone), the built-in switches' settings, the lab's details and
// lock, the pictures' spots, and the Open vSwitch network command.
import { test } from "node:test";
import assert from "node:assert/strict";
import { applyOp, links } from "../src/lib/model.js";
import { inverse, create, stepLabel, serialCable } from "../src/lib/history.js";
import { build } from "../src/lib/commands.js";
import { controllerOk, parsePorts, formatPorts, parsePvcs, formatPvcs, parseVcs, formatVcs, portCount, portName, hit, areaAt, areaFromDrag,
         areaPath, centre, detailsForm, detailsChanged, isSwitch, parseRanges, rangesText } from "../src/lib/l6f.js";

// two IOL routers and a Frame Relay switch, nothing cabled yet
const lab = () => ({
  name: "fr", id: "x", networks: {}, texts: {},
  nodes: {
    1: { id: 1, name: "R1", type: "iol", ethernet: "1", serial: "1", left: 100, top: 100, interfaces: {} },
    2: { id: 2, name: "R2", type: "iol", ethernet: "1", serial: "1", left: 300, top: 100, interfaces: {} },
    3: { id: 3, name: "FR", type: "frswitch", serial: "4", left: 200, top: 250, interfaces: {} },
  },
});
const R1S = { node: 1, iface: 1, iface_name: "s1/0" }, FRS0 = { node: 3, iface: 0, iface_name: "s0" };

// ---------------------------------------------------------------- serial cables
test("serial_link writes both halves, and the cable is drawn once, as a serial cable", () => {
  const l = applyOp(lab(), { op: "serial_link", a: R1S, b: FRS0 });
  assert.deepEqual(l.nodes[1].interfaces[1], { name: "s1/0", type: "serial", remote_id: 3, remote_if: 0 });
  assert.deepEqual(l.nodes[3].interfaces[0], { name: "s0", type: "serial", remote_id: 1, remote_if: 1 });
  const ls = links(l);
  assert.equal(ls.length, 1);
  assert.deepEqual(ls[0], { id: "s1:1", serial: true, hidden: true, a: { node: 1, iface: 1 }, b: { node: 3, iface: 0 } });
});

test("a serial cable beside Ethernet ones: each drawn the way it is", () => {
  let l = applyOp(lab(), { op: "serial_link", a: R1S, b: FRS0 });
  l = applyOp(l, { op: "link", network: 7, a: { node: 1, iface: 0, iface_name: "e0/0" }, b: { node: 2, iface: 0, iface_name: "e0/0" } });
  const ls = links(l);
  assert.deepEqual(ls.map((x) => !!x.serial).sort(), [false, true]);
  assert.ok(ls.find((x) => !x.serial).network === 7);
});

test("a half whose far end does not point back is still drawn (a hand-edited file), and never twice", () => {
  const l = lab();
  l.nodes[1].interfaces[1] = { name: "s1/0", type: "serial", remote_id: 3, remote_if: 2 };
  assert.equal(links(l).length, 1);
  l.nodes[1].interfaces[1].remote_id = 0;                            // a free port written as remote_id 0: no cable
  assert.equal(links(l).length, 0);
});

test("serial_unlink and detach of either end remove both halves; delete_node clears the far halves", () => {
  const made = applyOp(lab(), { op: "serial_link", a: R1S, b: FRS0 });
  for (const op of [{ op: "serial_unlink", node: 1, iface: 1 }, { op: "serial_unlink", node: 3, iface: 0 }, { op: "detach", node: 3, iface: 0 }]) {
    const l = applyOp(made, op);
    assert.equal(l.nodes[1].interfaces[1], undefined, op.op);
    assert.equal(l.nodes[3].interfaces[0], undefined, op.op);
    assert.equal(links(l).length, 0);
  }
  const gone = applyOp(made, { op: "delete_node", id: 3 });
  assert.equal(gone.nodes[1].interfaces[1], undefined);
});

test("undo of a serial cable removes it; undo of its removal (serial_unlink or detach) makes it again, both ends from the lab", () => {
  const made = applyOp(lab(), { op: "serial_link", a: R1S, b: FRS0 });
  assert.deepEqual(inverse(lab(), { op: "serial_link", a: R1S, b: FRS0 }), { op: "serial_unlink", node: 1, iface: 1 });
  const back = { op: "serial_link", a: { node: 3, iface: 0, iface_name: "s0" }, b: { node: 1, iface: 1, iface_name: "s1/0" } };
  assert.deepEqual(inverse(made, { op: "serial_unlink", node: 3, iface: 0 }), back);
  assert.deepEqual(inverse(made, { op: "detach", node: 3, iface: 0 }), back);
  assert.equal(serialCable(lab(), 1, 1), null);
  // the round trip: the undo's op applied to the lab after the removal gives the lab as it was
  const after = applyOp(made, { op: "detach", node: 3, iface: 0 });
  assert.deepEqual(applyOp(after, back).nodes, made.nodes);
});

test("redo sends the removal again; the Edit menu names the step", () => {
  const made = applyOp(lab(), { op: "serial_link", a: R1S, b: FRS0 });
  const h = create(), op = { op: "serial_unlink", node: 1, iface: 1 };
  h.push(op, inverse(made, op));
  assert.equal(h.undo().op, "serial_link");
  assert.deepEqual(h.redo(), op);
  assert.equal(stepLabel("Undo", "serial_link"), "Undo serial cable");
  assert.equal(stepLabel("Redo", "serial_unlink"), "Redo serial cable removal");
});

test("a serial cable's menu offers Delete only (no network, no packet path to style, measure or capture)", () => {
  const cmds = build(), l = { id: "s1:1", serial: true, hidden: true, a: { node: 1, iface: 1 }, b: { node: 3, iface: 0 } };
  const ctx = { role: "admin", linkUp: () => true, linkPulled: () => false };
  const shown = cmds.filter((c) => c.scope === "link" && (!c.visible || c.visible(ctx, l))).map((c) => c.id);
  assert.deepEqual(shown, ["link.delete"]);
  const plain = { ...l, serial: undefined, network: 7 };
  assert.ok(cmds.filter((c) => c.scope === "link" && (!c.visible || c.visible(ctx, plain))).length > 3);
});

// ---------------------------------------------------------------- built-in switches
test("switch ports: read, written back canonically, refused in the server's words", () => {
  const rows = parsePorts("1=access 10; 2=trunk 10,20,30-40,35-50 native 5; 3=qinq 100; 4=trunk", 6);
  assert.deepEqual(rows[0], { mode: "access", vlan: 1, allowed: "all", native: 1 });
  assert.equal(rows[2].allowed, "10,20,30-50");
  assert.equal(formatPorts(rows), "1=access 10; 2=trunk 10,20,30-50 native 5; 3=qinq 100; 4=trunk all native 1");
  assert.throws(() => parsePorts("9=access 10", 4), /ports e0 to e3/);
  assert.throws(() => parsePorts("1=access 5000", 4), /1 to 4094/);
  assert.throws(() => parsePorts("1=access 2; 1=access 3", 4), /set twice/);
  assert.deepEqual(parseRanges("5,1-3,4", "x"), [[1, 5]]);
  assert.equal(rangesText([[1, 4094]]), "all");
});

test("Frame Relay PVCs and ATM connections: read and written back, duplicates refused", () => {
  const p = parsePvcs("0:102=1:201; 0:103=2:301", 4);
  assert.equal(formatPvcs(p), "0:102=1:201; 0:103=2:301");
  assert.throws(() => parsePvcs("0:102=1:201; 0:102=2:301", 4), /already in another PVC/);
  assert.throws(() => parsePvcs("0:5=1:201", 4), /16 to 1007/);
  const v = parseVcs("0:1:100=1:2:200; 0:5=2:6", 4);
  assert.equal(formatVcs(v), "0:1:100=1:2:200; 0:5=2:6");
  // audit 12-08, M9: a VCI on one end only is neither a VC nor a VP
  assert.throws(() => formatVcs([{ a: 0, va: 1, ca: 100, b: 1, vb: 1, cb: "" }]), /Connection 1: give a VCI on both ends/);
  assert.throws(() => formatVcs([v[0], { a: 0, va: 7, ca: "", b: 1, vb: 7, cb: 100 }]), /Connection 2/);
  assert.throws(() => parseVcs("0:1:100=1:2", 4), /both ends are VCs/);
});

test("a switch's ports: count and names by kind; set_switch and its undo", () => {
  const n = lab().nodes[3];
  assert.ok(isSwitch(n) && !isSwitch(lab().nodes[1]));
  assert.equal(portCount(n), 4);
  assert.equal(portName(n, 2), "s2");
  assert.equal(portName({ type: "ethswitch" }, 0), "e0");
  const l = applyOp(lab(), { op: "set_switch", id: 3, attrs: { dlcis: "0:102=1:201" } });
  assert.equal(l.nodes[3].dlcis, "0:102=1:201");
  assert.deepEqual(inverse(lab(), { op: "set_switch", id: 3, attrs: { dlcis: "0:102=1:201" } }), { op: "set_switch", id: 3, attrs: { dlcis: "" } });
});

// ---------------------------------------------------------------- the lab's details and lock
test("set_meta keeps the app's copy of the details; lock follows; Undo puts the old values back", () => {
  const l0 = { ...lab(), meta: { author: "Ana", lock: null, locked: false, script_timeout: 300 } };
  const l1 = applyOp(l0, { op: "set_meta", attrs: { lock: "1", author: "Ben", scripttimeout: "600" } });
  assert.equal(l1.meta.locked, true);
  assert.equal(l1.meta.author, "Ben");
  assert.equal(l1.meta.script_timeout, 600);
  assert.deepEqual(inverse(l0, { op: "set_meta", attrs: { author: "Ben" } }), { op: "set_meta", attrs: { author: "Ana" } });
});

test("details form: opens filled, sends only what changed, refuses a bad timeout", () => {
  const meta = { author: "Ana", version: "2", description: "d", body: "<p>x</p>", script_timeout: 300 };
  const f = detailsForm(meta);
  assert.deepEqual(detailsChanged(f, meta), {});
  assert.deepEqual(detailsChanged({ ...f, author: "Ben" }, meta), { author: "Ben" });
  assert.throws(() => detailsChanged({ ...f, scripttimeout: "99999" }, meta), /0 to 86400/);
});

test("a locked lab: edits are refused with the reason, Lock lab and Lab details stay", () => {
  const by = (ctx) => Object.fromEntries(build(ctx).map((c) => [c.id, c]));
  const ctx = { role: "admin", locked: true, layout: {} };
  const c = by(ctx);
  assert.match(String(c["insert.device"].enabled(ctx)), /locked/);
  assert.equal(c["lab.lock"].enabled(ctx), true);
  assert.equal(c["lab.details"].enabled(ctx), true);
  assert.equal(c["insert.device"].enabled({ ...ctx, locked: false }), true);
  // second pass P-35: what changes no lab file passes a lock, as on the server; restoring a save point replaces the file
  for (const id of ["file.savepoint", "file.import", "lab.wipeall", "lab.reset"]) assert.equal(c[id].enabled(ctx), true, id);
  assert.match(String(c["file.restore"].enabled(ctx)), /locked/);
  assert.match(String(c["file.savepoint"].enabled({ ...ctx, role: "user" })), /./);
});

test("Add Open vSwitch network is offered only where a machine has OVS", () => {
  const c = build().find((x) => x.id === "insert.ovs");
  assert.equal(c.visible({ ovs: false }), false);
  assert.equal(c.visible({ ovs: true }), true);
  const calls = [];
  c.run({ act: (k, a) => calls.push([k, a]) });
  assert.deepEqual(calls, [["insert", { op: "add_network", type: "ovs", name: "OVS" }]]);
  const net = applyOp({ ...lab(), networks: { 4: { id: 4, type: "ovs", name: "OVS" } } }, { op: "set_network", id: 4, attrs: { ovs_controller: "tcp:192.0.2.1:6653" } });
  assert.equal(net.networks[4].ovs_controller, "tcp:192.0.2.1:6653");
});

// ---------------------------------------------------------------- picture spots
test("spots: a click finds the topmost spot under it, in rectangles, circles and polygons", () => {
  const areas = [{ shape: "rect", coords: [0, 0, 100, 100] }, { shape: "circle", coords: [50, 50, 10] }, { shape: "poly", coords: [200, 0, 300, 0, 250, 80] }];
  assert.equal(areaAt(areas, 50, 52), 1);
  assert.equal(areaAt(areas, 5, 5), 0);
  assert.equal(areaAt(areas, 250, 20), 2);
  assert.equal(areaAt(areas, 250, 90), -1);
  assert.ok(hit(areas[0], 100, 100));
  assert.deepEqual(areaFromDrag("rect", 30, 40, 10, 5), { shape: "rect", coords: [10, 5, 30, 40] });
  assert.equal(areaFromDrag("rect", 1, 1, 3, 3), null);
  assert.deepEqual(areaFromDrag("circle", 10, 10, 13, 14), { shape: "circle", coords: [10, 10, 5] });
  assert.deepEqual(centre(areas[0]), [50, 50]);
  assert.match(areaPath(areas[2]), /^M200 0L300 0L250 80Z$/);
});

test("Codex part 3 C19: a controller address by the server's own rule, IPv6 in brackets included", () => {
  for (const ok of ["tcp:192.0.2.1:6653", "ssl:ctl.example:6653", "tcp:[2001:db8::5]:6653", "ptcp:6653", "pssl:6653:[::1]"]) assert.equal(controllerOk(ok), true, ok);
  for (const bad of ["tcp:2001:db8::5:6653", "tcp:192.0.2.1:70000", "tcp:192.0.2.1:0", "udp:1.2.3.4:6653", "",
                     "ptcp:6653:10.0.0.5", "pssl:6653:0.0.0.0"]) assert.equal(controllerOk(bad), false, bad);   // E2-12
  assert.equal(controllerOk("ptcp:6653:127.0.0.1"), true);
});

