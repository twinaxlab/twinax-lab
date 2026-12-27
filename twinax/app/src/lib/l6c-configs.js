// What an export of running configs says, in one line (POST /configs/export -> {results: [{node, name, result, reason}]}):
// how many devices' configs were saved, each device whose config was not with the server's own reason, and the devices
// whose family has no way to read one, named together. Nothing is hidden behind a "done".
const MOST = 6;                    // devices named one by one; the rest are counted

const names = (rows) => rows.slice(0, MOST).map((x) => x.name || `device ${x.node}`).join(", ") + (rows.length > MOST ? ` and ${rows.length - MOST} more` : "");

// saved, with something to know about it: cut short, two reads that differ, what a stopped device last saved
const noted = (x) => x.result === "exported" && String(x.reason || "").startsWith("exported: ");

export function exportSaid(r) {
  const rows = r?.results || [];
  if (!rows.length) return "This lab has no devices to read a config from";
  const kept = rows.filter((x) => x.result === "exported");
  const none = rows.filter((x) => x.result === "no_method");
  const off = rows.filter((x) => x.result === "not_running");
  const not = rows.filter((x) => !["exported", "no_method", "not_running"].includes(x.result));
  const parts = [kept.length ? `Running config${kept.length === 1 ? "" : "s"} of ${kept.length} device${kept.length === 1 ? "" : "s"} saved as startup config${kept.length === 1 ? "" : "s"}`
    : "No running config was saved"];
  const doubt = kept.filter(noted);
  if (doubt.length) parts.push(`Look at: ${doubt.slice(0, MOST).map((x) => `${x.name || `device ${x.node}`} (${x.reason.replace(/^exported: /, "")})`).join("; ")}${doubt.length > MOST ? `; and ${doubt.length - MOST} more` : ""}`);
  if (not.length) parts.push(`Not saved: ${not.slice(0, MOST).map((x) => `${x.name || `device ${x.node}`} (${x.reason || "it could not be read"})`).join("; ")}${not.length > MOST ? `; and ${not.length - MOST} more` : ""}`);
  if (off.length) parts.push(`Not running: ${names(off)}`);
  if (none.length) parts.push(`No export method for this family: ${names(none)}`);
  if (r?.warning) parts.push(r.warning);
  return parts.join(". ");
}

// Shown as a problem when a device that could have been read was not (one with no method, or stopped, is not a fault).
export const exportBad = (r) => (r?.results || []).some((x) => !["exported", "no_method", "not_running"].includes(x.result) || (noted(x) && /check that it is whole/.test(x.reason))) || !!r?.warning;

// Something of it is to be said where a config set or a version is saved: not every running config was read (Duet V-6).
export const exportShort = (r) => exportBad(r) || (r?.results || []).some((x) => x.result !== "exported");

// The devices a Lab menu action on saved configs works on: the selected devices when any are selected, else every
// device (the request then names none).
export function picked(selection) {
  const nodes = (selection || []).filter((k) => String(k).startsWith("n:")).map((k) => Number(String(k).slice(2)));
  return nodes.length ? { nodes } : {};
}

const count = (n) => `${n} device${n === 1 ? "" : "s"}`;

// POST /configs/boot -> {from, nodes, skipped}
export function bootSaid(r) {
  const n = (r?.nodes || []).length, skipped = (r?.skipped || []).length;
  if (r?.from === "scratch") return n ? `${count(n)} set to boot from scratch; saved configs are kept` : "No device was changed";
  const none = skipped ? `${n ? "; " : ""}${count(skipped)} ${skipped === 1 ? "has" : "have"} no saved config and ${skipped === 1 ? "stays" : "stay"} as ${skipped === 1 ? "it is" : "they are"}` : "";
  return (n ? `${count(n)} set to boot from ${n === 1 ? "its" : "their"} saved config; a device takes it at its next first boot (wipe, then start)` : "") + none
    || "This lab has no devices";
}

// The question before saved configs are deleted (Delete always asks first), and what the answer says.
export const clearAsk = (selection) => {
  const n = picked(selection).nodes?.length;
  return `Delete the saved ${n === 1 ? "config" : "configs"} of ${n ? `the ${n === 1 ? "selected device" : `${n} selected devices`}` : "every device in this lab"}? ` +
    `${n === 1 ? "It then boots" : "Each then boots"} from scratch. A running device keeps what it runs.`;
};
export const clearedSaid = (r) => ((r?.deleted || []).length ? `Saved ${r.deleted.length === 1 ? "config" : "configs"} of ${count(r.deleted.length)} deleted` : "No device had a saved config");
