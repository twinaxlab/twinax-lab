import { test } from "node:test";
import assert from "node:assert/strict";
import { adoptOld, requests, viewOf, totalsOf, restoreTo, ALL, TRASH_LIST, STATUS } from "../src/lib/homedata.js";

const all = {
  labs: [
    { name: "core", path: "/core.yaml", running: 3 },
    { name: "edge", path: "/PFE/edge.yaml", running: 0 },
    { name: "Find me", path: "/PFE/Sub dir/find-me.yaml", running: 1 },
  ],
  tree: ["/PFE", "/PFE/Sub dir", "/Archive"],
  trash: 2,
};

test("F38: one refresh asks each address once; the status only while its pane is shown", () => {
  assert.deepEqual(requests({ view: "folder", status: true }), [ALL, STATUS]);
  assert.deepEqual(requests({ view: "folder", status: false }), [ALL]);
  assert.deepEqual(requests({ view: "running", status: true }), [ALL, STATUS]);   // the Running view used to fetch the deep list twice
  assert.deepEqual(requests({ view: "trash", status: false }), [ALL, TRASH_LIST]);
  for (const v of ["folder", "running", "recent", "trash"]) {
    const r = requests({ view: v, status: true });
    assert.equal(new Set(r).size, r.length, v);
  }
});

test("folders are read from the one deep answer: no request to move between folders", () => {
  assert.deepEqual(viewOf(all, { folder: "/" }), { folders: [{ name: "Archive", path: "/Archive" }, { name: "PFE", path: "/PFE" }], labs: [all.labs[0]] });
  assert.deepEqual(viewOf(all, { folder: "/PFE" }).folders, [{ name: "Sub dir", path: "/PFE/Sub dir" }]);
  assert.deepEqual(viewOf(all, { folder: "/PFE/Sub dir" }).labs.map((l) => l.name), ["Find me"]);
});

test("search looks in every folder; Running and Recent come from the same answer", () => {
  assert.deepEqual(viewOf(all, { folder: "/", q: " FIND " }).labs.map((l) => l.path), ["/PFE/Sub dir/find-me.yaml"]);
  assert.deepEqual(viewOf(all, { view: "running" }).labs.map((l) => l.name), ["core", "Find me"]);
  assert.deepEqual(viewOf(all, { view: "recent", recent: ["/PFE/edge.yaml", "/gone.yaml"] }).labs.map((l) => l.name), ["edge"]);
});

test("F74: no answer yet means no counts and no labs, never zeroes", () => {
  assert.equal(totalsOf(null), null);
  assert.deepEqual(viewOf(null, { folder: "/" }), { folders: [], labs: [] });
  assert.deepEqual(totalsOf(all, ["/core.yaml", "/gone.yaml"]), { labs: 3, running: 4, runningLabs: 2, trash: 2, recent: 1 });
  assert.deepEqual(totalsOf({ labs: [], tree: [], trash: 0 }), { labs: 0, running: 0, runningLabs: 0, trash: 0, recent: 0 });   // a real zero
});

test("the Trash view lists the Trash and says where Restore puts each lab back", () => {
  const trash = { labs: [{ name: "x", path: "/Trash/x.yaml", from: "/PFE/Sub dir/x.yaml" }, { name: "old", path: "/Trash/old.yaml", from: null }] };
  assert.deepEqual(viewOf(all, { view: "trash", trash }).labs.map(restoreTo), ["PFE/Sub dir", "Labs"]);
  assert.deepEqual(viewOf(all, { view: "trash", trash: null }).labs, []);
});

test("what the browser kept under a lab's older address goes on under its address now, once", () => {
  const m = new Map([["twinax.recent.admin", '["/a.unl","/PFE/b.unl"]'], ["twinax.boots./a.unl", "1"], ["twinax.seen./a.unl", "old"], ["twinax.seen./a.yaml", "new"], ["twinax.prefs", "{}"]]);
  const store = { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => { m.set(k, v); store[k] = v; }, removeItem: (k) => { m.delete(k); delete store[k]; } };
  for (const f of ["getItem", "setItem", "removeItem"]) Object.defineProperty(store, f, { enumerable: false });
  for (const [k, v] of m) store[k] = v;
  for (let i = 0; i < 2; i++) adoptOld(store);
  assert.deepEqual(Object.fromEntries(m), { "twinax.recent.admin": '["/a.yaml","/PFE/b.yaml"]', "twinax.boots./a.yaml": "1", "twinax.seen./a.yaml": "new", "twinax.prefs": "{}" });
});
