// One person's two labs with the same device numbers cannot run together: the other lab is stopped, then this one starts (owner, 12-20).
import { count } from "./format.js";
import { heldBy, noRoom } from "./devstate.js";

// What one start could not bring up: `held` (device -> the lab whose running device holds its console) and `short` (devices the memory
// did not reach: the other lab may be what fills it). A device that starts again begins again, the others keep their reason: one Start can
// say "starting" several times (a boot delay, a start held behind a stop).
export function heldStart() {
  let held = new Map(), short = new Set();
  return {
    take(op) {
      if (op?.op !== "state") return false;
      if (op.state === "starting" && Array.isArray(op.nodes)) { for (const n of op.nodes.map(Number)) { held.delete(n); short.delete(n); } return true; }
      if (op.state !== "failed" || op.node === undefined) return false;
      if (heldBy(op.reason)) held.set(Number(op.node), heldBy(op.reason));
      else if (noRoom(op.reason)) short.add(Number(op.node));
      else return false;
      return true;
    },
    clear() { held = new Map(); short = new Set(); },
    // {labs: name -> the numbers it holds, nodes: what to start here}, of the devices `still` failed; null when none is held
    now(still = () => true) {
      const labs = new Map(), on = [...held].filter(([n]) => still(n));
      for (const [n, l] of on) labs.set(l, [...(labs.get(l) || []), n]);
      return on.length ? { labs, nodes: [...on.map(([n]) => n), ...[...short].filter(still)].sort((a, b) => a - b) } : null;
    },
  };
}

export function swapWords({ labs, nodes }) {
  const names = [...labs.keys()], one = names.length === 1, held = [...labs.values()].flat().length;
  return {
    said: `${count(held, "device")} cannot start while ${one ? `lab ${names[0]} runs` : `labs ${names.join(", ")} run`}`,
    button: one ? "Stop that lab and start" : "Stop those labs and start",
    title: one ? `Stop lab ${names[0]}?` : `Stop labs ${names.join(", ")}?`,
    text: `Every device in ${one ? "it" : "them"} stops, for everyone who uses ${one ? "it" : "them"}. What was not saved on a device is lost. Then this lab's ${count(nodes.length, "device")} ${nodes.length === 1 ? "starts" : "start"}.`,
  };
}

// Stops every device of the lab `name` and waits until none runs any more: -> true; false when none of `numbers` runs there any more
// (it holds nothing back: it is left alone). Throws with a sentence when it did not stop.
export async function stopLab(name, numbers, { get, post }, tries = 4) {
  const q = "lab=" + encodeURIComponent(`/${name}.yaml`), there = () => get(`/lab/live?${q}`);
  const live = await there();
  if (!live.running.some((n) => numbers.includes(Number(n)))) return false;
  await post(`/v1/labs/${live.engine.id}/stop?${q}`);
  for (let i = 0; i < tries; i++) {
    if (!(await get(`/v1/labs/${live.engine.id}/wait?until=settled&${q}`)).settled) continue;      // each is held up to 55 s by the server
    const left = (await there()).running.length;            // settled also says: a device did not stop, and it is no longer asked to
    if (left) throw new Error(`${count(left, "device")} of lab ${name} did not stop`);
    return true;
  }
  throw new Error(`lab ${name} has not stopped yet: press Start again once it has`);
}

// Stops the labs that hold devices back, one after another, only while `here()`. -> the names of those it stopped
export async function stopHolders(labs, io, here = () => true, onStep = () => {}) {
  const stopped = [];
  for (const [name, numbers] of labs) {
    if (!here()) break;
    onStep(name);
    if (await stopLab(name, numbers, io)) stopped.push(name);
  }
  return stopped;
}
