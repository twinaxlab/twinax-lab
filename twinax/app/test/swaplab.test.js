// The button of a start that another of his labs holds back: only a lab that holds something is stopped, it is waited for, and it is
// never believed stopped when it is not (patch review 12-20).
import { test } from "node:test";
import assert from "node:assert/strict";
import { heldStart, stopHolders, stopLab, swapWords } from "../src/lib/swaplab.js";

const by = (lab, n = 1) => `not started: console port 3289${n} on hp is held by R${n}, a running device of lab ${lab}: stop that device first`;
const fail = (node, reason) => ({ op: "state", node, state: "failed", reason });
const start = (...nodes) => ({ op: "state", state: "starting", nodes });

// labs: name -> the numbers that run there; `stuck`: numbers a stop does not end; `settles`: the answers of wait, true once they run out
function server(labs, { stuck = [], settles = [] } = {}) {
  const calls = [], name = (p) => decodeURIComponent(p.split("lab=")[1]).slice(1, -5);
  return { calls, labs,
    get: async (p) => {
      if (p.startsWith("/lab/live")) return { engine: { id: "id-" + name(p) }, running: [...labs[name(p)]] };
      calls.push("wait " + name(p)); return { settled: settles.length ? settles.shift() : true };
    },
    post: async (p) => { assert.match(p, /^\/v1\/labs\/id-.+\/stop\?lab=/); calls.push("stop " + name(p)); labs[name(p)] = labs[name(p)].filter((n) => stuck.includes(n)); } };
}

test("the lab that holds a device is stopped whole and waited for", async () => {
  const s = server({ "class/ospf é": [1, 2, 9] }, { settles: [false, true] });
  assert.equal(await stopLab("class/ospf é", [1], s), true);
  assert.deepEqual(s.calls, ["stop class/ospf é", "wait class/ospf é", "wait class/ospf é"]);
});

test("a lab that holds nothing back any more is left alone (its clashing device was stopped meanwhile)", async () => {
  const s = server({ a: [5, 6] });
  assert.equal(await stopLab("a", [1, 2], s), false);
  assert.deepEqual([s.calls, s.labs.a], [[], [5, 6]]);
});

test("settled with a device still running is not stopped, nor is a lab that never settles", async () => {
  await assert.rejects(stopLab("a", [1], server({ a: [1, 2] }, { stuck: [1] })), /1 device of lab a did not stop/);
  await assert.rejects(stopLab("a", [1], server({ a: [1] }, { settles: [false, false, false, false] })), /lab a has not stopped yet/);
});

test("leaving the lab ends it before the next lab is stopped", async () => {
  const s = server({ a: [1], b: [2] });
  let here = true;
  const stopped = await stopHolders(new Map([["a", [1]], ["b", [2]]]), { get: s.get, post: async (p) => { await s.post(p); here = false; } }, () => here);
  assert.deepEqual([stopped, s.labs.b], [["a"], [2]]);
});

test("a device started again begins again; another one's start leaves its reason (a boot delay says starting later, in the same Start)", () => {
  const h = heldStart();
  assert.equal(h.now(), null);
  h.take(start(1)); h.take(fail(1, by("a", 1)));
  assert.deepEqual([...h.now().labs], [["a", [1]]]);
  h.take(start(5)); assert.deepEqual([...h.now().labs], [["a", [1]]]);
  h.take(start(1)); assert.equal(h.now(), null);                    // the message goes with its new start
  h.take(fail(2, by("c", 2)));
  assert.deepEqual([...h.now().labs], [["c", [2]]]);
  assert.equal(h.now((n) => n !== 2), null);                        // it runs by now
  h.clear(); assert.equal(h.now(), null);
});

test("what the memory did not reach for starts too, once a lab is held for another reason", () => {
  const h = heldStart(), ram = "not started: needs 4 GB; free now: hp 1.2 GB";
  h.take(start(1, 2, 3, 4));
  assert.equal(h.take(fail(3, ram)), true);
  assert.equal(h.now(), null);                                      // no lab holds anything: no button
  h.take(fail(1, by("a"))); h.take(fail(4, "its image x is missing on this server")); h.take(fail(2, "RAM quota: R1 needs 1024 MB more"));
  assert.deepEqual(h.now().nodes, [1, 3]);
  const w = swapWords(h.now());
  assert.equal(w.said, "1 device cannot start while lab a runs");
  assert.match(w.text, /Then this lab's 2 devices start\./);
});

test("the words name the lab and what is lost", () => {
  const one = swapWords({ labs: new Map([["class/ospf", [1]]]), nodes: [1] }), two = swapWords({ labs: new Map([["a", [1, 2]], ["b", [3]]]), nodes: [1, 2, 3] });
  assert.equal(one.title, "Stop lab class/ospf?");
  assert.match(one.text, /not saved on a device is lost\. Then this lab's 1 device starts\./);
  assert.equal(two.said, "3 devices cannot start while labs a, b run");
});
