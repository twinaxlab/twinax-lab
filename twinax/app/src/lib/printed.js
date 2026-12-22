// The end of what a device printed at its last start, as plain lines, for the card of one that failed (a console is no help:
// the device is gone). The record is the terminal's own bytes: colours, titles and cursor moves are dropped.
import { get } from "./api.js";

export function lastLines(raw, n = 40) {
  let t = String(raw || "").replace(/\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)/g, "").replace(/\x1b\[[0-9;?]*[ -/]*[@-~]/g, "").replace(/\x1b./g, "");
  while (/[^\n\x08]\x08/.test(t)) t = t.replace(/[^\n\x08]\x08/g, "");
  const rows = t.replace(/\r+\n/g, "\n").split("\n").map((r) => r.replace(/^.*\r(?=.)/, "").replace(/[\x00-\x08\x0b-\x1f\x7f]/g, "").trimEnd());
  while (rows.length && !rows[rows.length - 1]) rows.pop();
  while (rows.length && !rows[0]) rows.shift();
  return rows.slice(-n).join("\n");
}

// -> { text, at } or null when that device printed nothing (or its record cannot be read)
export async function printed(labId, node, ask = get) {
  const path = `/v1/labs/${labId}/nodes/${node}/console`;
  const r = await ask(`${path}?limit=1`), last = (r.info || []).find((b) => b.n === r.boot);
  if (!last?.bytes) return null;
  const text = lastLines((await ask(`${path}?boot=${r.boot}&offset=${Math.max(0, last.bytes - 12000)}`)).text);
  return text ? { text, at: last.started } : null;
}
